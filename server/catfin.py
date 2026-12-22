#!/usr/bin/env python3
"""Catfin: a media server for your own series, films and audiobooks (Python standard library; ffmpeg for probing and converting).

Listens on 127.0.0.1 only; the one way in is `tailscale serve --bg --https=8446 http://127.0.0.1:8098`. Owner only and
fail closed: who is connecting comes from Tailscale (security.py), so there is no login screen. See the README.

  catfin.py --config /etc/catfin/config.json
      {"owner_login": "you@example.com", "port": 8098, "data": "/srv/data/catfin", "trusted_uids": [0],
       "usb_mount": "/mnt/catfin-usb", "server_name": "the server"}
  catfin.py --dev --data <folder> [--port 8098]      on Windows only: no owner check, for trying it on a PC
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import books  # noqa: E402
import cast  # noqa: E402
import convert  # noqa: E402
import db  # noqa: E402
import drive  # noqa: E402
import fmp4  # noqa: E402
import keep  # noqa: E402
import library  # noqa: E402
import logs  # noqa: E402
import security  # noqa: E402
import state  # noqa: E402
import stream  # noqa: E402

WEB = os.path.join(os.path.dirname(HERE), "web")
STATIC = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/app.css": "app.css",
          "/player.js": "player.js", "/cast.js": "cast.js", "/stream.js": "stream.js", "/offline.js": "offline.js", "/books.js": "books.js", "/books.css": "books.css", "/icons.js": "icons.js", "/native.js": "native.js", "/app/catfin.apk": "app/catfin.apk", "/sw.js": "sw.js", "/manifest.webmanifest": "manifest.webmanifest",
          "/icons/icon.svg": "icons/icon.svg", "/icons/icon-192.png": "icons/icon-192.png",
          "/icons/icon-512.png": "icons/icon-512.png", "/icons/icon-maskable.png": "icons/icon-maskable.png"}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".webmanifest": "application/manifest+json; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".apk": "application/vnd.android.package-archive"}
SECURITY = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cross-Origin-Resource-Policy": "same-origin"}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
       "connect-src 'self'; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
ID = re.compile(r"^[0-9a-f]{16}$")
CONF = {"owner_login": "", "data": "/srv/data/catfin", "port": 8098, "trusted_uids": [0], "usb_mount": "/mnt/catfin-usb", "server_name": "the server",
        "proc_root": "/proc", "dev": False}
STARTED = time.time()


def version():
    try:
        with open(os.path.join(os.path.dirname(HERE), "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "dev"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True  # (else small answers wait 40 ms for company)
    server_version, sys_version = "catfin", ""

    def log_message(self, fmt, *args):  # journald gets errors only
        pass

    def finish(self):
        # each connection has a thread of its own, which ends here: its database connection goes with it
        try:
            super().finish()
        finally:
            db.close()

    # --- who
    def user(self):
        """The owner's login, or None (then the answer is 403)."""
        if CONF["dev"]:
            return "dev"
        ok = security.is_owner(self.headers, self.client_address, self.server.server_address, CONF["owner_login"],
                               tuple(CONF["trusted_uids"]), CONF["proc_root"])
        return CONF["owner_login"].lower() if ok else None

    # --- answers
    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None, head=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        for k, v in {**SECURITY, "Content-Type": ctype, "Content-Length": str(len(body)), **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def api(self, body, code=200, head=False):
        self.send(code, body, extra={"Cache-Control": "no-store"}, head=head)

    def deny(self, code=403, text="not allowed\n", head=False):
        self.close_connection = True
        self.send(code, text, "text/plain; charset=utf-8", {"Allow": "GET, HEAD, POST"}, head)

    def do_GET(self):
        self.answer(False)

    def do_HEAD(self):
        self.answer(True)

    def do_PUT(self):
        self.deny(405 if self.user() else 403, "not allowed\n")

    do_DELETE = do_PATCH = do_OPTIONS = do_PUT

    def answer(self, head):
        user = self.user()
        if not user:
            return self.deny(head=head)
        path = unquote(urlsplit(self.path).path)
        try:
            if path in STATIC:
                return self.static(STATIC[path], head)
            if path.startswith("/media/"):
                return self.media(path[7:], head)
            if path.startswith("/subs/"):
                return self.subs(path[6:], head)
            if path.startswith("/art/"):
                return self.art(path[5:], head)
            if path.startswith("/thumb/"):
                return self.thumb(path[7:], head)
            if path == "/api/status":
                return self.api(status(), head=head)
            if path == "/api/home":
                return self.api({**state.home(user), "listening": books.listening(user)}, head=head)
            if path == "/api/books":
                return self.api(books.shelf(user), head=head)
            if path == "/api/drive":
                return self.api(drive.status(), head=head)
            if path == "/api/prefs":
                return self.api(prefs(), head=head)
            if path in ("/api/cast", "/api/cast/devices"):  # the Chromecast (catfin_cast.py): what plays there; which there are
                return self.api(cast.ask({"do": "devices" if path.endswith("s") else "status"}), head=head)
            m = re.fullmatch(r"/api/(show|item)/([0-9a-f]{16})", path)
            if m:
                view = state.show_view(user, m.group(2)) if m.group(1) == "show" else state.item_view(user, m.group(2)) or books.view(user, m.group(2))
                return self.api(view, head=head) if view else self.api({"error": "not found"}, 404, head)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
            return
        self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)

    def static(self, name, head):
        full = os.path.join(WEB, *name.split("/"))
        if not os.path.isfile(full):
            return self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)
        st = os.stat(full)
        etag = '"%x-%x"' % (st.st_mtime_ns, st.st_size)
        extra = {"ETag": etag, "Cache-Control": "no-cache"}
        if name.endswith(".html"):
            extra["Content-Security-Policy"] = CSP
        if name == "sw.js":
            extra["Service-Worker-Allowed"] = "/"
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            for k, v in {**SECURITY, **extra, "Content-Length": "0"}.items():
                self.send_header(k, v)
            return self.end_headers()
        with open(full, "rb") as f:
            body = f.read()
        self.send(200, body, TYPES.get(os.path.splitext(name)[1], "application/octet-stream"), extra, head)

    def inside_data(self, rel):
        base = os.path.realpath(CONF["data"])
        full = os.path.realpath(os.path.join(base, *rel.split("/")))
        return full if os.path.commonpath([full, base]) == base and os.path.isfile(full) else None

    def media(self, fid, head):
        fid, _, piece = fid.partition("/")  # <id>: the file; <id>/...: in pieces (fmp4.py)
        if not ID.match(fid):
            return self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)
        f = db.row("SELECT play_path, mime, item_id FROM files WHERE id=? AND role IN ('video','audio')", (fid,))
        full = f and self.inside_data(f["play_path"] or "")
        if not full:
            return self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)
        if piece:
            return self.pieces(fid, f["item_id"], full, piece, head)
        mime = stream.TYPES.get(os.path.splitext(full)[1].lower()) or f["mime"] or "video/mp4"
        if mime == "video/x-matroska":
            mime = "video/webm"  # Chrome plays Matroska with codecs it knows only when it's called WebM ("Try anyway")
        sent = stream.send_file(self, full, mime, head, SECURITY)
        if sent:  # the media log (logs.py): how fast this response went out, for catfin_stalls.py
            logs.append(CONF["data"], "media.jsonl", {**sent, "file": fid, "item": f["item_id"], "peer": self.peer()})

    def pieces(self, fid, iid, full, name, head):
        """The same video in short pieces, for the player's own buffer (web/stream.js). 404 when this file can't be cut
        (the player then takes it whole), 409 when it has changed since the player got the list."""
        m = re.fullmatch(r"index\.json|init\.mp4|(\d{1,6})\.m4s", name)
        if not m:
            return self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)
        try:
            f = fmp4.open_file(full)
            if name == "index.json":
                return self.api(f.index(), head=head)
            if parse_qs(urlsplit(self.path).query).get("v") != [f.v]:
                return self.api({"error": "the file has changed"}, 409, head)
            parts = [f.init()] if name == "init.mp4" else f.piece(int(m.group(1)))
        except (fmp4.Unsupported, IndexError) as e:
            return self.api({"error": str(e)}, 404, head)
        sent = stream.send_parts(self, full, parts, "video/mp4", head, SECURITY)
        if sent and m.group(1):
            logs.append(CONF["data"], "media.jsonl", {**sent, "file": fid, "item": iid, "peer": self.peer(), "piece": int(m.group(1))})

    def peer(self):
        """The device's Tailscale address, as tailscale serve passes it on (for the logs only, never for access)."""
        v = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
        return v[:64] or None

    def subs(self, rest, head):
        m = re.fullmatch(r"([0-9a-f]{16})/(\d{1,3})\.vtt", rest)
        full = m and self.inside_data("converted/%s.%d.vtt" % (m.group(1), int(m.group(2))))
        if not full:
            return self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)
        stream.send_file(self, full, "text/vtt; charset=utf-8", head, SECURITY)

    def art(self, rest, head):
        """Posters, backgrounds and stills that catfin_meta.py saved on the server (a phone never goes to the internet)."""
        m = re.fullmatch(r"([0-9a-f]{16})/(poster|backdrop|still|cover|web-\d|frame-\d)\.jpg", rest)
        full = m and self.inside_data("meta/%s/%s.jpg" % (m.group(1), m.group(2)))
        if not full:
            return self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)
        stream.send_file(self, full, "image/jpeg", head, {**SECURITY, "Cache-Control": "private, max-age=86400"})

    def thumb(self, rest, head):
        """A frame from a video at a second (rounded to 10 s), made once with ffmpeg and kept: where you stopped."""
        m = re.fullmatch(r"([0-9a-f]{16})/(\d{1,6})\.jpg", rest)
        if not m:
            return self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)
        full = make_thumb(m.group(1), int(m.group(2)) // 10 * 10)
        if not full:
            return self.send(404, "not found\n", "text/plain; charset=utf-8", head=head)
        stream.send_file(self, full, "image/jpeg", head, {**SECURITY, "Cache-Control": "private, max-age=604800"})

    # --- writes: owner, and only from the app's own page
    def do_POST(self):
        self.close_connection = True
        user = self.user()
        if not user:
            return self.deny()
        if not CONF["dev"] and not security.own_fetch(self.headers):
            return self.deny(403, "refused: not from this page\n")
        try:
            n = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            n = -1
        if self.headers.get("Transfer-Encoding") or n < 0 or n > 65536:
            return self.deny(413, "too big\n")
        try:
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.api({"error": "bad json"}, 400)
        path = urlsplit(self.path).path
        iid = body.get("item")
        season = body.get("season")
        try:
            if path == "/api/rescan":
                books.scan_in_background(CONF["data"])
                return self.api({"started": library.scan_in_background(CONF["data"])})
            if path == "/api/prefs":
                return self.api(set_prefs(body))
            if path == "/api/stall":  # the player waited for data while playing: kept for catfin_stalls.py
                logs.append(CONF["data"], "stalls.jsonl", logs.stall_record(body, self.peer()))
                return self.api({"ok": True})
            if path == "/api/cast" and (iid is None or isinstance(iid, str) and ID.match(iid)):  # its remote control
                return self.api(cast.ask({k: body.get(k) for k in ("do", "item", "device", "position", "level", "muted", "lang", "key", "from", "no", "took", "menu")}))
            if not isinstance(iid, str) or not ID.match(iid):
                return self.api({"error": "bad item"}, 400)
            if season is not None and (not isinstance(season, int) or not 0 <= season < 1000):
                return self.api({"error": "bad season"}, 400)
            if path == "/api/tracks":  # the player's Audio & subtitles choice, kept for the whole show or film
                a, s = body.get("audio"), body.get("subs")
                for v, ok in ((a, r"[a-z]{2,3}|orig"), (s, r"[a-z]{2,3}(:[^\x00-\x1f]{1,200})?")):  # (subtitles: probe.pick_sub)
                    if v is not None and v != "off" and not re.fullmatch(ok, str(v)):
                        return self.api({"error": "bad language"}, 400)
                if a == "off":
                    return self.api({"error": "bad language"}, 400)
                if not db.row("SELECT 1 FROM items WHERE id=?", (iid,)):
                    return self.api({"error": "not found"}, 404)
                return self.api({"redo": convert.set_track_pref(iid, a, s)})
            if path == "/api/get":
                return self.api(drive.get(iid, season))
            if path == "/api/cancel":
                return self.api(drive.cancel(iid, season))
            if path == "/api/remove":
                return self.api(drive.remove(CONF["data"], iid, season))
            if path == "/api/keep":  # Keep ready for a show: the next episodes fetched, watched ones cleared later
                return self.api(keep.set_on(CONF["data"], user, iid, bool(body.get("on"))))
            if path == "/api/progress":
                r = state.save_progress(user, iid, float(body.get("position") or 0), body.get("duration"),
                                        str(body.get("device") or ""), body.get("base"))
                books.heard(user, iid, body.get("heard"), body.get("day"))  # (an audiobook: the time listened since the last save)
                if r.get("watched") and not r.get("stale"):
                    keep_round(user, iid)
                return self.api(r)
            if path == "/api/bookmark":
                return self.api(books.set_bookmark(user, iid, body))
            if path == "/api/watched":
                r = state.set_watched(user, iid, bool(body.get("watched")))
                keep_round(user, iid)
                return self.api(r)
            if path == "/api/rating":
                return self.api(state.set_rating(user, iid, body.get("rating") or 0))
        except KeyError:
            return self.api({"error": "not found"}, 404)
        except (TypeError, ValueError) as e:
            return self.api({"error": str(e) or "bad value"}, 400)
        self.api({"error": "not found"}, 404)


def keep_round(user, iid):
    """After a save or a watched tick: Keep ready's round for that show (if it is on there). Never fails the save."""
    try:
        if keep.is_on(iid):
            keep.tick(CONF["data"], user, iid)  # a whole show marked
        else:
            keep.after_watching(CONF["data"], user, iid)
    except Exception as e:
        print("keep ready: %s" % e, file=sys.stderr, flush=True)


_thumbs = threading.BoundedSemaphore(2)  # at most two ffmpeg frame grabs at once


def make_thumb(fid, at):
    """data/thumbs/<file id>-<second>.jpg, 480 px wide; a 3D film shows one eye. None when there is no such frame."""
    out = os.path.join(CONF["data"], "thumbs", "%s-%d.jpg" % (fid, at))
    if os.path.isfile(out):
        return out
    f = db.row("""SELECT f.play_path, f.duration, i.stereo FROM files f JOIN items i ON i.id=f.item_id
                  WHERE f.id=? AND f.role='video' AND f.status IN ('ok','converted')""", (fid,))
    if not f or not shutil.which("ffmpeg"):
        return None
    src = os.path.realpath(os.path.join(CONF["data"], *f["play_path"].split("/")))
    if not os.path.isfile(src):
        return None
    at = min(at, max(0, int((f["duration"] or at + 1) - 2)))
    vf = ["crop=iw/2:ih:0:0", "scale=iw*2:ih"] if f["stereo"] == "sbs-half" else ["crop=iw/2:ih:0:0"] if (f["stereo"] or "").startswith("sbs") else []
    vf.append("scale=480:-2")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".%d.tmp.jpg" % threading.get_ident()
    with _thumbs:
        if os.path.isfile(out):
            return out
        r = subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-v", "error", "-y", "-ss", str(at), "-i", src, "-frames:v", "1",
                            "-vf", ",".join(vf), "-q:v", "5", tmp], capture_output=True, timeout=30)
        if r.returncode != 0 or not os.path.isfile(tmp):
            return None
        os.replace(tmp, out)
    return out


LANGUAGES = ("eng", "dut", "fre", "ger", "ita", "jpn", "kor", "por", "rus", "spa", "tur")  # English, then A to Z
SOUND = LANGUAGES + ("orig",)   # Settings ▸ Sound ('orig': the file's own default)
SUBS = ("off",) + LANGUAGES     # Settings ▸ Subtitles


def prefs():
    """The choices in Settings, shared by every device, and what the app calls the server."""
    ahead, after = keep.settings()
    return {"audio": db.get_meta("pref_audio") or "eng", "subs": db.get_meta("pref_subs") or "off",
            "keep_ahead": ahead, "keep_after": after, "still_watching": state.still_watching(), "server_name": CONF.get("server_name") or "the server"}


def set_prefs(body):
    out = {}
    keep.set_settings(body.get("keep_ahead"), body.get("keep_after"))  # (checked there; None leaves it)
    if body.get("still_watching") is not None:
        state.set_still_watching(body["still_watching"])
    a, s = body.get("audio"), body.get("subs")
    if a is not None:
        if a not in SOUND:
            raise ValueError("unknown sound language")
        if a != prefs()["audio"]:
            db.set_meta("pref_audio", a)
            out["redo"] = convert.repick(a)  # episodes on the server that now keep another soundtrack
    if s is not None:
        if s not in SUBS and not re.fullmatch(r"[a-z]{2,3}", str(s)):  # (the player may choose any language a file has)
            raise ValueError("unknown subtitle language")
        db.set_meta("pref_subs", s)
    return {**prefs(), **out}


def app_version():
    """The Android app waiting in web/app/ (android/release.ps1 puts it there); 0: none."""
    try:
        with open(os.path.join(WEB, "app", "version"), encoding="ascii") as f:
            return int(f.read())
    except (OSError, ValueError):
        return 0


def status():
    counts = {r["kind"]: r["n"] for r in db.rows("SELECT kind, COUNT(*) n FROM items WHERE missing=0 GROUP BY kind")}
    du = shutil.disk_usage(CONF["data"])
    last = db.get_meta("last_scan")
    return {"version": version(), "app": app_version(), "started": STARTED, "shows": counts.get("show", 0), "episodes": counts.get("episode", 0),
            "films": counts.get("film", 0), "books": counts.get("book", 0), "free_bytes": du.free, "total_bytes": du.total, "server_bytes": drive.server_bytes(),
            "last_scan": float(last) if last else None, "convert_queue": convert.queue_length(),
            "converting": db.row("SELECT rel_path, progress FROM files WHERE status='converting' AND role='video' LIMIT 1"),
            "problems": db.rows("SELECT rel_path, status, error FROM files WHERE status IN ('failed','unsupported') LIMIT 20")}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Catfin, a media server for your own series and films")
    ap.add_argument("--config", default="/etc/catfin/config.json")
    ap.add_argument("--dev", action="store_true", help="Windows only: no owner check")
    ap.add_argument("--data")
    ap.add_argument("--port", type=int)
    a = ap.parse_args(argv)
    if os.path.isfile(a.config):
        with open(a.config, encoding="utf-8") as f:
            CONF.update(json.load(f))
    CONF["dev"] = bool(a.dev) and os.name == "nt"  # never on the (Linux) server
    if a.dev and not CONF["dev"]:
        print("--dev is only honoured on Windows; ignoring it", file=sys.stderr)
    if a.data:
        CONF["data"] = a.data
    if a.port:
        CONF["port"] = a.port
    if not CONF["owner_login"] and not CONF["dev"]:
        print("no owner_login in %s: every request will be refused" % a.config, file=sys.stderr)
    db.open_db(os.path.join(CONF["data"], "catfin.db"))
    convert.start(CONF["data"])
    library.scan_in_background(CONF["data"])
    books.scan_in_background(CONF["data"])
    if CONF["owner_login"] or CONF["dev"]:
        keep.start(CONF["data"], "dev" if CONF["dev"] else CONF["owner_login"].lower())
    if CONF["dev"]:  # on the server the cast agent is a service of its own
        import catfin_cast
        cast.LOCAL = catfin_cast.Agent(CONF["data"], "dev").handle
    server = ThreadingHTTPServer(("127.0.0.1", int(CONF["port"])), Handler)
    server.daemon_threads = True
    print("catfin %s listening on 127.0.0.1:%d, data %s%s" % (version(), server.server_address[1], CONF["data"],
                                                             " (dev: no owner check)" if CONF["dev"] else ""), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
