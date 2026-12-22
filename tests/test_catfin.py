"""Catfin's tests: standard library only, run on Windows or Linux without ffmpeg (the few that need it skip).

  python -m unittest discover -s tests       (run in the app folder)
"""
import contextlib
import hashlib
import io
import itertools
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))

import catfin  # noqa: E402
import catfin_drive  # noqa: E402
import catfin_meta  # noqa: E402
import catfin_stalls  # noqa: E402
import convert  # noqa: E402
import db  # noqa: E402
import drive  # noqa: E402
import gallery  # noqa: E402
import keep  # noqa: E402
import library  # noqa: E402
import logs  # noqa: E402
import names  # noqa: E402
import probe  # noqa: E402
import security  # noqa: E402
import segments  # noqa: E402
import state  # noqa: E402
import stream  # noqa: E402


class Names(unittest.TestCase):
    CASES = [
        ("Harbour.Lights.S01-S03.720p.HDTV.x264-GRP/Season 1/Harbour.Lights.S01E01.720p.HDTV.x264-GRP.mkv",
         {"kind": "episode", "show": "Harbour Lights", "season": 1, "episode": 1}),
        ("Paper.Moons.S02.2160p.WEB.H265.AAC/Paper.Moons.S02E05.2160p.WEB.H265.AAC.mkv",
         {"kind": "episode", "show": "Paper Moons", "season": 2, "episode": 5}),
        ("Glass.Garden.2007.1080p.3D.HSBS/Glass.Garden.2007.1080p.3D.HSBS.mkv",
         {"kind": "film", "title": "Glass Garden", "year": 2007, "stereo": "sbs-half"}),
        ("Moon Rovers Vol. 2 (2011) [1080p] [3D] [HSBS].mp4",
         {"kind": "film", "title": "Moon Rovers Vol. 2", "year": 2011}),
        ("Copper.Canyon.2004.1080p.BluRay.3D.FSBS.x264.mkv", {"kind": "film", "title": "Copper Canyon", "stereo": "sbs-full"}),
        ("Little.Engines.1999.1080p.3D.mkv", {"kind": "film", "title": "Little Engines", "year": 1999, "stereo": "sbs"}),
        ("1917.2019.1080p.mkv", {"kind": "film", "title": "1917", "year": 2019}),
        ("Show - 1x02 - The Name.mkv", {"kind": "episode", "show": "Show", "season": 1, "episode": 2, "episode_title": "The Name"}),
        ("My Show/Season 2/S02E01.mkv", {"kind": "episode", "show": "My Show", "season": 2, "episode": 1}),
        ("The Office/Season 2/03 - The Fire.mkv", {"kind": "episode", "show": "The Office", "season": 2, "episode": 3}),
    ]

    def test_table(self):
        for path, want in self.CASES:
            got = names.classify(path)
            for k, v in want.items():
                self.assertEqual(got[k], v, "%s: %s" % (path, k))

    def test_skipped(self):
        for p in ("Harbour Lights/Sample/sample.mkv", "Harbour.Lights.S01E01.mkv.crdownload", "x/Harbour.Lights.S01E01.mkv.part", "Show/Show.S01E01-sample.mkv", ".hidden/a.mkv"):
            self.assertIsNone(names.classify(p), p)
        self.assertIsNone(names.classify("notes.txt"))


class Meta(unittest.TestCase):
    def test_same_title(self):
        same = catfin_meta.same
        self.assertTrue(same("Copper Canyon: Dust", "Copper Canyon Dust"))
        self.assertTrue(same("Harbour Lights: Next Tide", "Harbour Lights Next Tide"))
        self.assertFalse(same("Harbour Lights: Next Tide", "Harbour Lights"))  # another show
        self.assertTrue(same("The Office (US)", "Office"))  # a country tag
        self.assertTrue(same("Heist (2019)", "Heist"))  # a year
        self.assertFalse(same("Catfin Test", "Something Else"))


class Languages(unittest.TestCase):
    def test_english_sound_over_a_dub_that_comes_first(self):
        import probe
        rus = {"index": 1, "codec_name": "eac3", "tags": {"language": "rus"}, "disposition": {"default": 1}}
        eng = {"index": 2, "codec_name": "eac3", "tags": {"language": "eng"}}
        self.assertIs(probe.pick_audio([rus, eng]), eng)
        self.assertIs(probe.pick_audio([rus, {"index": 3, "tags": {"language": "heb"}}]), rus)  # no English: the default
        self.assertEqual(probe.language_name("eng", "SDH"), "English (SDH)")
        self.assertEqual(probe.language_name("rus", "Russian"), "Russian")
        info = {"streams": [{"codec_type": "video", "codec_name": "h264"}, dict(rus, codec_type="audio", codec_name="aac"),
                            dict(eng, codec_type="audio", codec_name="aac")], "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2"}}
        self.assertEqual(probe.summarize(info, ".mp4")["status"], "needs_convert")  # it would play the dub as it is


class SoundSetting(unittest.TestCase):
    def test_changing_the_sound_language_redoes_the_episode(self):
        import convert
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        db.open_db(os.path.join(d, "catfin.db"))
        info = {"audio": [{"index": 1, "codec": "eac3", "lang": "rus"}, {"index": 2, "codec": "eac3", "lang": "eng"}], "audio_pick": 2}
        db.run("INSERT INTO files (id, item_id, rel_path, role, status, probe_json) VALUES ('f1', 'i1', 'a.mkv', 'video', 'converted', ?)",
               (json.dumps(info),))
        self.assertEqual(convert.repick("eng"), 0)  # English already kept
        db.set_meta("pref_audio", "rus")  # (as Settings does before it calls repick)
        self.assertEqual(convert.repick("rus"), 1)
        f = db.row("SELECT status, probe_json FROM files WHERE id='f1'")
        self.assertEqual((f["status"], json.loads(f["probe_json"])["audio_pick"]), ("needs_convert", 1))
        db.set_meta("pref_audio", "eng")
        convert.repick("eng")  # (back to the default for the other tests)

    def test_a_shows_own_choice_and_the_fall_back(self):
        """Set it for a show and it stays on every episode; an episode without that language falls back to
        the Settings default (English) and the next one that has it goes back to the show's choice."""
        import convert
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        db.open_db(os.path.join(d, "catfin.db"))
        db.run("INSERT INTO items (id, kind, key, title, sort_title, added_at) VALUES ('show', 'show', 'show:x', 'X', 'x', 0)")
        both = {"audio": [{"index": 1, "codec": "eac3", "lang": "rus"}, {"index": 2, "codec": "eac3", "lang": "eng"}], "audio_pick": 2}
        english_only = {"audio": [{"index": 1, "codec": "eac3", "lang": "eng"}, {"index": 3, "codec": "eac3", "lang": "eng"}], "audio_pick": 1}
        for n, info in ((1, both), (2, english_only), (3, both)):
            db.run("INSERT INTO items (id, kind, parent_id, key, title, sort_title, season, episode, added_at) VALUES (?, 'episode', 'show', ?, ?, ?, 1, ?, 0)",
                   ("e%d" % n, "ep:x|s01e%03d" % n, "X S1 E%d" % n, "x %d" % n, n))
            db.run("INSERT INTO files (id, item_id, rel_path, role, status, probe_json) VALUES (?, ?, ?, 'video', 'converted', ?)",
                   ("f%d" % n, "e%d" % n, "x%d.mkv" % n, json.dumps(info)))
        self.assertEqual(convert.set_track_pref("e1", audio="rus", subs="fre"), 2)  # E1 and E3 have Russian
        picks = {r["id"]: json.loads(r["probe_json"])["audio_pick"] for r in db.rows("SELECT id, probe_json FROM files")}
        self.assertEqual(picks, {"f1": 1, "f2": 1, "f3": 1})  # E2 stays English (its first English track)
        self.assertEqual(convert.track_pref("e3"), {"audio": "rus", "subs": "fre"})  # one choice for the whole show


class SeveralSubtitlesInALanguage(unittest.TestCase):
    def test_one_of_them(self):
        import probe
        subs = probe.own_labels([{"lang": "eng", "label": x} for x in ("English", "English (SDH)", "English")] + [{"lang": "fre", "label": "French"}])
        self.assertEqual([s["label"] for s in subs], ["English", "English (SDH)", "English 2", "French"])
        for choice, n in (("eng", 0), ("en", 0), ("eng:English (SDH)", 1), ("eng:English 2", 2), ("eng:Commentary", 0), ("fre", 3)):
            self.assertIs(probe.pick_sub(subs, choice), subs[n])
        for choice in (None, "off", "ger", "ger:English"):
            self.assertIsNone(probe.pick_sub(subs, choice))


class Busy(unittest.TestCase):
    def test_a_write_waits_while_another_process_writes(self):
        """The converter must not give up with "database is locked" while the drive agent writes."""
        import sqlite3
        import time
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "catfin.db")
        db.open_db(path)
        other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        other.execute("BEGIN IMMEDIATE")  # another process holds the write lock ...
        other.execute("INSERT INTO meta VALUES ('x', '1')")
        threading.Timer(1.5, lambda: other.execute("COMMIT")).start()  # ... for a second and a half
        t0 = time.monotonic()
        db.set_meta("y", "2")  # waits instead of failing
        self.assertGreater(time.monotonic() - t0, 1.0)
        self.assertEqual(db.get_meta("y"), "2")
        other.close()


class Range(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(stream.parse_range("bytes=0-99", 1000), (0, 99))
        self.assertEqual(stream.parse_range("bytes=100-", 1000), (100, 999))
        self.assertEqual(stream.parse_range("bytes=-500", 1000), (500, 999))
        self.assertEqual(stream.parse_range("bytes=900-5000", 1000), (900, 999))
        self.assertEqual(stream.parse_range("bytes=1000-", 1000), "bad")
        self.assertIsNone(stream.parse_range("garbage", 1000))
        self.assertIsNone(stream.parse_range(None, 1000))


class Owner(unittest.TestCase):
    """A fake /proc/net/tcp: the client's socket owned by uid 0 or by uid 1000."""

    def proc(self, uid):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "net"))
        client, server = security.proc_forms("127.0.0.1", 50000)[0], security.proc_forms("127.0.0.1", 8098)[0]
        with open(os.path.join(d, "net", "tcp"), "w") as f:
            f.write("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n")
            f.write("   0: %s %s 01 00000000:00000000 00:00000000 00000000  %d        0 1 1 0\n" % (client, server, uid))
        self.addCleanup(shutil.rmtree, d)
        return d

    def check(self, headers, uid=0, owner="me@x"):
        return security.is_owner(headers, ("127.0.0.1", 50000), ("127.0.0.1", 8098), owner, (0,), self.proc(uid))

    def test_rules(self):
        self.assertFalse(self.check({}))
        self.assertFalse(self.check({"Tailscale-User-Login": "other@x"}))
        self.assertFalse(self.check({"Tailscale-User-Login": "me@x"}, uid=1000))
        self.assertTrue(self.check({"Tailscale-User-Login": "Me@X"}))
        self.assertFalse(self.check({"Tailscale-User-Login": "me@x"}, owner=""))
        self.assertFalse(security.is_owner({"Tailscale-User-Login": "me@x"}, ("127.0.0.1", 1), ("127.0.0.1", 2), "me@x", (0,), "/nope"))

    def test_writes(self):
        good = {"X-Catfin": "1", "Sec-Fetch-Site": "same-origin", "Origin": "https://server.example:8446", "Host": "server.example:8446",
                "Content-Type": "application/json"}
        self.assertTrue(security.own_fetch(good))
        for k, v in (("X-Catfin", None), ("Origin", "https://evil"), ("Sec-Fetch-Site", "cross-site"), ("Content-Type", "text/plain")):
            h = dict(good)
            if v is None:
                del h[k]
            else:
                h[k] = v
            self.assertFalse(security.own_fetch(h), k)


class Data(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        db.open_db(os.path.join(self.data, "catfin.db"))

    def put(self, rel, n=1000):
        p = os.path.join(self.data, "library", *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(os.urandom(n))
        return p

    def ids(self):
        return sorted(r["id"] for r in db.rows("SELECT id FROM items"))

    def test_scan_stable_and_missing(self):
        self.put("Harbour.Lights.S01/Harbour.Lights.S01E01.720p.mkv")
        p2 = self.put("Harbour.Lights.S01/Harbour.Lights.S01E02.720p.mkv")
        self.put("Film.2020.1080p/Film.2020.1080p.mkv")
        library.scan(self.data, do_probe=False)
        first = self.ids()
        library.scan(self.data, do_probe=False)
        self.assertEqual(first, self.ids())
        self.assertEqual(len(first), 4)  # show, 2 episodes, film
        ep2 = library.item_id("ep:harbour lights|s01e002")
        state.save_progress("me", ep2, 50, 100)
        os.remove(p2)
        library.scan(self.data, do_probe=False)
        self.assertEqual(db.row("SELECT missing FROM items WHERE id=?", (ep2,))["missing"], 1)
        self.assertEqual(db.row("SELECT position FROM state WHERE item_id=?", (ep2,))["position"], 50)
        # it comes back under another name (a converted or renamed file): the same item, the same place
        self.put("Elsewhere/Harbour Lights - S01E02 - Something.mp4")
        library.scan(self.data, do_probe=False)
        self.assertEqual(db.row("SELECT missing FROM items WHERE id=?", (ep2,))["missing"], 0)

    def test_state(self):
        for i in (1, 2, 3):
            self.put("Show.S01/Show.S01E0%d.mkv" % i)
        self.put("Film.2020/Film.2020.mkv")
        library.scan(self.data, do_probe=False)
        e1, e2 = library.item_id("ep:show|s01e001"), library.item_id("ep:show|s01e002")
        film = library.item_id("film:film|2020")
        self.assertTrue(state.save_progress("me", e1, 91, 100)["watched"])
        self.assertEqual(state.save_progress("me", film, 50, 100, "Phone")["watched"], False)
        self.assertEqual(state.item_view("me", film)["position"], 50)  # another device reads the same
        cont = state.home("me")["continue"]
        self.assertEqual([c["id"] for c in cont].count(e2), 1)  # up next after E1
        self.assertEqual([c["id"] for c in cont].count(film), 1)
        self.assertEqual(state.item_view("me", e1)["next"], e2)
        state.set_rating("me", film, 8)
        self.assertEqual(state.item_view("me", film)["rating"], 8)
        state.set_rating("me", film, 0)
        self.assertEqual(state.item_view("me", film)["rating"], 0)
        show = library.item_id("show:show")
        state.set_watched("me", show, True)
        self.assertEqual(state.show_view("me", show)["watched"], 3)

    def titles(self, row):
        return [x["title"] for x in state.home("me")[row]]

    def test_home_says_when_it_was_added(self):
        """For sorting the library pages: a film's own time, a series' newest episode."""
        self.put("Show.S01/Show.S01E01.mkv")
        self.put("Show.S01/Show.S01E02.mkv")
        self.put("Film.2020/Film.2020.mkv")
        library.scan(self.data, do_probe=False)
        for key, at in (("ep:show|s01e001", 100), ("ep:show|s01e002", 300), ("film:film|2020", 200)):
            db.run("UPDATE items SET added_at=? WHERE id=?", (at, library.item_id(key)))
        h = state.home("me")
        self.assertEqual((h["shows"][0]["added"], h["films"][0]["added"]), (300, 200))
        state.set_watched("me", library.item_id("film:film|2020"), True)
        self.assertEqual(state.home("me")["watched"][0]["added"], 200)

    def test_watched_and_gone(self):
        """Deleting what was watched keeps it: the counts, the rows and the place; and it goes on when the files return."""
        paths = [self.put("Show.S01/Show.S01E0%d.mkv" % i) for i in range(1, 7)]
        film = self.put("Great.Film.2014.1080p.mkv")
        never = self.put("Never.Started.2015.mkv")
        library.scan(self.data, do_probe=False)
        show, ep = library.item_id("show:show"), [library.item_id("ep:show|s01e%03d" % i) for i in range(1, 7)]
        for e in ep[:3]:
            state.set_watched("me", e, True)
        state.save_progress("me", library.item_id("film:great film|2014"), 1000, 6000)

        for p in paths[:3] + [never]:  # the watched episodes go: still 3 of 6, and the 4th is still next
            os.remove(p)
        library.scan(self.data, do_probe=False)
        h = state.home("me")
        self.assertEqual([(s["watched"], s["total"], s["gone"]) for s in h["shows"]], [(3, 6, False)])
        self.assertEqual(h["continue"][0]["title"] if h["continue"][0]["kind"] == "episode" else h["continue"][1]["title"], "Show S1 E4")
        self.assertEqual(self.titles("films"), ["Great Film"])  # what was never started is no longer shown
        self.assertEqual(state.item_view("me", ep[3])["prev"], None)  # nothing to play before it
        self.assertEqual(keep.ahead_of("me", show, 2), ep[3:5])

        for p in paths[3:] + [film]:  # everything goes
            os.remove(p)
        library.scan(self.data, do_probe=False)
        h = state.home("me")
        self.assertEqual((h["shows"], h["films"], h["continue"], h["watched"]), ([], [], [], []))
        self.assertEqual(sorted(self.titles("stopped")), ["Great Film", "Show"])
        v = state.show_view("me", show)
        self.assertEqual((v["gone"], v["watched"], v["total"], v["up_next"]), (True, 3, 6, None))
        self.assertEqual(keep.ahead_of("me", show, 2), [])

        for i in range(1, 7):  # other releases come back
            self.put("show s01e%02d 720p web.mkv" % i)
        self.put("Great.Film.1080p.mkv")  # without its year
        library.scan(self.data, do_probe=False)
        h = state.home("me")
        self.assertEqual([(f["position"], f["year"]) for f in h["films"]], [(1000, 2014)])
        self.assertEqual(state.show_view("me", show)["up_next"], ep[3])
        self.assertEqual(h["stopped"], [])
        state.set_watched("me", show, True)
        self.assertEqual((self.titles("shows"), self.titles("watched")), ([], ["show"]))

    def test_film_with_and_without_year(self):
        def films():
            return db.rows("SELECT key, missing FROM items WHERE kind='film' ORDER BY key")
        a = self.put("Great.Film.1080p.mkv")
        library.scan(self.data, do_probe=False)
        db.run("UPDATE items SET meta_json=?", (json.dumps({"year": 2014}),))
        os.remove(a)
        b = self.put("Great.Film.2014.1080p.mkv")  # the same film, now with its year
        for _ in range(2):  # and it stays so at the next scan
            library.scan(self.data, do_probe=False)
            self.assertEqual(films(), [{"key": "film:great film|", "missing": 0}])
        os.remove(b)
        self.put("Great.Film.1951.1080p.mkv")  # an older film of the same name is another one
        library.scan(self.data, do_probe=False)
        self.assertEqual(films(), [{"key": "film:great film|", "missing": 1}, {"key": "film:great film|1951", "missing": 0}])

    def test_row_order(self):
        for n in range(8):
            self.put("Film.%s.2020.mkv" % "ABCDEFGH"[n])
        library.scan(self.data, do_probe=False)
        ids = {t: library.item_id("film:film %s|2020" % t.lower()) for t in "ABCDEFGH"}
        db.run("UPDATE items SET added_at=?", (db.now() - 30 * 86400,))
        db.run("UPDATE items SET added_at=? WHERE id=?", (db.now(), ids["G"]))
        db.run("UPDATE files SET status='ok' WHERE item_id IN (?,?)", (ids["C"], ids["F"]))
        state.save_progress("me", ids["H"], 50, 100)
        from unittest import mock
        orders = []
        for day in range(20000, 20005):
            with mock.patch.object(state, "_day", lambda: day):
                orders.append(self.titles("films"))
                self.assertEqual(orders[-1], self.titles("films"))  # the same all day
        for o in orders:  # started, ready, new, the rest
            self.assertEqual((o[0], set(o[1:3]), o[3]), ("Film H", {"Film C", "Film F"}, "Film G"))
        self.assertGreater(len({tuple(o) for o in orders}), 1)

    def test_newest_place_wins(self):
        """A phone left open in the background must not drag the place back to where it was before the computer."""
        self.put("Film.2020/Film.2020.mkv")
        library.scan(self.data, do_probe=False)
        film = library.item_id("film:film|2020")
        from unittest import mock
        clock = iter(range(1000, 2000))  # every save a moment later (a coarse clock can give two saves the same time)
        self.enterContext(mock.patch.object(db, "now", lambda: float(next(clock))))
        phone, computer = "Phone#aaa", "Desktop#bbb"
        seen = state.item_view("me", film)["updated_at"] or 0   # both open the film with nothing saved yet
        p1 = state.save_progress("me", film, 600, 3000, phone, seen)
        self.assertNotIn("stale", p1)
        self.assertEqual(state.save_progress("me", film, 605, 3000, phone, seen)["watched"], False)  # its own: kept
        v = state.item_view("me", film)                          # the computer opens it later, at the phone's place
        self.assertEqual((v["position"], v["device"]), (605, phone))
        c = state.save_progress("me", film, 1500, 3000, computer, v["updated_at"])
        self.assertNotIn("stale", c)
        late = state.save_progress("me", film, 610, 3000, phone, p1["updated_at"])  # the phone again, from its old place
        self.assertTrue(late["stale"])
        self.assertEqual((late["position"], late["device"]), (1500, computer))
        self.assertEqual(state.item_view("me", film)["position"], 1500)  # not dragged back
        moved = state.save_progress("me", film, 1495, 3000, phone, late["updated_at"])  # having moved there: kept
        self.assertNotIn("stale", moved)
        self.assertEqual(state.item_view("me", film)["position"], 1495)
        self.assertNotIn("stale", state.save_progress("me", film, 20, 3000, "Desktop"))  # no base (older pages): kept


class Segments(unittest.TestCase):
    """Skip intro / skip recap: the online times, the intro found in the files' own sound, and the two together."""

    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        db.open_db(os.path.join(self.data, "catfin.db"))

    def test_combine(self):
        def c(local_intro, net, duration=None):
            return segments.combine({"intro": local_intro} if local_intro else None, net, duration)
        # the usual: the local intro wins, the online recap is moved by the same few seconds and runs into the intro
        self.assertEqual(c([62.4, 151.4], {"intro": [58, 150], "recap": [0, 56.3]}),
                         {"intro": [62.4, 151.4], "recap": [0.0, 62.4]})
        # one episode shares only the end of the theme with the others (talk over its start): the online intro,
        # lined up by the end that agrees, gives the whole intro
        self.assertEqual(c([121.6, 165.0], {"intro": [72.3, 165.4], "recap": [0, 69.0]}),
                         {"intro": [71.9, 165.0], "recap": [0.0, 71.9]})
        self.assertEqual(c(None, {"intro": [44, 130], "recap": [1, 41]}), {"intro": [44, 130], "recap": [0.0, 44]})
        self.assertEqual(c([30, 90], None), {"intro": [30, 90]})
        # a scene between the recap and the intro stays: the recap ends where it ends
        self.assertEqual(c([150, 250], {"intro": [150, 250], "recap": [0, 60]}), {"intro": [150, 250], "recap": [0, 60]})
        # an online intro a few seconds too long at one end is just sloppy: the local intro stands as it is
        self.assertEqual(c([51.2, 139.7], {"intro": [47.9, 145.6], "recap": [0, 45.0]}),
                         {"intro": [51.2, 139.7], "recap": [0.0, 51.2]})
        # a "recap" in the middle of an episode is a wrong submission
        self.assertEqual(c(None, {"intro": [0, 18.2], "recap": [75, 230]}), {"intro": [0, 18.2]})
        # online times from a very different cut: only the local intro
        self.assertEqual(c([200, 300], {"intro": [100, 200], "recap": [0, 98]}), {"intro": [200, 300]})
        self.assertEqual(c(None, None), {})

    def test_combine_credits(self):
        c = segments.combine
        # the closing music found in the file wins over the online time (which can fall in the last scene)
        self.assertEqual(c({"credits": [2611.4, 2660.0]}, {"credits": [2607.0, None], "duration": 2679.0}, 2668.5),
                         {"credits": [2611.4, 2660.0]})
        # online only: lined up by the two files' lengths (credits sit at the end), running to the end
        self.assertEqual(c(None, {"credits": [2504.4, None], "duration": 2579.0}, 2570.4), {"credits": [2495.8, 2570.4]})
        # files of very different lengths: not moved
        self.assertEqual(c(None, {"credits": [2900.0, None], "duration": 2000.0}, 3000.0), {"credits": [2900.0, 3000.0]})
        # credits in the middle of an episode, or after its end: wrong
        self.assertEqual(c(None, {"credits": [600.0, None], "duration": 3000.0}, 3000.0), {})
        self.assertEqual(c(None, {"credits": [3100.0, None], "duration": 3000.0}, 3000.0), {})
        # no length known: online credits can't be placed
        self.assertEqual(c(None, {"credits": [2900.0, None]}), {})

    def test_rows_from_before_the_credits(self):
        """Rows saved when only the intro was looked for held its plain list."""
        db.run("INSERT INTO segments (item_id, local, local_tried, local_at, result) VALUES ('x', '[100.0, 203.0]', '[\"y\"]', 1, '{}')")
        local, tried = segments._found(segments.get_row("x"))
        self.assertEqual((local, tried), ({"intro": [100.0, 203.0]}, {"intro": ["y"]}))

    def test_the_shared_theme_is_found(self):
        import random
        rnd = random.Random(7)
        noise = lambda n: [rnd.getrandbits(32) for _ in range(n)]  # noqa: E731
        theme = noise(830)                                       # ~103 s
        a = noise(900) + theme + noise(1500)                     # starts at ~111.4 s
        b_theme = [v ^ (1 << rnd.randrange(32)) if i % 3 else v for i, v in enumerate(theme)]  # a little different
        b_theme[400:415] = noise(15)                             # and a 2 s sound effect over it
        b = noise(760) + b_theme + noise(1500)                   # starts at ~94.1 s
        (sa, ea), (sb, eb) = segments.shared(a, b)
        P = segments.POINT
        self.assertAlmostEqual(sa, 900 * P, delta=0.5)
        self.assertAlmostEqual(ea, 1730 * P, delta=0.5)
        self.assertAlmostEqual(sb, 760 * P, delta=0.5)
        self.assertAlmostEqual(eb - sb, ea - sa, delta=0.2)
        self.assertIsNone(segments.shared(noise(3000), noise(3000)))  # nothing in common

    def test_run_and_the_player_view(self):
        for i in (1, 2, 3):
            p = os.path.join(self.data, "library", "Show.S01", "Show.S01E0%d.mkv" % i)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(os.urandom(100))
        library.scan(self.data, do_probe=False)
        show = library.item_id("show:show")
        e1, e2, e3 = (library.item_id("ep:show|s01e00%d" % i) for i in (1, 2, 3))
        db.run("UPDATE items SET meta_json=? WHERE id=?", (json.dumps({"imdb": "tt0000001"}), show))
        db.run("UPDATE files SET duration=3000")
        self.assertTrue(segments.wanted())
        asked = []

        def get(url):
            asked.append(url)
            if "episode=3" in url:
                return None  # nothing submitted for this one
            return {"intro": [{"start_ms": 100000, "end_ms": 203000}], "recap": [{"start_ms": None, "end_ms": 98000}],
                    "credits": [{"start_ms": 2950000, "end_ms": None}], "group_duration_ms": 3005000}
        import random
        from unittest import mock
        rnd = random.Random(3)
        theme = [rnd.getrandbits(32) for _ in range(830)]
        closing = [rnd.getrandbits(32) for _ in range(400)]  # ~50 s of closing music
        starts = {"1": 850, "2": 820, "3": 900}  # where the theme starts in each episode, in points
        after = {"1": 120, "2": 0, "3": 80}      # what follows the closing music, in points

        def sound(path, seconds, end=False):  # the made-up sound of Show.S01E0<n>.mkv, its start or its end
            noise = lambda n: [rnd.getrandbits(32) for _ in range(n)]  # noqa: E731
            if end:
                return noise(int(seconds / segments.POINT) - 400 - after[path[-5]]) + closing + noise(after[path[-5]])
            return noise(starts[path[-5]]) + theme + noise(2000)
        with mock.patch.object(segments, "fingerprint", sound):
            segments.run(self.data, get)
        self.assertEqual(len(asked), 3)
        self.assertIn("imdb_id=tt0000001&season=1&episode=1&details=true&duration_ms=3000000", asked[0])
        P = segments.POINT
        v1 = state.item_view("me", e1)["segments"]
        self.assertAlmostEqual(v1["intro"][0], 850 * P, delta=0.3)
        self.assertEqual(v1["recap"], [0.0, v1["intro"][0]])     # moved onto this file and running into the intro
        self.assertAlmostEqual(v1["credits"][0], 3000 - (520 * P), delta=0.5)  # 2935.6: the sound's, not online's 2945
        v3 = state.item_view("me", e3)["segments"]                # nothing online: what the sound shows alone
        self.assertAlmostEqual(v3["intro"][0], 900 * P, delta=0.3)
        self.assertAlmostEqual(v3["credits"][0], 3000 - (480 * P), delta=0.5)
        self.assertNotIn("recap", v3)
        self.assertIn("intro", state.item_view("me", e2)["segments"])
        self.assertFalse(segments.wanted())
        segments.run(self.data, lambda url: self.fail("asked again too soon"))  # nothing new: nothing asked or redone


class Converter(unittest.TestCase):
    """Preparing a file, with a stand-in for ffmpeg that only notes its outputs."""

    def run_with(self, fails):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        db.open_db(os.path.join(d, "catfin.db"))
        self.addCleanup(db.close)
        db.run("INSERT INTO items (id, kind, key, title, sort_title, added_at) VALUES ('i', 'film', 'film:x', 'Film', 'film', 0)")
        subs = [{"index": 2 + n, "lang": lang, "text": True} for n, lang in enumerate(("eng", "fre", "ger"))]
        db.run("INSERT INTO files (id, item_id, rel_path, role, status, vcodec, acodec, duration, probe_json) VALUES "
               "('v', 'i', 'Film.mkv', 'video', 'needs_convert', 'h264', 'dts', 100, ?)", (json.dumps({"subs": subs}),))
        db.run("INSERT INTO files (id, item_id, rel_path, role, status) VALUES ('s', 'i', 'Film.fr.srt', 'subtitle', 'ok')")
        runs, real = [], convert._ffmpeg

        def fake(args, duration, on_progress):
            outs = [a for a in args if a.endswith(".tmp")]
            runs.append(len(outs))
            if fails(outs):
                raise OSError("no")
            for o in outs:
                open(o, "w").close()
        convert._ffmpeg = fake
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                convert.convert(d, db.row("SELECT * FROM files WHERE id='v'"))
        finally:
            convert._ffmpeg = real
        f = db.row("SELECT * FROM files WHERE id='v'")
        return runs, f["status"], [v["lang"] for v in json.loads(f["probe_json"])["vtt"]]

    def test_one_pass_and_the_file_beside_it_first(self):
        runs, status, langs = self.run_with(lambda outs: False)
        self.assertEqual((runs, status), ([4, 1], "converted"))  # the video and three subtitles, then the file beside it
        self.assertEqual(langs, ["fr", "eng", "fre", "ger"])

    def test_video_and_subtitles_apart_when_together_fails(self):
        runs, status, langs = self.run_with(lambda outs: len(outs) > 3)
        self.assertEqual((runs, status), ([4, 1, 3, 1], "converted"))
        self.assertEqual(langs, ["fr", "eng", "fre", "ger"])

    def test_one_at_a_time_as_the_last_resort(self):
        runs, status, langs = self.run_with(lambda outs: len(outs) > 1)
        self.assertEqual((runs, status), ([4, 1, 3, 1, 1, 1, 1], "converted"))
        self.assertEqual(sorted(langs), ["eng", "fr", "fre", "ger"])


class Drive(unittest.TestCase):
    """The drive is the shelf: listed, picked, copied (resumably), cancelled, removed from the server again."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.src = os.path.join(self.root, "drive", "media")
        self.data = os.path.join(self.root, "data")
        os.makedirs(os.path.join(self.src, "Show.S01"))
        os.makedirs(os.path.join(self.src, "Film.2020"))
        self.big = os.path.join(self.src, "Show.S01", "Show.S01E01.mkv")
        with open(self.big, "wb") as f:
            f.write(os.urandom(9 * 1024 * 1024 + 123))
        for rel, n in (("Show.S01/Show.S01E01.en.srt", 50), ("Show.S01/Show.S01E02.mkv", 3000),
                       ("Show.S01/Show.S01E03.mkv.part", 10), ("Film.2020/Film.2020.mkv", 2000)):
            with open(os.path.join(self.src, *rel.split("/")), "wb") as f:
                f.write(os.urandom(n))
        db.open_db(os.path.join(self.data, "catfin.db"))
        self.e1, self.e2 = library.item_id("ep:show|s01e001"), library.item_id("ep:show|s01e002")
        self.show, self.film = library.item_id("show:show"), library.item_id("film:film|2020")

    def listing(self):
        return sorted((os.path.relpath(os.path.join(r, n), self.src), os.stat(os.path.join(r, n)).st_mtime)
                      for r, _, fs in os.walk(self.src) for n in fs)

    def test_catalogue_get_remove(self):
        before = self.listing()
        self.assertEqual(drive.catalogue(self.src), 4)  # 3 videos + 1 subtitle; the unfinished .part is skipped
        self.assertEqual(drive.where(self.e1), "drive")
        self.assertEqual(state.home("me")["shows"][0]["total"], 2)  # browsable while only on the drive
        self.assertEqual(drive.get(self.show, season=1)["queued"], 3)  # both episodes and the subtitle
        self.assertEqual(drive.where(self.e2), "queued")
        self.assertEqual(catfin_drive.work(self.data, self.src, once=True), 0)
        self.assertEqual(drive.where(self.e1), "server")
        self.assertEqual(drive.where(self.film), "drive")  # not picked: not copied
        self.assertTrue(os.path.exists(os.path.join(self.data, "library", "Show.S01", "Show.S01E01.en.srt")))
        state.save_progress("me", self.e1, 40, 100)
        r = drive.remove(self.data, self.show)
        self.assertEqual((r["removed"], r["kept"]), (2, 0))
        self.assertEqual(drive.where(self.e1), "drive")
        self.assertFalse(os.path.exists(os.path.join(self.data, "library", "Show.S01")))
        self.assertEqual(state.item_view("me", self.e1)["position"], 40)  # the place stays
        self.assertEqual(before, self.listing())  # the drive was never written

    def test_remove_keeps_what_the_drive_lacks(self):
        drive.catalogue(self.src)
        drive.get(self.film)
        catfin_drive.work(self.data, self.src, once=True)
        os.remove(os.path.join(self.src, "Film.2020", "Film.2020.mkv"))  # deleted from the drive on another PC
        drive.catalogue(self.src)
        self.assertEqual(drive.remove(self.data, self.film)["kept"], 1)
        self.assertEqual(drive.where(self.film), "server")

    def test_cancel(self):
        drive.catalogue(self.src)
        drive.get(self.film)
        drive.cancel(self.film)
        self.assertEqual(drive.where(self.film), "drive")

    def test_pulled_plug_carries_on(self):
        size, mtime = os.path.getsize(self.big), os.path.getmtime(self.big)
        dst = os.path.join(self.data, "library", "Show.S01", "Show.S01E01.mkv")

        def pull(done):  # the drive is pulled after 5 MiB
            if done > 5 * 1024 * 1024:
                raise OSError(5, "Input/output error")
        with self.assertRaises(OSError):
            catfin_drive.copy_one(self.big, dst, size, mtime, pull)
        self.assertTrue(os.path.exists(dst + ".part"))
        self.assertFalse(os.path.exists(dst))
        seen = []
        catfin_drive.copy_one(self.big, dst, size, mtime, seen.append)
        self.assertLess(seen[-1] - seen[0], 9 * 1024 * 1024)  # it carried on instead of starting over

        def sha(p):
            with open(p, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(sha(self.big), sha(dst))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class ConvertWhileCopying(unittest.TestCase):
    """A file that needs converting is ready the moment its copy ends: no wait for the converter afterwards."""

    def test_ready_when_copied(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        src, data = os.path.join(root, "drive", "media"), os.path.join(root, "data")
        os.makedirs(os.path.join(src, "Film.2020"))
        srt = os.path.join(root, "in.srt")
        with open(srt, "w", encoding="utf-8") as f:
            f.write("1\n00:00:00,500 --> 00:00:01,500\nHello\n")
        film = os.path.join(src, "Film.2020", "Film.2020.mkv")
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=25",
                        "-f", "lavfi", "-i", "sine=duration=2", "-i", srt, "-map", "0", "-map", "1", "-map", "2",
                        "-c:v", "libx264", "-c:a", "ac3", "-c:s", "srt", film], check=True)
        shutil.copy(srt, os.path.join(src, "Film.2020", "Film.2020.fr.srt"))
        db.open_db(os.path.join(data, "catfin.db"))
        self.addCleanup(db.close)
        drive.catalogue(src)
        item = library.item_id("film:film|2020")
        clock = itertools.count(1000)
        with mock.patch.object(db, "now", lambda: next(clock)):  # (never twice the same time)
            drive.get(item)
        catfin_drive.work(data, src, once=True)
        f = db.row("SELECT * FROM files WHERE item_id=? AND role='video'", (item,))
        self.assertEqual((f["status"], f["play_path"]), ("converted", "converted/%s.mp4" % f["id"]))
        self.assertEqual([v["lang"] for v in json.loads(f["probe_json"])["vtt"]], ["fr", "und"])  # beside it, then inside
        out = probe.summarize(probe.ffprobe(os.path.join(data, f["play_path"])), ".mp4")
        self.assertEqual((out["status"], out["acodec"]), ("ok", "aac"))
        pictures = state.item_view("me", item)["pictures"]  # and the drive agent took some for its page
        self.assertEqual(len(pictures), gallery.MOST)
        self.assertTrue(all(os.path.getsize(os.path.join(data, "meta", *p.split("/")[2:])) for p in pictures))


class KeepReady(unittest.TestCase):
    """Keep ready: the next episodes come over by themselves, watched ones leave later, and off keeps what is there."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.src = os.path.join(self.root, "drive", "media")
        self.data = os.path.join(self.root, "data")
        os.makedirs(os.path.join(self.src, "Paper.Moons.S01"))
        for n in range(1, 6):
            with open(os.path.join(self.src, "Paper.Moons.S01", "Paper.Moons.S01E%02d.mkv" % n), "wb") as f:
                f.write(os.urandom(1000 + n))
        db.open_db(os.path.join(self.data, "catfin.db"))
        drive.catalogue(self.src)
        self.show = library.item_id("show:paper moons")
        self.ep = [library.item_id("ep:paper moons|s01e%03d" % n) for n in range(1, 6)]

    def where(self):
        return [drive.where(e) for e in self.ep]

    def watched_long_ago(self, e, ago):
        state.save_progress("me", e, 95, 100)
        t = db.now() - ago
        db.run("UPDATE state SET watched_at=?, updated_at=? WHERE item_id=?", (t, t, e))

    def test_on_watch_clear_off(self):
        self.assertFalse(state.show_view("me", self.show)["keep_ready"])
        r = keep.set_on(self.data, "me", self.show, True)
        self.assertEqual(r["queued"], 3)
        self.assertEqual(self.where(), ["queued"] * 3 + ["drive"] * 2)
        catfin_drive.work(self.data, self.src, once=True)
        self.assertEqual(self.where(), ["server"] * 3 + ["drive"] * 2)
        # just watched: nothing leaves yet (a day by default; and never within minutes of playing)
        state.save_progress("me", self.ep[0], 95, 100)
        keep.after_watching(self.data, "me", self.ep[0])
        self.assertEqual(self.where()[:4], ["server"] * 3 + ["queued"])  # the next one is on its way
        keep.set_settings(after="now")
        keep.tick(self.data, "me", self.show)
        self.assertEqual(self.where()[0], "server")  # still within the quiet minutes after playing
        self.watched_long_ago(self.ep[0], 3600)
        self.assertEqual(keep.tick(self.data, "me", self.show)["removed"], 1)
        self.assertEqual(self.where()[0], "drive")
        self.assertEqual(state.item_view("me", self.ep[0])["watched"], True)  # the tick stays
        # a watched episode being played again stays
        self.watched_long_ago(self.ep[1], 3600)
        db.run("UPDATE state SET position=40 WHERE item_id=?", (self.ep[1],))
        keep.tick(self.data, "me", self.show)
        self.assertEqual(self.where()[1], "server")
        self.assertEqual(self.where()[3:], ["queued", "queued"])  # two watched: the next three are 3, 4 and 5
        # off: what is there stays, the waiting copies are dropped
        r = keep.set_on(self.data, "me", self.show, False)
        self.assertEqual(r["cancelled"], 2)
        self.assertEqual(self.where(), ["drive", "server", "server", "drive", "drive"])
        self.watched_long_ago(self.ep[2], 3600)
        keep.tick_all(self.data, "me")
        self.assertEqual(self.where()[2], "server")  # off: nothing is cleared any more

    def test_settings(self):
        self.assertEqual(keep.settings(), (3, 1))
        db.set_meta("keep_after", "week")  # (as it was kept before)
        self.assertEqual(keep.settings(), (3, 7))
        keep.set_settings(4, 12)
        self.assertEqual(keep.settings(), (4, 12))
        keep.set_settings(5, "never")
        self.assertEqual(keep.settings(), (5, "never"))
        for bad in ((0, None), (51, None), (None, "soon"), (None, 0), (None, 366)):
            with self.assertRaises(ValueError):
                keep.set_settings(*bad)
        self.assertEqual(state.still_watching(), 3)
        for k in (0, 7):
            state.set_still_watching(k)
            self.assertEqual(state.still_watching(), k)
        with self.assertRaises(ValueError):
            state.set_still_watching(-1)
        self.assertEqual(keep.set_on(self.data, "me", self.show, True)["queued"], 5)
        with self.assertRaises(KeyError):
            keep.set_on(self.data, "me", self.ep[0], True)  # a show only


class Logs(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)

    def test_rotation(self):
        real = logs.MAX
        logs.MAX = 300
        try:
            for i in range(20):
                logs.append(self.data, "media.jsonl", {"n": i, "pad": "x" * 40})
        finally:
            logs.MAX = real
        path = os.path.join(self.data, "logs", "media.jsonl")
        self.assertTrue(os.path.isfile(path + ".1"))
        self.assertLessEqual(os.path.getsize(path), 300 + 60)
        with open(path + ".1", encoding="utf-8") as f:
            older = [json.loads(x)["n"] for x in f]
        with open(path, encoding="utf-8") as f:
            newer = [json.loads(x)["n"] for x in f] if os.path.getsize(path) else []
        self.assertEqual(older + newer, list(range(20 - len(older) - len(newer), 20)))

    def test_clean_stall(self):
        self.assertEqual(logs.clean_stall({"position": 3, "visible": True, "device": "Phone#x", "what": 1}),
                         {"position": 3, "visible": True, "device": "Phone#x"})
        for bad in ({"position": "3"}, {"seconds": float("nan")}, {"visible": 1}, {"device": "x" * 200},
                    {"item": "nothex0000000000"}, {"net": {"rtt": "fast"}}, {"ahead": True}):
            with self.assertRaises(ValueError, msg=bad):
                logs.clean_stall(bad)

    def test_peer_path(self):
        status = {"Peer": {"k1": {"TailscaleIPs": ["100.64.0.9", "fd7a::9"], "CurAddr": "", "Relay": "zzz", "Active": True},
                           "k2": {"TailscaleIPs": ["100.64.0.7"], "CurAddr": "198.51.100.4:41641", "Relay": "zzz"}}}
        self.assertEqual(logs.peer_path(status, "100.64.0.9")["relay"], "zzz")
        self.assertFalse(logs.peer_path(status, "100.64.0.9")["direct"])
        self.assertTrue(logs.peer_path(status, "100.64.0.7")["direct"])
        self.assertEqual(logs.peer_path(status, "100.64.0.1"), {"found": False})
        self.assertIsNone(logs.peer_path(None, "100.64.0.9"))
        rec = logs.stall_record({"seconds": 1.5}, "100.64.0.7", status_fn=lambda: status)
        self.assertEqual(rec["tailscale"]["cur_addr"], "198.51.100.4:41641")

    def test_reader(self):
        stall = {"t": 1000.0, "item": "a" * 16, "seconds": 4.0, "ahead": 30.0, "peer": "p", "end": "playing"}
        media = [{"t": 950.0, "secs": 20.0, "item": "a" * 16, "peer": "p", "start": 0, "sent": 10, "want": 10, "end": "complete"},
                 {"t": 900.0, "secs": 5.0, "item": "a" * 16, "start": 0},       # long before the window
                 {"t": 990.0, "secs": 5.0, "item": "b" * 16, "start": 0},       # another video
                 {"t": 1002.0, "secs": 1.0, "item": "a" * 16, "peer": "q"}]     # another device
        self.assertEqual(catfin_stalls.around(stall, media, 60), media[:1])
        self.assertIn("buffered ahead 30.0 s", catfin_stalls.describe(stall, media, 60))


class Server(unittest.TestCase):
    """The HTTP side in dev mode (no owner check), on a free port."""

    @classmethod
    def setUpClass(cls):
        cls.data = tempfile.mkdtemp()
        p = os.path.join(cls.data, "library", "Film.2020", "Film.2020.mp4")
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f:
            f.write(bytes(range(256)) * 400)
        db.open_db(os.path.join(cls.data, "catfin.db"))
        library.scan(cls.data, do_probe=False)
        db.run("UPDATE files SET status='ok', mime='video/mp4'")
        catfin.CONF.update({"data": cls.data, "dev": True})
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), catfin.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        cls.fid = db.row("SELECT id FROM files")["id"]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        catfin.CONF["dev"] = False

    def test_range(self):
        req = urllib.request.Request(self.base + "/media/" + self.fid, headers={"Range": "bytes=0-99"})
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.status, 206)
            self.assertEqual(r.headers["Content-Range"], "bytes 0-99/%d" % (256 * 400))
            self.assertEqual(r.read(), bytes(range(100)))
        req = urllib.request.Request(self.base + "/media/" + self.fid, headers={"Range": "bytes=999999-"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 416)

    def test_request_threads_close_their_database(self):
        # every request runs on a thread of its own, and Python 3.14 frees a finished thread's connection only at the
        # garbage collector's rare full pass: left open, they used up the process's files and every request was refused
        made, closed, real = [], [], sqlite3.connect

        class Counted(sqlite3.Connection):  # only counted: using one from here while its own thread closes it can crash Python
            def close(self):
                super().close()
                closed.append(1)

        def spy(*a, **k):
            c = real(*a, factory=Counted, **k)
            made.append(c)
            return c

        db.sqlite3.connect = spy
        try:
            for _ in range(5):
                with urllib.request.urlopen(self.base + "/api/home") as r:
                    r.read()
        finally:
            db.sqlite3.connect = real
        self.assertGreaterEqual(len(made), 5)

        deadline = time.monotonic() + 5
        while len(closed) < len(made) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(closed), len(made))

    def test_not_dev_is_refused(self):
        catfin.CONF["dev"] = False
        try:
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(self.base + "/api/home")
            self.assertEqual(e.exception.code, 403)
        finally:
            catfin.CONF["dev"] = True

    def lines(self, name, want, wait=3):
        """The lines of <data>/logs/<name> that have every key/value of want (a response is logged once it has ended)."""
        path = os.path.join(self.data, "logs", name)
        deadline = time.monotonic() + wait
        while True:
            found = []
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    found = [r for r in map(json.loads, f) if all(r.get(k) == v for k, v in want.items())]
            if found or time.monotonic() > deadline:
                return found
            time.sleep(0.05)

    def post_stall(self, body, headers):
        req = urllib.request.Request(self.base + "/api/stall", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **headers})
        with urllib.request.urlopen(req) as r:
            return json.load(r)

    def test_media_log(self):
        req = urllib.request.Request(self.base + "/media/" + self.fid, headers={"Range": "bytes=1000-5999"})
        with urllib.request.urlopen(req) as r:
            self.assertEqual(len(r.read()), 5000)
        found = self.lines("media.jsonl", {"start": 1000, "want": 5000})
        self.assertEqual(len(found), 1)
        m = found[0]
        self.assertEqual((m["sent"], m["end"], m["status"], m["file"]), (5000, "complete", 206, self.fid))
        self.assertEqual(m["item"], db.row("SELECT item_id FROM files WHERE id=?", (self.fid,))["item_id"])
        for k in ("t", "secs", "max_gap", "max_write"):
            self.assertIsInstance(m[k], (int, float), k)

    def test_stall_is_kept_and_needs_the_page(self):
        iid = db.row("SELECT item_id FROM files WHERE id=?", (self.fid,))["item_id"]
        stall = {"t": 1700000000.5, "item": iid, "device": "Phone#abc123", "source": "server", "position": 612.4,
                 "ahead": 41.2, "buffered_end": 653.6, "ranges": 1, "ready_state": 2, "network_state": 2,
                 "after_seek": False, "startup": False, "visible": True, "seconds": 3.25, "end": "playing",
                 "net": {"type": "4g", "downlink": 7.5, "rtt": 100}, "extra": "dropped"}
        host = "127.0.0.1:%d" % self.httpd.server_address[1]
        page = {"X-Catfin": "1", "Sec-Fetch-Site": "same-origin", "Origin": "https://" + host, "Host": host}
        real, owner = security.is_owner, catfin.CONF.get("owner_login")
        security.is_owner = lambda *a, **k: True  # the owner, as if through tailscale serve
        catfin.CONF.update({"dev": False, "owner_login": "owner@example.com"})
        try:
            with self.assertRaises(urllib.error.HTTPError) as e:  # no X-Catfin header: not from the app's page
                self.post_stall(stall, {k: v for k, v in page.items() if k != "X-Catfin"})
            self.assertEqual(e.exception.code, 403)
            self.assertEqual(self.post_stall(stall, page), {"ok": True})
        finally:
            security.is_owner = real
            catfin.CONF.update({"dev": True, "owner_login": owner})
        found = self.lines("stalls.jsonl", {"t": 1700000000.5})
        self.assertEqual(len(found), 1)
        s = found[0]
        self.assertEqual((s["item"], s["ahead"], s["seconds"], s["end"], s["net"]["rtt"]), (iid, 41.2, 3.25, "playing", 100))
        self.assertNotIn("extra", s)
        self.assertIsNone(s["tailscale"])  # no device address from tailscale serve here
        with self.assertRaises(urllib.error.HTTPError) as e:  # a number that isn't one
            self.post_stall({**stall, "ahead": "lots"}, {})
        self.assertEqual(e.exception.code, 400)

    def test_home_and_bad_ids(self):
        with urllib.request.urlopen(self.base + "/api/home") as r:
            self.assertEqual(len(json.load(r)["films"]), 1)
        for path in ("/media/../catfin.db", "/media/zz", "/subs/" + self.fid + "/../../x.vtt"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(self.base + path)
            self.assertEqual(e.exception.code, 404, path)


if __name__ == "__main__":
    unittest.main()
