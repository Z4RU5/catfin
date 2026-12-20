"""Catfin's own menu on the TV: the page a Chromecast shows while nothing plays there (web/tv.html), and its line to the
phone, which is the remote control.

The cast agent (catfin_cast.py) opens the page with DashCast, a public receiver app that does nothing but go to an
address it is given, so no app of our own has to be registered with Google. The page lives where the video lives: on the
home network, only while a Chromecast is in use, only for that Chromecast, under a long random path. It can look through
the collection, get something ready and start something; nothing else of Catfin is reachable there.

Everything is below <path>/:  (nothing), tv.js, tv.css, app.css, icons.js, icon.png: the page
  home, show/<id>, item/<id>     what the app's own pages get (state.py)
  art/<id>/<kind>.jpg, thumb/<file id>/<second>.jpg     pictures the server already has, in the size the TV shows them
  keys?after=<n>                 a line that stays open: the remote's buttons, each as it is pressed (server-sent events)
  here?n=<n>&ms=<ms>&c=<count>&worst=<ms>&paint=<ms>&long=<ms>   the page is still there; that button was on the screen so long after it had
                                 arrived; how many there were since the last word, the slowest of them, the
                                 longest one took to show without waiting, and the longest the page was busy
  here?about=<words>             what kind of device and browser it is
  POST play {item, start, place}, POST ready {item}
"""
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

import drive
import state
import stream

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
PAGE = {"": ("tv.html", "text/html; charset=utf-8"), "tv.js": ("tv.js", "text/javascript; charset=utf-8"),
        "tv.css": ("tv.css", "text/css; charset=utf-8"), "app.css": ("app.css", "text/css; charset=utf-8"),
        "icons.js": ("icons.js", "text/javascript; charset=utf-8"),
        "icon.png": ("icons/icon-192.png", "image/png")}
KEYS = ("up", "down", "left", "right", "ok", "back", "home", "play")
WAIT = 15          # seconds without a button before a sign of life goes over the line
KEEP = 64          # buttons remembered for a page whose line broke
WIDTH = {"poster": 270, "still": 480, "backdrop": 960}  # a Chromecast takes long to unpack a picture, and to shrink it
_shrinking = threading.BoundedSemaphore(2)
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def small(path, kind):
    """The picture as wide as the TV shows it, made once and kept beside the original; the original when that fails."""
    out = os.path.join(os.path.dirname(path), "tv-%s-%d.jpg" % (kind, WIDTH[kind]))
    with _shrinking:
        try:
            if os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(path):
                return out
            tmp = "%s.%d.tmp.jpg" % (out, threading.get_ident())
            r = subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-v", "error", "-y", "-threads", "1", "-i", path, "-frames:v", "1",
                                "-vf", "scale='min(%d,iw)':-2" % WIDTH[kind], "-q:v", "4", tmp], stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
            if r.returncode == 0:
                os.replace(tmp, out)
                return out
            if os.path.exists(tmp):
                os.remove(tmp)
        except (OSError, subprocess.SubprocessError):
            pass
    return path


class Menu:
    """What one evening's menu knows. The page and the remote come in on different threads."""

    def __init__(self, data, user, play):
        self.data, self.user, self.play = data, user, play  # play(item, from the start): raises with words when it can't
        self.at = "/" + secrets.token_urlsafe(24)
        self.more = threading.Condition()
        self.keys, self.n = [], 0      # (number, button, when)
        self.took = 0                  # the phone's slowest way here and back since the last line in the log, ms
        self.over, self.round = False, 0  # round: how often the page was opened
        self.seen = 0.0                # when the page last asked for something (monotonic), 0: not since it was opened
        self.place, self.notice = None, None  # where it was when a video started; why that video ended

    # --- the remote
    def press(self, keys, took=None):
        with self.more:
            self.took = max(self.took, took if isinstance(took, int) else 0)
            for k in keys:
                self.n += 1
                self.keys.append((self.n, k, time.monotonic()))
            del self.keys[:-KEEP]
            self.more.notify_all()

    def opening(self, notice=None):
        """The page is about to be opened (again): buttons meant for the one before are no longer wanted."""
        with self.more:
            self.seen, self.notice = 0.0, notice
            self.round += 1
            self.keys.clear()
            self.more.notify_all()

    def close(self):
        with self.more:
            self.over = True
            self.more.notify_all()

    def wait(self, after, mine):
        """The buttons after that one, as soon as there are any: [(number, button)], or None when the page whose round this
        is isn't wanted any more."""
        with self.more:
            self.more.wait_for(lambda: self.over or self.n > after or self.round != mine, WAIT)
            if self.over or self.round != mine:
                return None
            return [(n, k) for n, k, _ in self.keys if n > after]

    def line(self, h, after):
        """The remote's buttons, for as long as the page is there."""
        with self.more:
            mine, after = self.round, min(after, self.n)  # (a number from another evening)
            if self.over:
                time.sleep(1)  # (the page comes back at once; its server is about to close)
        h.close_connection = True
        h.send_response(200)
        for k, v in {**HEADERS, "Content-Type": "text/event-stream", "Connection": "close"}.items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(b"retry: 300\n\n")
        while True:
            got = self.wait(after, mine)
            if got is None:
                return
            after = got[-1][0] if got else after
            h.wfile.write(("".join("id: %d\ndata: %s\n\n" % one for one in got) or ":\n\n").encode())  # (each by itself)

    def here(self, q):
        with self.more:
            if self.seen:  # (else: the page before this one)
                self.seen = time.monotonic()
            t = next((t for n, _, t in self.keys if str(n) == q.get("n")), None)
        if q.get("about"):
            print("the TV: %s" % re.sub(r"[^ -~]", "?", q["about"])[:300], file=sys.stderr, flush=True)
        if t and (q.get("ms") or "").isdigit():
            took, self.took = self.took, 0
            many = {k: int(q[k]) if (q.get(k) or "").isdigit() else 0 for k in ("c", "worst", "paint", "long")}
            print("the TV's menu: a button was on the screen after %d ms, %s of them the TV's own work; %d since the last line, the slowest %d ms on the TV (%d to show it, the page busy for up to %d); the phone's way here and back up to %d ms"
                  % ((time.monotonic() - t) * 1000, q["ms"], many["c"], many["worst"], many["paint"], many["long"], took), file=sys.stderr, flush=True)

    # --- the page
    def answer(self, h, head=False):
        """A GET from the Chromecast, below self.at."""
        h.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # (else small answers wait 40 ms for company)
        url = urlsplit(h.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        rest = url.path[len(self.at) + 1:]
        if rest in PAGE:
            name, kind = PAGE[rest]
            return self.file(h, os.path.join(WEB, *name.split("/")), kind, head)
        if rest == "keys":
            last = h.headers.get("Last-Event-ID") or q.get("after") or "0"
            return self.line(h, int(last) if last.isdigit() else 0)
        if rest == "here":
            self.here(q)
            return self.json(h, {})
        if rest == "home":
            home = state.home(self.user)
            with self.more:
                out = {**{k: home[k] for k in ("continue", "shows", "films", "watched", "stopped")}, "n": self.n, "place": self.place, "notice": self.notice}
                self.notice, self.seen = None, time.monotonic()  # (only now is the page really there)
            return self.json(h, out)  # (not under the lock: a TV that stops reading would hold up the remote)
        m = re.fullmatch(r"(show|item)/([0-9a-f]{16})", rest)
        if m:
            view = (state.show_view if m.group(1) == "show" else state.item_view)(self.user, m.group(2))
            return self.json(h, view or {"error": "It isn’t in the collection any more."}, 200 if view else 404)
        m = re.fullmatch(r"art/([0-9a-f]{16})/(poster|backdrop|still)\.jpg", rest)
        if m:
            path = os.path.join(self.data, "meta", m.group(1), m.group(2) + ".jpg")
            return self.file(h, small(path, m.group(2)) if os.path.isfile(path) else path, "image/jpeg", head, "private, max-age=86400")
        m = re.fullmatch(r"thumb/([0-9a-f]{16})/(\d{1,6})\.jpg", rest)
        if m:  # (only the ones the app has had made: this process runs no ffmpeg)
            return self.file(h, os.path.join(self.data, "thumbs", "%s-%d.jpg" % (m.group(1), int(m.group(2)) // 10 * 10)), "image/jpeg", head, "private, max-age=86400")
        self.json(h, {"error": "not found"}, 404)

    def act(self, h, body):
        """A POST from the page: start something, or get it ready."""
        rest, iid = urlsplit(h.path).path[len(self.at) + 1:], body.get("item")
        if rest not in ("play", "ready") or not isinstance(iid, str) or not re.fullmatch(r"[0-9a-f]{16}", iid):
            return self.json(h, {"error": "not found"}, 404)
        try:
            if (state.item(iid) or {}).get("kind") not in ("episode", "film"):
                raise KeyError(iid)
            if rest == "ready":
                return self.json(h, drive.get(iid))
            self.play(iid, bool(body.get("start")))
            self.place = body.get("place")
            self.json(h, {"ok": True})
        except KeyError:
            self.json(h, {"error": "It isn’t in the collection any more."}, 404)
        except Exception as e:  # noqa: BLE001 - in words, for the screen
            self.json(h, {"error": str(e) or "That didn’t work."}, 409)

    # --- answers
    def json(self, h, out, code=200):
        body = json.dumps(out).encode()
        h.send_response(code)
        for k, v in {**HEADERS, "Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(body))}.items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(body)

    def file(self, h, path, kind, head, cache="no-store"):
        if not os.path.isfile(path):
            return self.json(h, {"error": "not found"}, 404)
        stream.send_file(h, path, kind, head, {**HEADERS, "Cache-Control": cache})
