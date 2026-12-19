"""Catfin's own menu on the TV: the page a Chromecast shows while nothing plays there (web/tv.html), and its line to the
phone, which is the remote control.

The cast agent (catfin_cast.py) opens the page with DashCast, a public receiver app that does nothing but go to an
address it is given, so no app of our own has to be registered with Google. The page lives where the video lives: on the
home network, only while a Chromecast is in use, only for that Chromecast, under a long random path. It can look through
the collection, get something ready and start something; nothing else of Catfin is reachable there.

Everything is below <path>/:  (nothing), tv.js, tv.css, icons.js, icon.png: the page
  home, show/<id>, item/<id>     what the app's own pages get (state.py)
  art/<id>/<kind>.jpg, thumb/<file id>/<second>.jpg     pictures the server already has
  keys?after=<n>                 waits for the remote's buttons
  POST play {item, start, place}, POST ready {item}
"""
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

import drive
import state
import stream

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
PAGE = {"": ("tv.html", "text/html; charset=utf-8"), "tv.js": ("tv.js", "text/javascript; charset=utf-8"),
        "tv.css": ("tv.css", "text/css; charset=utf-8"), "icons.js": ("icons.js", "text/javascript; charset=utf-8"),
        "icon.png": ("icons/icon-192.png", "image/png")}
KEYS = ("up", "down", "left", "right", "ok", "back", "home", "play")
WAIT = 20          # seconds a question for the next button stays open
KEEP = 64          # buttons remembered for a page that is slow to ask
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


class Menu:
    """What one evening's menu knows. The page and the remote come in on different threads."""

    def __init__(self, data, user, play):
        self.data, self.user, self.play = data, user, play  # play(item, from the start): raises with words when it can't
        self.at = "/" + secrets.token_urlsafe(24)
        self.more = threading.Condition()
        self.keys, self.n = [], 0      # (number, button)
        self.over, self.round = False, 0  # round: how often the page was opened
        self.seen = 0.0                # when the page last asked for something (monotonic), 0: not since it was opened
        self.place, self.notice = None, None  # where it was when a video started; why that video ended

    # --- the remote
    def press(self, keys):
        with self.more:
            for k in keys:
                self.n += 1
                self.keys.append((self.n, k))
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

    def wait(self, after):
        with self.more:
            if after > self.n:  # (a number from another evening)
                after = self.n
            if self.over:
                time.sleep(1)  # (the page asks again at once; its server is about to close)
            mine = self.round
            self.more.wait_for(lambda: self.over or self.n > after or self.round != mine, WAIT)
            if self.round == mine and self.seen:  # (else: the page before this one, still asking)
                self.seen = time.monotonic()
            return {"n": self.n, "keys": [k for n, k in self.keys if n > after]}

    # --- the page
    def answer(self, h, head=False):
        """A GET from the Chromecast, below self.at."""
        url = urlsplit(h.path)
        rest = url.path[len(self.at) + 1:]
        if rest in PAGE:
            name, kind = PAGE[rest]
            return self.file(h, os.path.join(WEB, *name.split("/")), kind, head)
        if rest == "keys":
            try:
                after = int(parse_qs(url.query).get("after", ["0"])[0])
            except ValueError:
                after = 0
            return self.json(h, self.wait(after))
        if rest == "home":
            home = state.home(self.user)
            with self.more:
                out = {**{k: home[k] for k in ("continue", "shows", "films", "watched")}, "n": self.n, "place": self.place, "notice": self.notice}
                self.notice, self.seen = None, time.monotonic()  # (only now is the page really there)
            return self.json(h, out)  # (not under the lock: a TV that stops reading would hold up the remote)
        m = re.fullmatch(r"(show|item)/([0-9a-f]{16})", rest)
        if m:
            view = (state.show_view if m.group(1) == "show" else state.item_view)(self.user, m.group(2))
            return self.json(h, view or {"error": "It isn’t in the collection any more."}, 200 if view else 404)
        m = re.fullmatch(r"art/([0-9a-f]{16})/(poster|backdrop|still)\.jpg", rest)
        if m:
            return self.file(h, os.path.join(self.data, "meta", m.group(1), m.group(2) + ".jpg"), "image/jpeg", head, "private, max-age=86400")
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
