"""Casting, against a stand-in Chromecast (fake_chromecast.py): standard library only, no TV needed."""
import http.client
import json
import os
import shutil
import subprocess
import socket
import ssl
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(os.path.dirname(HERE), "server"), HERE]

import castv2  # noqa: E402
import catfin_cast  # noqa: E402
import db  # noqa: E402
from fake_chromecast import FakeChromecast  # noqa: E402


class Plain:
    """A connection without TLS (a certificate would need a key in the repo); the rest of the channel is the real one."""

    def __init__(self, sock):
        self.sock = sock

    def pending(self):
        return 0

    def __getattr__(self, name):
        return getattr(self.sock, name)


def hold_on(seconds):
    """A real wait (time.sleep itself is shortened for the agent in these tests)."""
    wait(lambda: False, seconds)


def wait(fn, seconds=6):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


class Wire(unittest.TestCase):
    def test_envelope(self):
        for text in ("x", "éñ日" * 300):
            src, dest, ns, m = castv2.decode(castv2.encode("sender-0", "receiver-0", "urn:x", {"type": text})[4:])
            self.assertEqual((src, dest, ns, m), ("sender-0", "receiver-0", "urn:x", {"type": text}))
        with self.assertRaises(ValueError):
            castv2.decode(b"\xff\xff")

    def test_mdns_answer(self):
        def name(*parts):
            return b"".join(bytes([len(p)]) + p.encode() for p in parts) + b"\0"

        def rec(owner, kind, body):
            return owner + struct.pack(">HHIH", kind, 1, 120, len(body)) + body
        service = name("_googlecast", "_tcp", "local")
        pointer = b"\xc0\x0c"  # the service name again, pointing at byte 12
        inst = b"\x07Cast-ab" + pointer
        txt = b"".join(bytes([len(t)]) + t for t in ("id=ab12".encode(), "md=Chromecast".encode(), "fn=Living Room".encode()))
        data = struct.pack(">6H", 0, 0x8400, 0, 1, 0, 3) + rec(service, 12, inst) + rec(inst, 33, struct.pack(">3H", 0, 0, 8009) + name("ab12", "local")) + \
            rec(inst, 16, txt) + rec(name("ab12", "local"), 1, socket.inet_aton("10.0.0.7"))
        want = {"id": "ab12", "name": "Living Room", "model": "Chromecast", "host": "10.0.0.7", "port": 8009}
        self.assertEqual(castv2.parse_answer(data, "10.0.0.9"), [want])
        for cut in range(len(data)):
            castv2.parse_answer(data[:cut], "10.0.0.9")  # half a packet never raises
        self.assertEqual(castv2.parse_answer(struct.pack(">6H", 0, 0, 1, 0, 0, 0) + b"\xc0\x0c" + b"\0" * 4, "x"), [])  # a name that is its own end


class Setting:
    SECONDS = 600

    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        for d in ("library", "converted"):
            os.makedirs(os.path.join(self.data, d))
        db.open_db(os.path.join(self.data, "catfin.db"))
        self.addCleanup(db.close)
        db.run("INSERT INTO items (id, kind, key, title, sort_title, added_at) VALUES ('%s', 'show', 's', 'Harbour Lights', 'h', 0)" % ("a" * 16))
        for n in (1, 2, 3):
            self.episode(n, "hevc" if n == 3 else "h264")
        self.tv = FakeChromecast()
        self.addCleanup(self.tv.server.close)
        db.set_meta("cast_devices", json.dumps([{"id": "tv", "name": "Living Room", "model": "Chromecast", "host": "127.0.0.1", "port": self.tv.port}]))
        for p in (mock.patch.object(ssl.SSLContext, "wrap_socket", lambda ctx, s: Plain(s)), mock.patch.object(catfin_cast.time, "sleep", lambda s, real=time.sleep: real(min(s, 0.1)))):
            p.start()
            self.addCleanup(p.stop)
        self.agent = catfin_cast.Agent(self.data, "me", port=0)
        self.addCleanup(self.close)

    def close(self):
        s = self.agent.session
        if s:
            s.end()
            s.join(5)

    def iid(self, n):
        return "%016x" % n

    def episode(self, n, vcodec):
        iid, fid = self.iid(n), "%016x" % (100 + n)
        db.run("INSERT INTO items (id, kind, parent_id, key, title, sort_title, season, episode, episode_title, added_at) VALUES (?, 'episode', ?, ?, 'x', 'x', 1, ?, 'The Pier', 0)",
               (iid, "a" * 16, "e%d" % n, n))
        with open(os.path.join(self.data, "converted", fid + ".mp4"), "wb") as f:
            f.write(b"v" * 5000)
        vtt = []
        for i, lang in enumerate(("eng", "fre")):
            with open(os.path.join(self.data, "converted", "%s.%d.vtt" % (fid, i)), "w", encoding="utf-8") as f:
                f.write("WEBVTT\n\n00:01.000 --> 00:02.000\néñ日\n")
            vtt.append({"n": i, "lang": lang, "label": lang})
        db.run("""INSERT INTO files (id, item_id, rel_path, role, status, play_path, mime, vcodec, acodec, duration, size, probe_json)
                  VALUES (?,?,?,'video','converted',?,'video/mp4',?,'aac',?,5000,?)""",
               (fid, iid, "e%d.mkv" % n, "converted/%s.mp4" % fid, vcodec, self.SECONDS, json.dumps({"vtt": vtt, "audio": [{"index": 1, "codec": "aac", "lang": "eng"}], "audio_pick": 1})))

    def ask(self, do, **q):
        r = self.agent.handle({"do": do, **q})
        self.assertNotIn("error", r)
        return r["session"]

    def place(self, n):
        return db.row("SELECT position, watched, device FROM state WHERE item_id=?", (self.iid(n),)) or {"position": 0, "watched": 0, "device": None}

    def start(self, n=1, **q):
        self.ask("load", item=self.iid(n), device="tv", **q)
        self.assertTrue(wait(lambda: self.ask("status")["state"] == "playing"), self.agent.handle({"do": "status"}))



class Casting(Setting, unittest.TestCase):
    def test_play_and_the_buttons(self):
        db.set_meta("pref_subs", "fre")
        db.run("INSERT INTO state (user, item_id, position, duration, updated_at) VALUES ('me', ?, 200, 600, 1)", (self.iid(1),))
        self.start(menu=True)
        s = self.ask("status")
        self.assertEqual((s["title"], s["label"], s["subs"], s["duration"], s["volume"]), ("Harbour Lights", "S1 E1 · The Pier", "fre", 600, 0.5))
        self.assertAlmostEqual(s["position"], 195, delta=2)  # 5 s before the place
        video = self.tv.media["contentId"]
        self.assertEqual(self.tv.fetched[video], (206, 100, "*", "video/mp4"))
        self.assertEqual([v[2:] for u, v in self.tv.fetched.items() if u.endswith(".vtt")], [("*", "text/vtt; charset=utf-8")] * 2)
        self.assertEqual(self.tv.tracks, [2])
        self.ask("pause")
        self.assertTrue(wait(lambda: self.ask("status")["state"] == "paused"))
        self.assertTrue(wait(lambda: self.place(1)["device"] == "Chromecast" and self.place(1)["position"] >= 195))
        self.ask("seek", position=400)
        self.assertTrue(wait(lambda: self.tv.pos == 400))
        self.assertEqual(self.place(1)["position"], 400)
        self.ask("subs", lang="en")
        self.assertTrue(wait(lambda: self.tv.tracks == [1]))
        self.ask("subs", lang=None)
        self.assertTrue(wait(lambda: self.tv.tracks == []))
        self.ask("volume", level=0.2)
        self.ask("volume", muted=True)
        self.assertTrue(wait(lambda: self.tv.volume == {"level": 0.2, "muted": True}))
        self.ask("volume", level=0.25)  # a press on louder while it is mute: the sound is back
        self.assertTrue(wait(lambda: self.tv.volume == {"level": 0.25, "muted": False}))
        self.ask("play")
        self.assertTrue(wait(lambda: self.tv.state == "PLAYING"))
        self.ask("stop")
        self.assertTrue(wait(lambda: self.tv.page))  # the TV goes back to the menu
        self.assertIsNone(self.agent.handle({"do": "status"})["session"])
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(video, timeout=2)  # the video's address is gone
        e.exception.close()
        self.ask("close")
        self.assertTrue(wait(lambda: self.tv.app is None))  # and then to its own picture
        self.assertIsNone(self.agent.handle({"do": "status"})["session"])
        self.assertIn("error", self.agent.handle({"do": "pause"}))
        self.agent.session.join(5)
        with self.assertRaises(OSError):
            urllib.request.urlopen(video, timeout=2)  # nothing answers there any more

    def test_a_tv_whose_sound_cannot_be_changed(self):
        self.tv.volume = {"level": 1.0, "muted": False, "controlType": "fixed"}
        self.start()
        self.assertIsNone(self.ask("status")["volume"])  # the app then shows no slider
        self.assertIn("its own remote", self.agent.handle({"do": "volume", "level": 0.3})["error"])
        self.assertNotIn("SET_VOLUME", self.tv.heard)

    def test_only_this_video_under_its_own_address(self):
        self.start()
        url = self.tv.media["contentId"]
        root = url.rsplit("/", 2)[0]
        for bad in (root + "/", root + "/x/video", url + "x", url.replace("/video", "/../../catfin.db")):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(bad, timeout=3)
            self.assertEqual(e.exception.code, 404)
            e.exception.close()
        self.agent.session.files.shown["host"] = "10.1.1.1"  # another device on the network asks
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(url, timeout=3)
        e.exception.close()

    def test_goes_on_to_the_next_episode(self):
        self.start(position=0)
        with self.tv.lock:
            self.tv._at(599.9, "PLAYING")
        self.assertTrue(wait(lambda: self.ask("status")["item"] == self.iid(2) and self.ask("status")["state"] == "playing"))
        self.assertEqual(self.place(1)["watched"], 1)
        self.assertEqual(self.tv.apps_started, 1)
        # the third is in a format this Chromecast can't play: it ends there, and says so
        with self.tv.lock:
            self.tv._at(599.9, "PLAYING")
        self.assertTrue(wait(lambda: not self.agent.handle({"do": "status"})["session"]))
        self.assertIn("hevc", self.agent.handle({"do": "status"})["ended"]["why"])
        self.assertEqual(self.place(2)["watched"], 1)

    def test_the_next_episode_waits_when_nobody_is_there(self):
        db.set_meta("still_watching", "2")
        self.start(position=0)
        self.agent.session.unattended = 2  # two went on by themselves already
        with self.tv.lock:
            self.tv._at(599.9, "PLAYING")
        self.assertTrue(wait(lambda: self.ask("status")["item"] == self.iid(2) and self.ask("status")["state"] == "paused"))
        self.assertEqual(self.place(2)["watched"], 0)
        self.ask("play")
        self.assertTrue(wait(lambda: self.ask("status")["state"] == "playing"))

    def test_never_asks_when_that_is_off(self):
        db.set_meta("still_watching", "0")
        self.start(position=0)
        self.agent.session.unattended = 20
        with self.tv.lock:
            self.tv._at(599.9, "PLAYING")
        self.assertTrue(wait(lambda: self.ask("status")["item"] == self.iid(2) and self.ask("status")["state"] == "playing"))

    def test_a_dropped_connection_is_picked_up_again(self):
        self.start()
        self.tv.drop()
        self.assertTrue(wait(lambda: self.tv.conns and self.agent.session.transport), "not back")
        self.ask("seek", position=300)
        self.assertTrue(wait(lambda: self.tv.pos == 300))
        self.assertEqual((self.tv.heard.count("LOAD"), self.tv.heard.count("LAUNCH")), (1, 1))

    def test_a_new_copy_of_the_file_is_loaded_where_it_was(self):
        with mock.patch.object(catfin_cast, "ASK_EVERY", 0.1):
            self.start(position=100)
            old = self.tv.media["contentId"]
            p = self.agent.session.v["path"]
            with open(p, "wb") as f:
                f.write(b"w" * 6000)
            self.assertTrue(wait(lambda: self.tv.media["contentId"] != old and self.ask("status")["state"] == "playing"))
            self.assertAlmostEqual(self.tv.position(), 100, delta=3)
            self.assertEqual(self.tv.heard.count("LOAD"), 2)

    def test_a_stop_that_got_lost_is_sent_again(self):
        self.start()
        self.tv.deaf = 1
        self.ask("close")
        self.assertTrue(wait(lambda: self.tv.app is None))
        self.agent.session.join(5)
        self.start(position=20)  # and a lost connection at that moment changes nothing either
        self.tv.drop()
        self.ask("close")
        self.assertTrue(wait(lambda: self.tv.app is None))

    def test_kept_connections_end_with_the_session(self):
        self.start()
        at = urllib.parse.urlsplit(self.tv.media["contentId"])
        kept = http.client.HTTPConnection(at.hostname, at.port, timeout=5)
        self.addCleanup(kept.close)
        kept.request("GET", at.path, headers={"Range": "bytes=0-9"})
        self.assertEqual(kept.getresponse().read(), b"v" * 10)
        self.ask("close")
        self.agent.session.join(8)
        self.assertEqual(kept.sock.recv(1), b"")  # hung up, so the next video is asked for on a new one

    def test_something_else_on_the_tv(self):
        self.start(position=50)
        self.tv.other_app()
        self.assertTrue(wait(lambda: not self.agent.handle({"do": "status"})["session"]))
        self.assertIn("Something else", self.agent.handle({"do": "status"})["ended"]["why"])
        self.agent.session.join(5)
        self.assertNotIn("STOP", self.tv.heard)  # what runs there now isn't ours to stop
        self.assertGreaterEqual(self.place(1)["position"], 50)

    def test_another_tv_takes_over_at_once(self):
        """The last session may still be winding down (making sure its TV stopped): the new one must not find the port taken."""
        other = FakeChromecast()
        self.addCleanup(other.server.close)
        db.set_meta("cast_devices", json.dumps(json.loads(db.get_meta("cast_devices")) + [{"id": "tv2", "name": "Bedroom", "model": "Chromecast", "host": "127.0.0.1", "port": other.port}]))
        self.start()
        real = catfin_cast.see_off
        with mock.patch.object(catfin_cast, "see_off", lambda *a: (time.sleep(3), real(*a))):
            self.ask("load", item=self.iid(2), device="tv2", position=0)
            self.assertTrue(wait(lambda: self.ask("status")["state"] == "playing" and other.state == "PLAYING"), self.agent.handle({"do": "status"}))
            self.assertTrue(wait(lambda: self.tv.app is None, 10))
        self.assertEqual(other.fetched[other.media["contentId"]][0], 206)  # still served after the old session ended
        self.assertIs(self.agent.files.owner, self.agent.session)

    def test_refusals(self):
        self.assertIn("hevc", self.agent.handle({"do": "load", "item": self.iid(3), "device": "tv"})["error"])
        self.assertIn("no such", self.agent.handle({"do": "load", "item": "f" * 16, "device": "tv"})["error"])
        self.assertIn("error", self.agent.handle({"do": "load", "item": self.iid(1), "device": "gone"}))
        self.assertIn("error", self.agent.handle({"do": "fly"}))
        self.assertIsNone(self.agent.session)
        self.tv.server.close()
        self.tv.drop()
        db.set_meta("cast_devices", json.dumps([{"id": "tv", "name": "Living Room", "model": "", "host": "127.0.0.1", "port": 9}]))
        self.ask("load", item=self.iid(1), device="tv")
        self.assertTrue(wait(lambda: not self.agent.handle({"do": "status"})["session"], 15))
        self.assertIn("doesn’t answer", self.agent.handle({"do": "status"})["ended"]["why"])


class Menu(Setting, unittest.TestCase):
    """Connected, with nothing playing: the TV shows Catfin's own page and the app is its remote control."""

    def status(self):
        return self.agent.handle({"do": "status"})

    def open(self):
        self.ask("menu", device="tv")
        self.assertTrue(wait(lambda: (self.status()["menu"] or {}).get("state") == "open"), self.status())

    def get(self, path, body=None):
        q = urllib.request.Request(self.tv.page + path, data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(q, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()

    def test_opens_and_hears_the_remote(self):
        self.open()
        self.assertEqual(self.status()["menu"], {"device": {"id": "tv", "name": "Living Room"}, "state": "open", "volume": 0.5, "muted": False})
        self.ask("key", key="down")
        self.ask("key", key="right right ok", device="tv")
        self.assertTrue(wait(lambda: self.tv.pressed == ["down", "right", "right", "ok"]), self.tv.pressed)
        self.ask("volume", level=0.3)
        self.assertTrue(wait(lambda: self.tv.volume["level"] == 0.3))
        self.assertEqual((self.tv.pages, self.tv.apps_started), (1, 1))
        for bad in ("sideways", "", None, "ok " * 200):
            self.assertIn("error", self.agent.handle({"do": "key", "key": bad}))
        self.ask("close")
        self.assertTrue(wait(lambda: self.tv.app is None))
        self.assertEqual((self.status()["menu"], self.status()["ended"]["why"]), (None, None))

    def test_what_the_page_can_ask_for(self):
        self.open()
        for path, has in (("", b"tv.js"), ("tv.js", b"keys?after"), ("tv.css", b"{"), ("app.css", b".hero"), ("icons.js", b"icon"), ("icon.png", b"PNG")):
            code, body = self.get(path)
            self.assertEqual((code, has in body), (200, True), path)
        home = json.loads(self.get("home")[1])
        self.assertEqual([x["title"] for x in home["shows"]], ["Harbour Lights"])
        show = json.loads(self.get("show/" + "a" * 16)[1])
        self.assertEqual([e["id"] for e in show["seasons"][0]["episodes"]], [self.iid(n) for n in (1, 2, 3)])
        self.assertEqual(json.loads(self.get("item/" + self.iid(1))[1])["show"]["title"], "Harbour Lights")
        for bad in ("show/" + "f" * 16, "../catfin.db", "art/../../catfin.db", "art/" + "a" * 16 + "/poster.jpg", "cast.js", "api/settings"):
            self.assertEqual(self.get(bad)[0], 404, bad)
        for path, body, code in (("play", {"item": "f" * 16}, 404), ("ready", {"item": "a" * 16}, 404), ("play", {"item": 5}, 404), ("play", {"item": self.iid(3)}, 409), ("delete", {"item": self.iid(1)}, 404)):
            self.assertEqual(self.get(path, body)[0], code, body)
        page = self.tv.page
        self.agent.session.files.shown["host"] = "10.1.1.1"  # another device on the network asks
        self.assertEqual((self.get("")[0], self.get("play", {"item": self.iid(1)})[0]), (404, 404))
        self.agent.session.files.shown["host"] = "127.0.0.1"
        self.assertIsNone(self.status()["session"])
        self.assertEqual(self.get("")[0], 200)
        self.ask("close")
        self.agent.session.join(8)
        with self.assertRaises(OSError):
            urllib.request.urlopen(page, timeout=2)

    def test_a_button_goes_over_the_open_line_at_once(self):
        self.open()
        m = self.agent.session.menu
        with urllib.request.urlopen(self.tv.page + "keys?after=0", timeout=5) as r:
            self.assertEqual(r.headers["Content-Type"], "text/event-stream")
            self.assertIn(b"retry", r.readline())
            for _ in range(10):
                t = time.monotonic()
                self.ask("key", key="down")
                while not r.readline().startswith(b"data: down"):
                    pass
                self.assertLess(time.monotonic() - t, 0.5)
        # a line that broke: the page says which button it heard last, and gets the rest
        q = urllib.request.Request(self.tv.page + "keys?after=0", headers={"Last-Event-ID": "8"})
        with urllib.request.urlopen(q, timeout=5) as r:
            self.assertIn(b"id: 9\ndata: down\n\nid: 10\ndata: down\n", b"".join(r.readline() for _ in range(7)))
        m.seen = was = m.seen - 50
        self.assertEqual(self.get("here")[0], 200)
        self.assertGreater(m.seen, was + 40)
        with mock.patch("sys.stderr") as err:
            self.get("here?n=10&ms=31&c=7&worst=90&paint=20&long=60")
            self.get("here?n=10&ms=x")
        self.assertEqual(sum("31 of them" in str(c) and "7 since the last line, the slowest 90 ms on the TV (20 to show it, the page busy for up to 60)" in str(c) for c in err.write.mock_calls), 1)

    def test_the_menu_only_when_it_is_wanted(self):
        self.ask("load", item=self.iid(1), device="tv")  # from the phone, connected without the menu
        self.assertTrue(wait(lambda: (self.status()["session"] or {}).get("state") == "playing"))
        self.ask("stop")
        self.assertTrue(wait(lambda: self.tv.app is None))
        self.assertEqual((self.status()["menu"], self.tv.pages), (None, 0))
        self.agent.session.join(8)
        self.ask("load", item=self.iid(1), device="tv", menu=True)
        self.assertTrue(wait(lambda: (self.status()["session"] or {}).get("state") == "playing"))
        self.ask("stop")
        self.assertTrue(wait(lambda: (self.status()["menu"] or {}).get("state") == "open"), self.status())

    def test_buttons_that_overtake_each_other_are_put_in_order(self):
        self.open()
        m = self.agent.session.menu
        keys = ["down", "right", "right", "up", "left", "ok"]
        press = lambda no: threading.Thread(target=lambda: self.ask("key", key=keys[no - 1], **{"from": "phone", "no": no, "took": 12}))  # noqa: E731
        late = [press(no) for no in (6, 4, 5, 2, 3)]
        for t in late:
            t.start()
        time.sleep(0.05)
        self.assertEqual(m.n, 0)  # they wait for the first one
        first = press(1)
        first.start()
        for t in late + [first]:
            t.join(3)
        self.assertEqual([k for _, k, _ in m.keys], keys)
        self.assertEqual(m.took, 12)
        t = time.monotonic()
        self.ask("key", key="down", **{"from": "phone", "no": 8})  # 7 never came: not for long
        self.assertLess(time.monotonic() - t, 1)
        self.assertEqual(m.n, 7)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_pictures_come_in_the_size_the_tv_shows(self):
        self.open()
        at, path = os.path.join(self.agent.data, "meta", "a" * 16), "art/" + "a" * 16 + "/poster.jpg"
        os.makedirs(at, exist_ok=True)
        big, made = os.path.join(at, "poster.jpg"), os.path.join(at, "tv-poster-270.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=600x900", "-frames:v", "1", big], check=True)
        code, body = self.get(path)
        self.assertEqual(code, 200)
        self.assertLess(len(body), os.path.getsize(big))
        with open(made, "wb") as f:
            f.write(b"kept")
        self.assertEqual(self.get(path)[1], b"kept")  # made once
        with open(big, "wb") as f:
            f.write(b"not a picture")
        os.utime(big, (time.time() + 9, time.time() + 9))
        self.assertEqual(self.get(path)[1], b"not a picture")  # it can't be made smaller: as it is
        self.assertEqual(sorted(os.listdir(at)), ["poster.jpg", "tv-poster-270.jpg"])

    def test_picked_on_the_tv_then_back_to_where_it_was(self):
        self.open()
        page, place = self.tv.page, [{"kind": "home", "id": None}, {"kind": "show", "id": "a" * 16}]
        self.assertEqual(self.get("play", {"item": self.iid(2), "start": False, "place": place})[0], 200)
        self.assertTrue(wait(lambda: self.status()["session"] and self.ask("status")["state"] == "playing"))
        self.assertEqual(self.ask("status")["item"], self.iid(2))
        self.assertIsNone(self.status()["menu"])
        with mock.patch.object(FakeChromecast, "_show", lambda s, url, session: None):  # (this test is the page now)
            with self.tv.lock:
                self.tv._at(599.9, "PLAYING")  # the third is in a format this one can't play: the menu comes back and says so
            self.assertTrue(wait(lambda: self.tv.page))
            self.assertEqual(self.tv.page, page)
            self.assertEqual(self.status()["ended"]["item"], self.iid(2))
            self.get("")
            home = json.loads(self.get("home")[1])
            self.assertEqual(home["place"], place)
            self.assertIn("hevc", home["notice"])
            self.assertIsNone(json.loads(self.get("home")[1])["notice"])  # said once
        self.assertEqual(self.place(2)["watched"], 1)
        self.assertTrue(wait(lambda: self.status()["menu"]["state"] == "open"))

    def test_picked_in_the_app_while_the_menu_is_open(self):
        self.open()
        self.start(1, position=30)
        self.assertEqual(self.tv.app["appId"], catfin_cast.APP)
        self.ask("menu", device="tv")  # (pressing the remote's button meanwhile stops nothing)
        self.ask("key", key="ok")
        self.assertEqual(self.ask("status")["state"], "playing")
        self.tv.drop()  # and the way back works over a new connection too
        self.assertTrue(wait(lambda: self.tv.conns and self.agent.session.transport))
        self.ask("stop")
        self.assertTrue(wait(lambda: self.status()["menu"]["state"] == "open"))
        self.assertGreaterEqual(self.place(1)["position"], 30)

    def test_the_stale_page_of_an_evening_before(self):
        with self.tv.lock:
            self.tv.app = {"appId": catfin_cast.MENU, "sessionId": "old", "transportId": "old", "displayName": "DashCast"}
            self.tv.page = "http://10.0.0.1/"
        self.open()
        self.assertEqual((self.tv.heard.count("STOP"), self.tv.apps_started), (1, 1))

    def test_a_page_gone_quiet_is_opened_anew(self):
        self.open()
        self.agent.session.menu.seen -= 1000
        self.assertTrue(wait(lambda: self.tv.pages == 2))
        self.assertTrue(wait(lambda: self.status()["menu"]["state"] == "open"))
        self.ask("key", key="up")
        self.assertTrue(wait(lambda: self.tv.pressed == ["up"]))

    def test_closes_when_nobody_touches_it_and_a_button_opens_it_again(self):
        self.open()
        self.agent.session.touched -= catfin_cast.MENU_FOR + 1
        self.assertTrue(wait(lambda: self.tv.app is None))
        self.assertIsNone(self.status()["menu"])
        self.assertIn("error", self.agent.handle({"do": "key", "key": "ok"}))  # (from a page that doesn't say which TV)
        self.ask("key", key="ok", device="tv")
        self.assertTrue(wait(lambda: self.status()["menu"]["state"] == "open"))
        self.assertEqual(self.tv.pressed, [])  # that press only opened it

    def test_where_the_menu_will_not_open_videos_still_play(self):
        self.tv.shows_pages = False
        with mock.patch.object(catfin_cast, "START_WITHIN", 1):
            self.ask("menu", device="tv")
            self.assertTrue(wait(lambda: not self.status()["menu"]))
        self.assertIn("didn’t open", self.status()["ended"]["why"])
        self.start()
        self.ask("stop")  # and end on the TV's own picture, instead of trying the menu each time
        self.assertTrue(wait(lambda: self.tv.app is None))
        self.assertIsNone(self.status()["menu"])
        self.tv.shows_pages = True
        self.agent.session.join(5)
        self.open()  # asked for again: tried again

    def test_another_tv_takes_the_menu_over_at_once(self):
        other = FakeChromecast()
        self.addCleanup(other.server.close)
        db.set_meta("cast_devices", json.dumps(json.loads(db.get_meta("cast_devices")) + [{"id": "tv2", "name": "Bedroom", "model": "Chromecast", "host": "127.0.0.1", "port": other.port}]))
        self.open()
        real = catfin_cast.see_off
        with mock.patch.object(catfin_cast, "see_off", lambda *a: (time.sleep(3), real(*a))):  # the first is slow to wind down
            self.ask("menu", device="tv2")
            self.assertTrue(wait(lambda: (self.status()["menu"] or {}).get("state") == "open", 3), self.status())
            self.assertEqual(self.status()["menu"]["device"]["name"], "Bedroom")
            self.ask("key", key="down", device="tv2")
            self.assertTrue(wait(lambda: other.pressed == ["down"]))
            self.assertTrue(wait(lambda: self.tv.app is None, 10))
        self.ask("key", key="ok", device="tv")  # and the first phone's remote takes it back
        self.assertTrue(wait(lambda: self.status()["menu"]["device"]["id"] == "tv" and self.status()["menu"]["state"] == "open" and other.app is None, 10))

    def test_connected_again_straight_after_disconnecting(self):
        self.open()
        for n in range(3):
            old = self.agent.session
            self.tv.deaf = n % 2  # (its STOP may get lost too)
            self.ask("close")
            self.open()
            old.join(12)
            time.sleep(0.3)
            self.assertEqual(self.status()["menu"]["state"], "open")  # the old one, winding down, did not close the new one's
            self.assertEqual(self.tv.app["sessionId"], self.agent.session.app_session)

    def test_disconnected_while_the_menu_is_on_its_way(self):
        self.tv.launch_takes = 1.5
        self.ask("menu", device="tv")
        self.assertTrue(wait(lambda: "LAUNCH" in self.tv.heard))
        self.ask("close")
        self.agent.session.join(12)
        self.assertEqual((self.tv.apps_started, self.tv.app), (1, None))  # it did appear, and was sent away

    def test_a_page_that_never_gets_going(self):
        with mock.patch.object(FakeChromecast, "_show", lambda s, url, session: urllib.request.urlopen(url, timeout=5).close()), \
                mock.patch.object(catfin_cast, "START_WITHIN", 1):  # it loads, but its script doesn't run
            self.ask("menu", device="tv")
            self.assertTrue(wait(lambda: not self.status()["menu"]))
        self.assertIn("didn’t open", self.status()["ended"]["why"])

    def test_an_old_error_says_nothing_about_the_new_video(self):
        self.open()
        self.start()
        s = self.agent.session
        with s.lock:
            s._hear("receiver-0", castv2.NS_RECEIVER, {"type": "LAUNCH_ERROR", "requestId": s.launch_id - 1, "reason": "CANCELLED"})
        self.assertEqual(self.ask("status")["state"], "playing")

    def test_a_tv_that_stops_reading_holds_up_nothing(self):
        self.open()
        m, stuck, go = self.agent.session.menu, threading.Event(), threading.Event()
        self.addCleanup(go.set)
        with mock.patch.object(m, "json", lambda *a: (stuck.set(), go.wait(8))):
            threading.Thread(target=m.answer, args=(mock.Mock(path=m.at + "/home"),), daemon=True).start()
            self.assertTrue(stuck.wait(5))
            t = time.monotonic()
            self.ask("key", key="up")
            self.assertLess(time.monotonic() - t, 1)
            go.set()

    def test_something_else_on_the_tv(self):
        self.open()
        self.tv.other_app()
        self.assertTrue(wait(lambda: not self.status()["menu"]))
        self.agent.session.join(5)
        self.assertEqual(self.tv.app["appId"], "OTHER")


class SoundOnASpeaker(Setting, unittest.TestCase):
    """The picture on the TV, the sound alone on a speaker (a second stand-in), kept in step by the server."""

    def setUp(self):
        super().setUp()
        self.nest = FakeChromecast()
        self.addCleanup(self.nest.server.close)
        devices = json.loads(db.get_meta("cast_devices"))
        db.set_meta("cast_devices", json.dumps(devices + [{"id": "nest", "name": "Kitchen", "model": "Google Nest Mini", "host": "127.0.0.1", "port": self.nest.port}]))
        made = []

        def make(data, v, gentle=False):
            out = os.path.join(data, "converted", "%s.sound.m4a" % v["file"])
            with open(out, "wb") as f:
                f.write(b"a" * 3000)
            made.append(v["item"])
            return out
        self.made = made
        self.ready = True  # has "Get ready" made the sound file already
        self.speed = getattr(self, "speed", True)  # (speed changes are off on real speakers; the tests of them keep them on)
        for p in (mock.patch.object(catfin_cast.Speaker, "make", staticmethod(make)), mock.patch.object(catfin_cast, "SYNC_EVERY", 0.2),
                  mock.patch.object(catfin_cast.Speaker, "made", staticmethod(lambda data, v: self.ready)),
                  mock.patch.object(catfin_cast, "SETTLE", 0.5), mock.patch.object(catfin_cast, "USE_SPEED", self.speed),
                  mock.patch.object(catfin_cast, "CORRECT", True)):
            p.start()
            self.addCleanup(p.stop)

    def apart(self):
        """How far the sound is ahead of where it should be, in seconds, as the stand-ins themselves count."""
        return self.nest.position() - self.tv.position() - self.agent.session.delay

    def close_and_stays(self, within, seconds=10):
        """Together within that many seconds by `seconds`, and still a second later."""
        return wait(lambda: abs(self.apart()) < within, seconds) and (hold_on(1) or abs(self.apart()) < within)

    def together(self, n=1, settled=True, **q):
        self.ask("load", item=self.iid(n), device="tv", **q)
        self.ask("sound", device="nest")  # (straight after: still the start of the video)
        self.assertTrue(wait(lambda: self.ask("status")["state"] == "playing" and self.nest.state == "PLAYING", 10), self.agent.handle({"do": "status"}))
        if settled:  # (how the two stand after the start is kept: a test moves one only after that was looked at)
            self.assertTrue(wait(lambda: self.agent.session.speaker is None or self.agent.session.speaker.base is not None or not catfin_cast.CORRECT, 10))

    def test_both_start_at_the_same_second_and_the_tv_is_quiet(self):
        db.run("INSERT INTO state (user, item_id, position, duration, updated_at) VALUES ('me', ?, 200, 600, 1)", (self.iid(1),))
        self.together()
        self.assertEqual(self.nest.media["contentType"], "audio/mp4")
        self.assertEqual(self.nest.fetched[self.nest.media["contentId"]][:2], (206, 100))
        self.assertTrue(self.tv.stream["muted"])
        self.assertEqual(self.tv.volume["muted"], False)  # the TV itself is left as it was
        self.assertLess(abs(self.apart()), 0.1)
        s = self.ask("status")
        self.assertEqual((s["sound"]["name"], s["volume"]), ("Kitchen", 0.5))
        self.ask("volume", level=0.3)  # the volume buttons work the speaker now
        self.assertTrue(wait(lambda: self.nest.volume["level"] == 0.3))
        self.assertEqual(self.tv.volume["level"], 0.5)

    def test_a_speaker_that_runs_fast_is_held_back(self):
        self.nest.speed = 1.03  # far more than a real one drifts, so the test is short
        self.together(position=0)
        self.assertTrue(wait(lambda: "SET_PLAYBACK_RATE" in self.nest.heard, 8))
        self.assertTrue(self.close_and_stays(0.1))
        self.assertNotIn("SEEK", self.nest.heard)  # caught up without a jump: nothing to hear

    def test_a_speaker_without_speeds_jumps_and_learns_how_far(self):
        self.nest.can_rate, self.nest.seek_cost = False, 0.4
        self.together(position=0)
        with self.nest.lock:
            self.nest._at(self.nest.position() + 0.5, "PLAYING")  # half a second ahead
        self.assertTrue(wait(lambda: self.nest.heard.count("SEEK") >= 1, 15))
        self.assertTrue(self.close_and_stays(0.15, 15))  # (the first jump falls 0.1 s short: close enough not to jump again)
        self.assertTrue(wait(lambda: self.agent.session.speaker.lag > 0.35, 5))  # it learned that a jump costs about 0.4 s

    def test_one_odd_answer_doesnt_make_it_jump(self):
        self.together(position=0)
        self.assertTrue(self.close_and_stays(0.06))
        heard = len(self.nest.heard)
        with self.nest.lock:
            self.nest._at(self.nest.position() + 1.3, "PLAYING")  # (as a late answer from the TV would look)
        hold_on(0.1)
        with self.nest.lock:
            self.nest._at(self.nest.position() - 1.3, "PLAYING")
        hold_on(3)
        self.assertNotIn("SEEK", self.nest.heard[heard:])
        self.assertNotIn("SET_PLAYBACK_RATE", self.nest.heard[heard:])

    def test_pause_seek_and_play_are_followed(self):
        self.together(position=0)
        self.ask("pause")
        self.assertTrue(wait(lambda: self.nest.state == "PAUSED"))
        self.ask("seek", position=300)
        self.ask("play")
        self.assertTrue(wait(lambda: self.nest.state == "PLAYING" and abs(self.apart()) < 0.15, 8), self.apart())
        self.assertGreaterEqual(self.nest.position(), 300)

    def test_a_new_delay_moves_the_sound_by_exactly_that_without_a_jump(self):
        self.together(position=0)
        self.assertTrue(self.close_and_stays(0.03))
        heard = len(self.nest.heard)
        for _ in range(3):
            self.ask("sound", delay=self.ask("status")["sound"]["delay"] + 10)  # three taps in a row: 30 ms in all
        self.assertTrue(wait(lambda: not self.ask("status")["sound"]["moving"], 5))
        self.assertLess(abs(self.nest.position() - self.tv.position() - 0.03), 0.015)
        self.assertNotIn("SEEK", self.nest.heard[heard:])
        self.assertIn("SET_PLAYBACK_RATE", self.nest.heard[heard:])

    def test_the_delay_is_kept_for_the_pair(self):
        self.together(position=0)
        self.ask("sound", delay=250)  # the speaker is heard a quarter second later than the TV shows
        self.assertTrue(wait(lambda: abs(self.nest.position() - self.tv.position() - 0.25) < 0.1, 8))
        self.ask("close")
        self.agent.session.join(5)
        self.together(2, position=0)  # the next evening: the same speaker, the same delay, without asking
        self.assertEqual(self.ask("status")["sound"]["delay"], 250)
        self.ask("sound", device=None)  # back on the TV
        self.assertTrue(wait(lambda: not self.tv.stream["muted"] and self.nest.app is None))
        self.assertIsNone(self.ask("status")["sound"])

    def test_the_next_episode_comes_on_the_speaker_too(self):
        self.together(position=0)
        with self.tv.lock:
            self.tv._at(599.9, "PLAYING")
        self.assertTrue(wait(lambda: self.ask("status")["item"] == self.iid(2) and self.nest.state == "PLAYING" and self.tv.state == "PLAYING", 10))
        self.assertTrue(self.tv.stream["muted"])
        self.assertLess(abs(self.apart()), 0.15)
        self.assertIn(self.iid(2), self.made)

    def test_the_menu_lets_the_speaker_go_and_the_next_video_takes_it_again(self):
        self.together(position=0, menu=True)
        self.ask("stop")
        self.assertTrue(wait(lambda: self.tv.page and self.nest.app is None))
        self.ask("volume", level=0.4)  # in the menu the buttons are for the TV
        self.assertTrue(wait(lambda: self.tv.volume["level"] == 0.4))
        self.assertTrue(wait(lambda: self.agent.handle({"do": "status"})["menu"]["state"] == "open"))
        self.agent.session.play_here(self.iid(2), True)  # picked on the TV
        self.assertTrue(wait(lambda: self.tv.state == "PLAYING" and self.nest.state == "PLAYING", 10))
        self.assertTrue(self.tv.stream["muted"])
        self.assertLess(abs(self.apart()), 0.15)

    def test_a_speaker_that_goes_away_gives_the_sound_back(self):
        self.together(position=0)
        self.assertTrue(wait(lambda: self.tv.stream["muted"], 10))  # (the speaker has the sound first)
        self.agent.session.speaker.device["port"] = 9  # unplugged: nobody answers there any more
        self.nest.drop()
        with mock.patch.object(catfin_cast, "LOST_FOR", 1):
            self.assertTrue(wait(lambda: not self.tv.stream["muted"], 10))
        s = self.ask("status")
        self.assertIsNone(s["sound"])
        self.assertIn("Kitchen", s["note"])
        self.assertEqual(s["state"], "playing")

    def test_a_speaker_that_is_off_never_holds_the_picture(self):
        devices = json.loads(db.get_meta("cast_devices"))
        devices[1]["port"] = 9  # unplugged
        db.set_meta("cast_devices", json.dumps(devices))
        self.ask("load", item=self.iid(1), device="tv", position=0)
        self.ask("sound", device="nest")
        self.assertTrue(wait(lambda: self.ask("status")["state"] == "playing" and self.ask("status")["sound"] is None, 10))
        self.assertIn("doesn’t answer", self.ask("status")["note"])
        self.assertFalse(self.tv.stream["muted"])

    def test_without_the_sound_file_the_picture_starts_at_once(self):
        self.ready = False
        slow = catfin_cast.Speaker.make

        def make(data, v, gentle=False):
            time.sleep(1.5)  # (the file being made)
            return slow(data, v, gentle)
        with mock.patch.object(catfin_cast.Speaker, "make", staticmethod(make)):
            self.ask("load", item=self.iid(1), device="tv", position=0)
            self.ask("sound", device="nest")
            self.assertTrue(wait(lambda: self.tv.state == "PLAYING", 3))
            self.assertFalse(self.tv.stream["muted"])  # its own sound, meanwhile
            self.assertEqual(self.ask("status")["sound"]["state"], "making")
            self.assertTrue(wait(lambda: self.nest.state == "PLAYING" and self.tv.stream["muted"], 10))
        self.assertTrue(self.close_and_stays(0.15))

    def test_a_restart_stops_the_tv_and_the_speaker(self):
        self.together(position=0)
        self.agent.stop_all()
        self.assertIsNone(self.tv.app)
        self.assertIsNone(self.nest.app)

    def test_left_playing_by_an_agent_before_this_one(self):
        db.set_meta("cast_sound", json.dumps({"tv": {"id": "nest"}}))
        for fake, url in ((self.tv, "http://10.0.0.2:%d/x/video" % catfin_cast.PORT), (self.nest, "http://10.0.0.2:%d/y/sound" % catfin_cast.PORT)):
            with fake.lock:  # (an agent before this one started these, and is gone without a word)
                fake.app = {"appId": catfin_cast.APP, "sessionId": "old", "transportId": "old"}
                fake.media, fake.media_id, fake.state = {"contentId": url, "duration": 600}, 1, "PLAYING"
        other = FakeChromecast()  # a speaker playing something else of the same kind: not ours, left alone
        self.addCleanup(other.server.close)
        with other.lock:
            other.app = {"appId": catfin_cast.APP, "sessionId": "theirs", "transportId": "theirs"}
            other.media, other.media_id, other.state = {"contentId": "http://music.example/a.mp3", "duration": 600}, 1, "PLAYING"
        db.set_meta("cast_devices", json.dumps(json.loads(db.get_meta("cast_devices")) + [{"id": "radio", "name": "Radio", "model": "", "host": "127.0.0.1", "port": other.port}]))
        db.set_meta("cast_sound", json.dumps({"tv": {"id": "nest"}, "tv2": {"id": "radio"}}))
        catfin_cast.leftovers(catfin_cast.Agent(self.data, "me"))
        self.assertTrue(wait(lambda: self.tv.app is None and self.nest.app is None))
        self.assertIsNotNone(other.app)
        with self.tv.lock:  # an idle speaker first doesn't stop the look at the TV after it
            self.tv.app = {"appId": catfin_cast.APP, "sessionId": "old2", "transportId": "old2"}
            self.tv.media, self.tv.state = {"contentId": "http://10.0.0.2:%d/z/video" % catfin_cast.PORT, "duration": 600}, "PLAYING"
        db.set_meta("cast_sound", json.dumps({"nest": {"id": "tv"}}))
        catfin_cast.leftovers(catfin_cast.Agent(self.data, "me"))
        self.assertTrue(wait(lambda: self.tv.app is None))

    def test_a_lost_play_at_the_start_is_sent_again(self):
        self.tv.lose_play = 1
        self.together(position=0)
        self.assertTrue(wait(lambda: self.tv.state == "PLAYING", 8))
        self.assertGreaterEqual(self.tv.heard.count("PLAY"), 2)
        self.assertTrue(self.close_and_stays(0.15))

    def test_paused_by_hand_stays_paused(self):
        self.together(position=0)
        self.ask("pause")
        hold_on(3)
        self.assertEqual((self.tv.state, self.nest.state), ("PAUSED", "PAUSED"))

    def test_left_alone_while_the_phone_listens(self):
        self.together(position=0)
        video = os.path.join(self.data, "converted", "measure4.mp4")
        with open(video, "wb") as f:
            f.write(b"m" * 4000)
        with mock.patch.object(catfin_cast.sound, "measuring", lambda data: (video, None)):
            self.ask("measure")
        self.assertTrue(wait(lambda: self.ask("status")["item"] == "measure" and self.nest.state == "PLAYING" and
                             self.nest.media["metadata"]["title"].startswith("Measuring"), 10))
        hold_on(1)
        self.ask("listen")
        heard = len(self.nest.heard)
        with self.nest.lock:
            self.nest._at(self.nest.position() + 0.5, "PLAYING")  # (would be corrected at once otherwise)
        hold_on(2)
        self.assertEqual(self.nest.heard[heard:], [])
        self.ask("listened")
        self.assertGreater(self.ask("status")["sound"]["heard"], 250)  # (what it said meanwhile, for the phone; 500 once its word was in)
        self.assertTrue(wait(lambda: len(self.nest.heard) > heard, 5))

    def test_steady_only_while_in_step_by_themselves(self):
        self.together(position=0)
        self.assertTrue(wait(lambda: self.ask("status")["sound"]["steady"] > 0, 15))  # (in step: the phone may listen)
        with self.nest.lock:
            self.nest._at(self.nest.position() + 0.5, "PLAYING")  # drifted: not steady until it's caught up
        self.assertTrue(wait(lambda: self.ask("status")["sound"]["steady"] == 0, 10))

    def test_tuning_by_eye_and_ear(self):
        self.together(position=100)
        video = os.path.join(self.data, "converted", "tune1.mp4")
        with open(video, "wb") as f:
            f.write(b"t" * 4000)
        with mock.patch.object(catfin_cast.sound, "tuning", lambda data: (video, None)), mock.patch.object(catfin_cast.sound, "TUNE_CLIP", 3):
            self.ask("tune")
            self.assertTrue(wait(lambda: self.ask("status")["item"] == "measure" and self.tv.media["metadata"]["title"].startswith("Tuning") and
                                 self.nest.state == "PLAYING" and self.tv.state == "PLAYING"))
            self.assertIn("measure", self.made)
            self.assertTrue(wait(lambda: self.tv.stream["muted"]))  # the hits are heard from the speaker alone
            self.ask("sound", delay=-250)
            with self.tv.lock:
                self.tv._at(2.9, "PLAYING")  # (the clip's end: it starts again)
            self.assertTrue(wait(lambda: self.ask("status")["item"] == "measure" and self.tv.position() < 2 and self.tv.state == "PLAYING", 10))
        self.ask("measured")
        self.assertTrue(wait(lambda: self.ask("status")["item"] == self.iid(1) and self.tv.position() >= 100 and self.nest.state == "PLAYING" and self.tv.stream["muted"]),
                        (self.tv.position(), self.agent.handle({"do": "status"})))  # (back where the episode was)
        self.assertEqual(self.ask("status")["sound"]["delay"], -250)

    def test_tuning_from_nothing_ends_with_it(self):
        video = os.path.join(self.data, "converted", "tune1.mp4")
        with open(video, "wb") as f:
            f.write(b"t" * 4000)
        with mock.patch.object(catfin_cast.sound, "tuning", lambda data: (video, None)):
            self.assertIn("speaker", self.agent.handle({"do": "tune", "device": "tv"})["error"])  # no speaker chosen for this TV yet
            db.set_meta("cast_sound", json.dumps({"tv": {"id": "nest", "delays": {"nest": 0.1}}}))
            self.ask("tune", device="tv")
            self.assertTrue(wait(lambda: (self.ask("status") or {}).get("item") == "measure" and self.tv.media and self.tv.media["metadata"]["title"].startswith("Tuning") and
                                 self.nest.state == "PLAYING" and self.tv.state == "PLAYING", 15), self.agent.handle({"do": "status"}))
        self.assertEqual(self.ask("status")["sound"]["delay"], 100)
        self.ask("sound", delay=60)
        self.ask("measured")
        self.assertTrue(wait(lambda: self.agent.session.over and self.tv.app is None and self.nest.app is None, 10))
        self.assertEqual(json.loads(db.get_meta("cast_sound"))["tv"]["delays"]["nest"], 0.06)

    def test_the_sound_starts_when_the_picture_really_moves(self):
        self.tv.play_cost = 0.6  # (a real TV buffers that long after the PLAY)
        with mock.patch.object(catfin_cast, "USE_SPEED", False):
            self.together(position=0)
        self.assertTrue(wait(lambda: self.tv.position() > 0.5, 5))
        self.assertLess(abs(self.apart()), 0.25)  # (not 0.6 s ahead; the stand-in is only asked every 0.2 s)

    def test_tuning_keeps_playing_when_the_tv_buffers_at_each_start(self):
        self.tv.play_cost = 0.6
        video = os.path.join(self.data, "converted", "tune1.mp4")
        with open(video, "wb") as f:
            f.write(b"t" * 4000)
        with mock.patch.object(catfin_cast, "USE_SPEED", False):
            self.together(position=100)
        with mock.patch.object(catfin_cast.sound, "tuning", lambda data: (video, None)):
            self.ask("tune")
            self.assertTrue(wait(lambda: self.ask("status")["item"] == "measure" and self.tv.media["metadata"]["title"].startswith("Tuning") and
                                 self.nest.state == "PLAYING" and self.tv.position() > 0.5, 10))
            loads = self.tv.heard.count("LOAD")
            hold_on(8)
            self.assertEqual(self.tv.heard.count("LOAD"), loads)  # no restarts by itself
            self.assertEqual((self.nest.state, self.tv.state), ("PLAYING", "PLAYING"))
            self.assertLess(abs(self.apart()), 0.25)
            self.ask("sound", delay=-200)
            self.assertTrue(wait(lambda: self.tv.heard.count("LOAD") > loads and self.nest.state == "PLAYING" and self.tv.position() > 9 and
                                 abs(self.apart()) < 0.25, 10), (self.apart(), self.tv.position()))

    def test_how_they_stood_after_the_start_is_kept_as_tuned(self):
        self.tv.play_cost = 0.6
        with mock.patch.object(catfin_cast, "USE_SPEED", False):
            self.together(position=0, settled=False)
            with self.nest.lock:
                self.nest._at(self.nest.position() - 0.4, "PLAYING")  # (the TV said PLAYING only once it was 0.4 s in)
            heard = len(self.nest.heard)
            self.assertTrue(wait(lambda: self.agent.session.speaker.base is not None and self.agent.session.speaker.base < -0.3, 8))
            hold_on(3)
            self.assertNotIn("SEEK", self.nest.heard[heard:])  # (the tuning was done with it as it is)
            with self.nest.lock:
                self.nest._at(self.nest.position() + 0.3, "PLAYING")  # a real drift from there: put back to the starting point
            base = self.agent.session.speaker.base
            self.assertTrue(wait(lambda: "SEEK" in self.nest.heard[heard:], 8))
            self.assertTrue(wait(lambda: abs(self.apart() - base) < 0.15, 8), (self.apart(), base))

    def test_without_corrections_a_stall_or_a_pause_starts_both_again_together(self):
        self.nest.seek_cost = 0.4
        with mock.patch.object(catfin_cast, "USE_SPEED", False), mock.patch.object(catfin_cast, "CORRECT", False):
            self.together(position=0)
            heard = len(self.nest.heard)
            with self.nest.lock:
                self.nest._at(self.nest.position() + 0.5, "PLAYING")  # what it says is left alone
            hold_on(3)
            self.assertEqual([h for h in self.nest.heard[heard:] if h in ("SEEK", "SET_PLAYBACK_RATE", "LOAD")], [])
            loads = self.tv.heard.count("LOAD")
            self.ask("pause")
            self.assertTrue(wait(lambda: self.nest.state == "PAUSED"))
            self.ask("play")
            self.assertTrue(wait(lambda: self.tv.heard.count("LOAD") > loads and self.tv.state == "PLAYING" and self.nest.state == "PLAYING" and
                                 abs(self.apart()) < 0.25, 15), (self.apart(), self.nest.heard[heard:]))
            self.assertNotIn("SEEK", [h for h in self.nest.heard[heard:]][-3:])

    def test_without_speeds_small_gaps_are_left_alone_bigger_ones_jump(self):
        with mock.patch.object(catfin_cast, "USE_SPEED", False):
            self.together(position=0)
        self.assertTrue(self.close_and_stays(0.06))
        heard = len(self.nest.heard)
        with self.nest.lock:
            self.nest._at(self.nest.position() + 0.1, "PLAYING")
        hold_on(3)
        self.assertEqual([h for h in self.nest.heard[heard:] if h in ("SEEK", "SET_PLAYBACK_RATE")], [])
        with self.nest.lock:
            self.nest._at(self.nest.position() + 0.3, "PLAYING")
        self.assertTrue(wait(lambda: "SEEK" in self.nest.heard[heard:], 8))
        self.assertNotIn("SET_PLAYBACK_RATE", self.nest.heard[heard:])

    def test_tuning_moves_nothing_underneath_and_a_tap_starts_both_together(self):
        video = os.path.join(self.data, "converted", "tune1.mp4")
        with open(video, "wb") as f:
            f.write(b"t" * 4000)
        with mock.patch.object(catfin_cast, "USE_SPEED", False):
            self.together(position=100)
        with mock.patch.object(catfin_cast.sound, "tuning", lambda data: (video, None)):
            self.ask("tune")
            self.assertTrue(wait(lambda: self.ask("status")["item"] == "measure" and self.tv.media["metadata"]["title"].startswith("Tuning") and
                                 self.nest.state == "PLAYING" and self.tv.state == "PLAYING"))
            hold_on(1)
            heard = len(self.nest.heard)
            with self.nest.lock:
                self.nest._at(self.nest.position() + 0.5, "PLAYING")  # off: left as it is while he listens
            hold_on(3)
            self.assertEqual([h for h in self.nest.heard[heard:] if h in ("SEEK", "SET_PLAYBACK_RATE", "LOAD")], [])
            loads = self.tv.heard.count("LOAD")
            self.ask("sound", delay=-200)  # a tap: both again from where the picture is, together, with the new delay
            self.assertTrue(wait(lambda: self.tv.heard.count("LOAD") > loads and self.tv.state == "PLAYING" and self.nest.state == "PLAYING" and
                                 abs(self.nest.position() - self.tv.position() + 0.2) < 0.06, 10), (self.nest.position(), self.tv.position()))
            self.assertGreater(self.tv.position(), 3)  # (from where it was, not from the start)

    def test_the_clip_running_out_goes_back_to_the_episode(self):
        self.together(position=100)
        video = os.path.join(self.data, "converted", "measure4.mp4")
        with open(video, "wb") as f:
            f.write(b"m" * 4000)
        with mock.patch.object(catfin_cast.sound, "measuring", lambda data: (video, None)), mock.patch.object(catfin_cast.sound, "CLIP", 3):
            self.ask("measure")
            self.assertTrue(wait(lambda: self.ask("status")["item"] == "measure" and self.tv.media["metadata"]["title"].startswith("Measuring"), 10))
        with self.tv.lock:
            self.tv._at(2.9, "PLAYING")  # (the clip's end)
        self.assertTrue(wait(lambda: (self.ask("status") or {}).get("item") == self.iid(1) and self.tv.state == "PLAYING", 10), self.agent.handle({"do": "status"}))

    def test_measuring_the_delay(self):
        self.together(position=100)
        video = os.path.join(self.data, "converted", "measure4.mp4")
        with open(video, "wb") as f:
            f.write(b"m" * 4000)
        with mock.patch.object(catfin_cast.sound, "measuring", lambda data: (video, None)):
            self.ask("measure")
        self.assertTrue(wait(lambda: self.ask("status")["item"] == "measure" and self.tv.media["metadata"]["title"].startswith("Measuring") and
                             self.nest.state == "PLAYING" and self.tv.state == "PLAYING"))
        hold_on(0.5)
        self.assertFalse(self.tv.stream["muted"])  # both are heard while it is measured
        self.assertIn("measure", self.made)
        self.ask("sound", delay=180)  # what the phone worked out
        self.ask("measured")
        self.assertTrue(wait(lambda: self.ask("status")["item"] == self.iid(1) and self.nest.state == "PLAYING" and self.tv.stream["muted"]))
        self.assertGreaterEqual(self.tv.position(), 100)
        self.assertEqual(self.ask("status")["sound"]["delay"], 180)
        self.assertEqual(self.place(1)["position"] >= 100, True)
        self.assertIsNone(db.row("SELECT 1 FROM state WHERE item_id='measure'"))


class SoundFilesTidy(unittest.TestCase):
    def test_half_made_files_of_a_process_that_is_gone(self):
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        os.makedirs(os.path.join(data, "converted"))
        for name in ("a.sound.m4a.999999999.tmp", "b.sound.m4a.%d.tmp" % os.getpid(), "c.mp4.tmp", "d.sound.m4a"):
            open(os.path.join(data, "converted", name), "w").close()
        catfin_cast.sound.tidy(data)
        self.assertEqual(sorted(os.listdir(os.path.join(data, "converted"))), ["b.sound.m4a.%d.tmp" % os.getpid(), "c.mp4.tmp", "d.sound.m4a"])


class SoundFiles(unittest.TestCase):
    """The sound alone is made ahead, during "Get ready", once a speaker is paired."""

    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        os.makedirs(os.path.join(self.data, "converted"))
        db.open_db(os.path.join(self.data, "catfin.db"))
        self.addCleanup(db.close)
        db.run("INSERT INTO items (id, kind, key, title, sort_title, added_at) VALUES ('i', 'film', 'k', 'x', 'x', 0)")
        for fid in ("a", "b"):
            with open(os.path.join(self.data, "converted", fid + ".mp4"), "wb") as f:
                f.write(b"v")
            db.run("INSERT INTO files (id, item_id, rel_path, role, status, play_path) VALUES (?, 'i', ?, 'video', 'converted', ?)", (fid, fid, "converted/%s.mp4" % fid))
        self.made = []

        def ffmpeg(args, gentle):
            self.made.append(args[1])
            with open(args[-1], "wb") as f:
                f.write(b"s")
        p = mock.patch.object(catfin_cast.sound, "_ffmpeg", ffmpeg)
        p.start()
        self.addCleanup(p.stop)

    def test_only_with_a_speaker_and_once(self):
        sound = catfin_cast.sound
        self.assertFalse(sound.backfill(self.data))  # no speaker paired: nothing is made
        db.set_meta("cast_sound", json.dumps({"tv": {"id": "nest"}}))
        self.assertTrue(sound.backfill(self.data))  # the tuning clip first (its picture and its sound)
        self.assertTrue(sound.backfill(self.data))
        self.assertTrue(sound.backfill(self.data))
        self.assertFalse(sound.backfill(self.data))
        self.assertEqual(len(self.made), 4)
        self.assertEqual(sorted(n for n in os.listdir(os.path.join(self.data, "converted")) if "sound" in n), ["a.sound.m4a", "b.sound.m4a", "tune1.sound.m4a"])
        time.sleep(0.01)
        with open(os.path.join(self.data, "converted", "a.mp4"), "wb") as f:  # a new copy (another soundtrack): made again
            f.write(b"w")
        self.assertTrue(sound.backfill(self.data))
        self.assertEqual(len(self.made), 5)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class TuningClip(unittest.TestCase):
    def test_every_hit_is_heard_on_its_odd_second(self):
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        os.makedirs(os.path.join(data, "converted"))
        with mock.patch.object(catfin_cast.sound, "TUNE_CLIP", 10):
            video, path = catfin_cast.sound.tuning(data)
        self.assertTrue(os.path.getsize(video) > 0)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], capture_output=True, check=True).stdout
        x = struct.unpack("<%dh" % (len(raw) // 2), raw)
        starts = [round(i / 8000, 2) for i in range(1, len(x)) if abs(x[i]) > 1500 and all(abs(v) <= 1500 for v in x[max(0, i - 4000):i])]
        self.assertEqual(starts, [1.0, 3.0, 5.0, 7.0, 9.0])
