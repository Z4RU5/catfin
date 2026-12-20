"""A stand-in Chromecast for the tests and for trying the remote control without a TV: it speaks the same protocol, reads
the video's first bytes and the subtitles from the address it is given, and then only counts the seconds. Given a page to
show (DashCast), it asks that for the remote's buttons, as Catfin's menu does, and writes them down.

  python tests/fake_chromecast.py cert.pem key.pem [port]     with a self-signed certificate, as a real one has
"""
import json
import os
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import castv2  # noqa: E402

DASHCAST, NS_DASHCAST = "84912283", "urn:x-cast:com.madmod.dashcast"


class FakeChromecast:
    def __init__(self, port=0, tls=None, speed=1.0, log=None, can_rate=True, seek_cost=0.0):
        # speed: its clock against the real one (a speaker that runs a little fast); can_rate: does it take SET_PLAYBACK_RATE;
        # seek_cost: seconds it stands still after a jump, finding the place
        self.tls, self.speed, self.log = tls, speed, log or (lambda *a: None)
        self.can_rate, self.seek_cost, self.rate, self.stream = can_rate, seek_cost, 1.0, {"level": 1.0, "muted": False}
        self.play_cost = 0.0  # seconds it buffers after a PLAY from paused before it really plays (a real TV: about 0.6)
        self.server = socket.create_server(("127.0.0.1", port))
        self.port = self.server.getsockname()[1]
        self.lock = threading.RLock()
        self.conns, self.app, self.apps_started = [], None, 0
        self.volume = {"level": 0.5, "muted": False}
        self.media, self.media_id = None, 0   # {contentId, ...} as loaded
        self.state, self.reason, self.pos, self.t, self.tracks = "IDLE", None, 0.0, time.monotonic(), []
        self.heard, self.fetched = [], {}     # every message type; url -> (status, bytes)
        self.page, self.pages, self.pressed = None, 0, []  # the page it shows, how many it was sent to, the buttons that page heard
        self.shows_pages = True               # False: DashCast starts, but the page never comes
        self.launch_takes = 0                 # seconds until an app that was asked for is there
        self.lose_play = 0                    # so many PLAYs are answered but not done
        self.deaf = 0                         # so many STOPs are lost, as a real one does when the sender hangs up
        threading.Thread(target=self._accept, daemon=True).start()
        threading.Thread(target=self._clock, daemon=True).start()

    # --- the outside world
    def drop(self):
        """Wi-Fi gone: every connection breaks, what plays plays on."""
        with self.lock:
            for c in self.conns:
                try:
                    c.shutdown(socket.SHUT_RDWR)  # (close() alone waits for the reader)
                except OSError:
                    pass
                c.close()
            self.conns = []

    def other_app(self):
        with self.lock:
            self.app = {"appId": "OTHER", "sessionId": "x", "transportId": "other", "displayName": "Something else"}
            self.state = "IDLE"
            self._tell_device()

    def _show(self, url, session):
        """What the menu's page does: it loads, then asks for buttons until something else is on the screen."""
        here = lambda: self.app and self.app["sessionId"] == session  # noqa: E731
        try:
            for part in ("", "home"):
                urllib.request.urlopen(url + part, timeout=5).close()
            n = 0
            while here():
                with urllib.request.urlopen("%skeys?after=%d" % (url, n), timeout=30) as r:
                    for line in r:  # (server-sent events)
                        if not here():
                            break
                        what, _, rest = line.decode().strip().partition(": ")
                        if what == "id":
                            n = int(rest)
                        elif what == "data":
                            self.pressed += rest.split()
                            self.log("BUTTONS", rest)
        except (OSError, ValueError):
            pass

    def position(self):
        return self.pos + (max(0.0, time.monotonic() - self.t) * self.speed * self.rate if self.state == "PLAYING" else 0)

    # --- the wire
    def _accept(self):
        while True:
            try:
                c, _ = self.server.accept()
                if self.tls:
                    c = self.tls.wrap_socket(c, server_side=True)
            except ssl.SSLError:
                continue
            except OSError:
                return
            with self.lock:
                self.conns.append(c)
            threading.Thread(target=self._read, args=(c,), daemon=True).start()

    def _read(self, c):
        f = c.makefile("rb")
        try:
            while True:
                head = f.read(4)
                if len(head) < 4:
                    return
                src, dest, ns, m = castv2.decode(f.read(struct.unpack(">I", head)[0]))
                with self.lock:
                    self._hear(c, src, dest, ns, m)
        except (OSError, ValueError):
            pass

    def _send(self, c, src, dest, ns, m):
        try:
            c.sendall(castv2.encode(src, dest, ns, m))
        except OSError:
            pass

    def _tell_device(self, c=None, rid=0):
        m = {"type": "RECEIVER_STATUS", "requestId": rid, "status": {"volume": self.volume, **({"applications": [self.app]} if self.app else {})}}
        for x in [c] if c else self.conns:
            self._send(x, "receiver-0", "*", castv2.NS_RECEIVER, m)

    def _tell_media(self, c=None, rid=0, full=False):
        if not self.app:
            return
        finding = self.state == "PLAYING" and time.monotonic() < self.t  # (after a jump, while it finds the place)
        st = {"mediaSessionId": self.media_id, "playerState": "BUFFERING" if finding else self.state, "currentTime": self.position(), "playbackRate": self.rate,
              "activeTrackIds": self.tracks, "volume": dict(self.stream)}
        if self.state == "IDLE" and self.reason:
            st["idleReason"] = self.reason
        if full:
            st["media"] = self.media
        for x in [c] if c else self.conns:
            self._send(x, self.app["transportId"], "*", castv2.NS_MEDIA, {"type": "MEDIA_STATUS", "requestId": rid, "status": [st] if self.media else []})

    def _clock(self):
        while True:
            time.sleep(0.02)
            with self.lock:
                if self.state == "PLAYING" and self.media and self.position() >= self.media["duration"]:
                    self.state, self.reason = "IDLE", "FINISHED"
                    self._tell_media()

    def _fetch(self, url, span=None):
        try:
            q = urllib.request.Request(url, headers={"Range": span} if span else {})
            with urllib.request.urlopen(q, timeout=5) as r:
                self.fetched[url] = (r.status, len(r.read()), r.headers.get("Access-Control-Allow-Origin"), r.headers.get("Content-Type"))
        except OSError as e:
            self.fetched[url] = (getattr(e, "code", 0), 0, None, None)
        return self.fetched[url][0]

    def _at(self, pos, state):
        self.pos, self.t, self.state = pos, time.monotonic(), state

    def _hear(self, c, src, dest, ns, m):
        kind, rid = m.get("type"), m.get("requestId", 0)
        if kind not in ("PING", "GET_STATUS", "CONNECT"):
            self.heard.append(kind)
            self.log(kind, json.dumps({k: v for k, v in m.items() if k not in ("type", "requestId")}, ensure_ascii=False)[:1500])
        if kind == "PING":
            return self._send(c, dest, src, ns, {"type": "PONG"})
        if ns == castv2.NS_RECEIVER:
            if kind == "LAUNCH" and self.launch_takes and not m.get("late"):
                def later():
                    time.sleep(self.launch_takes)
                    with self.lock:
                        self._hear(c, src, dest, ns, {**m, "late": True})
                threading.Thread(target=later, daemon=True).start()
                return
            if kind == "LAUNCH":
                self.apps_started += 1
                page = m["appId"] == DASHCAST
                self.app = {"appId": m["appId"], "sessionId": "s%d" % self.apps_started, "transportId": "t%d" % self.apps_started,
                            "displayName": "DashCast" if page else "Default Media Receiver", "namespaces": [{"name": NS_DASHCAST if page else castv2.NS_MEDIA}]}
                self.media, self.state, self.page = None, "IDLE", None
            elif kind == "STOP" and self.deaf:
                self.deaf -= 1
                return
            elif kind == "STOP":
                if self.app and m.get("sessionId") == self.app["sessionId"]:
                    self.app, self.media, self.state, self.page = None, None, "IDLE", None
            elif kind == "SET_VOLUME":
                self.volume.update(m["volume"])
            return self._tell_device(c, rid)
        if ns == NS_DASHCAST and self.app and dest == self.app["transportId"] and self.page is None and self.shows_pages:
            self.page, self.pages = m["url"], self.pages + 1  # (it has left for that page: no second message reaches it)
            threading.Thread(target=self._show, args=(m["url"], self.app["sessionId"]), daemon=True).start()
            return
        if ns != castv2.NS_MEDIA or not self.app or dest != self.app["transportId"]:
            return
        if kind == "LOAD":
            md = m["media"]
            ok = self._fetch(md["contentId"], "bytes=0-99") == 206 and all(self._fetch(t["trackContentId"]) == 200 for t in md.get("tracks", []))
            if not ok:
                return self._send(c, dest, src, ns, {"type": "LOAD_FAILED", "requestId": rid})
            self.media, self.media_id, self.tracks, self.reason = md, self.media_id + 1, m.get("activeTrackIds", []), None
            self.rate, self.stream = 1.0, {"level": 1.0, "muted": False}
            self._at(m.get("currentTime", 0), "PLAYING" if m.get("autoplay", True) else "PAUSED")
            return self._tell_media(c, rid, True)
        if kind == "GET_STATUS":
            return self._tell_media(c, rid, True)
        if not self.media or m.get("mediaSessionId") != self.media_id:
            return self._send(c, dest, src, ns, {"type": "INVALID_REQUEST", "requestId": rid})
        if kind == "PLAY" and self.lose_play:
            self.lose_play -= 1  # (as a real one did once: the press was answered, but it stayed paused)
        elif kind == "PLAY":
            was = self.state
            self._at(self.position(), "PLAYING")
            if was == "PAUSED":
                self.t += self.play_cost
        elif kind == "PAUSE":
            self._at(self.position(), "PAUSED")
        elif kind == "SEEK":
            self._at(m["currentTime"], "PLAYING" if m.get("resumeState") == "PLAYBACK_START" else self.state)
            self.t += self.seek_cost
        elif kind == "SET_PLAYBACK_RATE":
            if not self.can_rate:
                return self._send(c, dest, src, ns, {"type": "INVALID_REQUEST", "requestId": rid, "reason": "INVALID_COMMAND"})
            self._at(self.position(), self.state)
            self.rate = m["playbackRate"]
        elif kind == "SET_VOLUME":
            self.stream.update(m["volume"])
        elif kind == "EDIT_TRACKS_INFO":
            self.tracks = m["activeTrackIds"]
        self._tell_media(c, rid)


if __name__ == "__main__":
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(sys.argv[1], sys.argv[2])
    fake = FakeChromecast(int(sys.argv[3]) if len(sys.argv) > 3 else castv2.PORT, tls, log=lambda *a: print(*a, flush=True))
    print("a Chromecast that isn't one, on 127.0.0.1:%d" % fake.port, flush=True)
    while True:
        time.sleep(60)
