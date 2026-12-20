#!/usr/bin/env python3
"""The cast agent: plays Catfin's videos on a Chromecast on the home network (catfin-cast.service).

  catfin_cast.py --config /etc/catfin/config.json

A Chromecast isn't on Tailscale and can't open Catfin's own address. So the server drives it: the app (on any device,
anywhere on the tailnet) is only the remote control, and may be closed while the TV plays on. This is a process of its
own because it is the one part that talks to the home network; the web service stays on localhost and asks it through a
Unix socket (cast.py).

- Connected, with nothing playing, the TV shows Catfin's own menu (tvmenu.py) and the app is its remote control; what is
  picked, there or in the app, plays, and then the menu comes back.
- It finds the Chromecasts (castv2.py), starts Google's own plain player on the chosen one and gives it an address.
- That address is a small web server (port 8197) that exists only while something is cast, answers only the Chromecast in
  use, and only under a long random path that is new for every video. It serves that one video, its subtitles and poster,
  and under another such path the menu.
- It saves the place every 10 s like the player does, goes on to the next episode at the end, and picks up a new copy of
  the file (another soundtrack) by itself. Lost Wi-Fi: it looks for the running player again for a minute.
"""
import argparse
import contextlib
import json
import os
import secrets
import signal
import socket
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cast  # noqa: E402
import castv2  # noqa: E402
import db  # noqa: E402
import probe  # noqa: E402
import sound  # noqa: E402
import state  # noqa: E402
import stream  # noqa: E402
import tvmenu  # noqa: E402

APP = "CC1AD845"      # Google's Default Media Receiver: a plain video player every Chromecast has
MENU = "84912283"     # DashCast: a public receiver that shows the address it is given (github.com/madmod/dashcast)
NS_MENU = "urn:x-cast:com.madmod.dashcast"
PORT = 8197
DEVICE = "Chromecast"  # how its saves are marked (state.device)
TUNE_FOR = 900       # seconds after which a tuning clip left alone isn't started again
MEASURE = "measure"   # the item that is the clip for measuring a speaker's delay (sound.measuring())
SAVE_EVERY, ASK_EVERY, PING_EVERY = 10, 5, 5
SILENT = 20           # seconds without a word from the device: the connection is dead
LAUNCH_TAKES = 8      # seconds in which an app that was asked for may still appear
START_WITHIN = 45     # seconds for the player to start, or a video to begin
MENU_AGAIN = 6        # seconds before a menu that hasn't asked for its page is sent there once more
MENU_SILENT = 70      # seconds without a word from the menu's page: it is opened anew
MENU_FOR = 45 * 60    # seconds the menu stays on the TV with nobody touching the remote
LOST_FOR = 60         # seconds to keep looking for a device that dropped off
NEWER = ("ultra", "google tv", "android tv", "shield", "streamer")  # models that also play HEVC, VP9 and 10-bit video
TEXT_STYLE = {"backgroundColor": "#00000000", "foregroundColor": "#FFFFFFFF", "edgeType": "OUTLINE", "edgeColor": "#000000FF",
              "fontScale": 1.1, "fontGenericFamily": "SANS_SERIF"}


class Refused(Exception):
    """Something that can't be done, in words for the app."""


# ---------- what to play
def source(data, user, iid, model=""):
    """Everything the Chromecast needs to play an episode or film, from the server's copy."""
    view = state.item_view(user, iid)
    if not view:
        raise Refused("There is no such video.")
    f = view["file"]
    if view["where"] != "server" or not f:
        raise Refused("This isn’t on the server yet. Get it from the drive first.")
    if not f["playable"]:
        raise Refused("This video can’t be played." if f["status"] in ("failed", "unsupported")
                      else "The server is still getting this ready. It takes a minute or two.")
    row = db.row("SELECT play_path, probe_json FROM files WHERE id=?", (f["id"],))
    base = os.path.realpath(data)
    path = os.path.realpath(os.path.join(base, *row["play_path"].split("/")))
    if os.path.commonpath([path, base]) != base or not os.path.isfile(path):
        raise Refused("The file is missing on the server.")
    ten_bit = "10" in (json.loads(row["probe_json"] or "{}").get("pix_fmt") or "")
    if (f["vcodec"] not in ("h264", "vp8") or ten_bit) and not any(w in model.lower() for w in NEWER):
        raise Refused("This Chromecast can’t play %s video%s." % (f["vcodec"], " in 10 bits" if ten_bit else ""))
    show = view.get("show")
    subs = []
    for s in f["subtitles"]:
        n = int(s["url"].rsplit("/", 1)[-1].split(".")[0])
        subs.append({"id": n + 1, "lang": s["lang"], "label": s["label"], "path": os.path.join(base, "converted", "%s.%d.vtt" % (f["id"], n))})
    poster = os.path.join(base, "meta", show["id"] if show else iid, "poster.jpg")
    label = "S%d E%d" % (view["season"], view["episode"]) if show else str(view["year"] or "")
    if show and view["episode_title"]:
        label += " · " + view["episode_title"]
    return {"item": iid, "file": f["id"], "title": show["title"] if show else view["title"], "label": label, "path": path, "mime": f["mime"] or "video/mp4",
            "stamp": stamp(path), "duration": f["duration"] or view["duration"] or 0, "subs": subs, "sub": pick_subs(f, subs),
            "poster": poster if os.path.isfile(poster) else None,
            "art": "/art/%s/poster.jpg" % (show["id"] if show else iid) if os.path.isfile(poster) else None, "next": view["next"],
            "position": view["position"], "watched": view["watched"]}


def stamp(path):
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size


def pick_subs(f, subs):
    """The subtitles to start with, as the player does: the show's own choice where the file has it, else Settings."""
    own = (f["tracks"]["pref"] or {}).get("subs")
    if own == "off":
        return None
    for code in (own, db.get_meta("pref_subs")):
        hit = probe.pick_sub(subs, code)
        if hit:
            return hit["id"]
    return None


def resume_at(v):
    """Where to start: 5 s before the place, under the same rules as the player."""
    p, d = v["position"] or 0, v["duration"]
    return max(0, p - 5) if p > 30 and d and p < state.WATCHED_AT * d and not v["watched"] else 0


# ---------- the address the Chromecast reads from
class Files(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "catfin", ""

    def log_message(self, fmt, *args):
        pass

    def finish(self):
        try:
            super().finish()
        finally:
            db.close()  # (each connection has a thread of its own)

    def menu(self, what, *args):
        """A question from the menu's page; True when it was one."""
        m = self.server.menu
        if not m or not self.path.startswith(m.at + "/") or self.client_address[0] != self.server.shown["host"]:
            return False
        self.connection.settimeout(60)  # (a TV that dropped off in the middle of an answer)
        try:
            what(m)(self, *args)
        except OSError:
            self.close_connection = True  # the TV hung up
        except Exception as e:  # noqa: BLE001
            print("the TV's menu: %r" % e, file=sys.stderr, flush=True)
            self.close_connection = True
        return True

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if 0 < n <= 4096 else None
        except ValueError:
            body = None
        self.close_connection = True
        if not isinstance(body, dict) or not self.menu(lambda m: m.act, body):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def answer(self, head=False):
        if self.menu(lambda m: m.answer, head):
            return
        self.connection.settimeout(None)  # (a paused video takes nothing for as long as the pause lasts)
        shown = self.server.shown
        p, who = self.path.split("?")[0], self.client_address[0]
        hit = (shown["files"].get(p) if who == shown["host"] else None) or self.server.sounds.get(who, {}).get(p)
        if not hit or not os.path.isfile(hit[0]):
            self.close_connection = True
            print("refused: %s asked for …%s" % (self.client_address[0], self.path[-16:]), file=sys.stderr, flush=True)
            self.send_response(404)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        # (the player on the Chromecast is a web page from Google: without this header it may not read subtitles)
        stream.send_file(self, hit[0], hit[1], head, {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})

    def do_GET(self):
        self.answer()

    def do_HEAD(self):
        self.answer(True)

    def do_OPTIONS(self):
        self.send_response(204)
        for k, v in (("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Methods", "GET, HEAD"),
                     ("Access-Control-Allow-Headers", "Range, Content-Type, Accept-Encoding"), ("Content-Length", "0")):
            self.send_header(k, v)
        self.end_headers()


class FileServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, host):
        self.shown, self.menu = {"host": host, "files": {}}, None  # (menu: the session's, tvmenu.py)
        self.owner = None  # the Session it serves
        self.sounds = {}  # the speaker's address: its sound file, when the sound plays on a speaker of its own
        self.connections = set()
        super().__init__(("0.0.0.0", port), Files)

    def process_request(self, request, client_address):
        self.connections.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        self.connections.discard(request)
        super().shutdown_request(request)

    def server_close(self):
        """Hangs up on everyone too: a Chromecast keeps a connection for later, and would ask this server, which is over,
        for the next evening's video."""
        super().server_close()
        self.hang_up()

    def hang_up(self):
        for c in list(self.connections):
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def handle_error(self, request, client_address):
        pass  # the Chromecast hung up: normal

    def show(self, v):
        """Serves this video and nothing else from now on, under a new random path, which it returns."""
        at = "/" + secrets.token_urlsafe(24)
        files = {at + "/video": (v["path"], v["mime"])}
        files.update({"%s/%d.vtt" % (at, s["id"]): (s["path"], "text/vtt; charset=utf-8") for s in v["subs"]})
        if v["poster"]:
            files[at + "/poster.jpg"] = (v["poster"], "image/jpeg")
        self.shown = {"host": self.shown["host"], "files": files}
        return at

    def show_sound(self, host, path):
        """The sound alone, for the speaker at that address and nobody else; under a new random path, which it returns."""
        at = "/" + secrets.token_urlsafe(24)
        self.sounds = {host: {at + "/sound": (path, "audio/mp4")}}
        return at

    def hide(self):
        """The video is over: its address is gone."""
        self.shown = {"host": self.shown["host"], "files": {}}


# ---------- one evening on one Chromecast
class Session(threading.Thread):
    """Its thread owns the connection. The app's commands come in from other threads, under the same lock."""

    def __init__(self, agent, device, iid=None, position=None):
        """With a video it starts that, without one the menu."""
        super().__init__(daemon=True, name="cast")
        self.agent, self.device = agent, device
        self.lock = threading.RLock()
        self.over, self.why = False, None
        self.channel = self.transport = self.app_session = None
        self.want, self.launched = APP if iid else MENU, False  # the app that should be on the TV; has it been asked for
        self.launch_id, self.launched_t = None, 0.0
        self.stale, self.met = set(), False  # apps that were there before that one; has one of ours ever answered
        self.old_sounds = set()  # the same for the speaker
        self.asked = self.unattended = 0
        self.volume, self.muted = None, False
        self.v, self.phase, self.media, self.load_id, self.started = None, "opening", None, None, False  # v None: the menu
        self.since = self.touched = time.monotonic()
        self.page_asked, self.last = 0.0, None  # last: how the last video ended, for the app
        self.menu = tvmenu.Menu(agent.data, agent.user, self.play_here)
        self.files = None
        self.speaker, self.delay, self.hold, self.quiet, self.note, self.kick = None, 0.0, False, False, None, False
        self.measuring, self.back = False, None
        self.tune_only, self.tune_since, self.both_since = False, 0.0, 0
        self.sound_waits = 0  # when the TV was let go while the speaker waits for it to really play  # tune_only: started for tuning alone, so it ends with it
        self.still, self.go_t, self.paused_by_hand = False, 0.0, False  # still: the phone is listening (no corrections)
        self.heard = []  # how far apart the speaker said it was from where it should be, while the phone listened (s)
        self.moved = 0
        self.answers = 0  # how many statuses with a time the TV has sent (the speaker is compared with fresh ones only)
        if iid:
            self.load(iid, position)  # refuses before anything starts
        self.files = agent.take_files(self, device["host"])
        if iid:
            self.at = self.files.show(self.v)

    # --- what is playing
    def load(self, iid, position=None, paused=False):
        self._show(source(self.agent.data, self.agent.user, iid, self.device["model"]), position, paused)

    def _show(self, v, position=None, paused=False):
        with self.lock:
            self.save()
            self.v, self.phase, self.media, self.started, self.last = v, "loading", None, False, None
            self.sound_waits = 0
            self.start_at = resume_at(v) if position is None else max(0.0, float(position))
            self.pos, self.pos_t = self.start_at, time.monotonic()
            self.autoplay, self.load_id, self.since = not paused, None, time.monotonic()
            if self.files:
                self.at = self.files.show(v)
            if self.speaker:
                if Speaker.made(self.agent.data, v):  # the picture waits, paused, until the speaker has the sound at the same second
                    self.hold, self.hold_since, self.autoplay = self.autoplay, time.monotonic(), False
                self.speaker.prepare(v)  # (else the picture starts with the TV's sound, and the speaker takes it over once it can)
            if self.want != APP:  # from the menu
                self._switch(APP)
                self.agent.give_sound(self)
            elif self.transport:
                self._send_load()

    def play_here(self, iid, start):
        """Picked in the menu on the TV itself."""
        with self.lock:
            if self.over:
                raise Refused("The connection has ended.")
            self.unattended = 0
            self.load(iid, 0 if start else None)

    def video_over(self, why=None):
        """Nothing plays any more: the menu comes back (or, where it wouldn't open, the TV's own picture)."""
        with self.lock:
            if self.over or not self.v:
                return
            if self.agent.no_menu:
                return self.end(why)
            self.save()
            self.last = {"item": self.v["item"], "why": why}
            if self.speaker:  # (free for other things meanwhile; the next video takes it again)
                self.old_sounds.add(self.speaker.app_session)
                self.speaker.end()
                self.files.sounds = {}
            self.speaker, self.hold, self.quiet, self.kick, self.note = None, False, False, False, None
            self.measuring, self.back = False, None
            self.v = None
            self.files.hide()
            self.touched = time.monotonic()
            self._open_menu(why)

    def _open_menu(self, notice=None):
        self.phase, self.page_asked = "opening", 0.0
        self.menu.opening(notice)
        self._switch(MENU)

    def _switch(self, app):
        """Another app on the TV, in place of ours that is there now."""
        if self.app_session:
            self.stale.add(self.app_session)
            if app == self.want and self.channel:  # (the same app again: the old one has to go first)
                self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="STOP", sessionId=self.app_session)
        self.want, self.launched, self.since = app, False, time.monotonic()
        self.app_session = self.transport = self.media = self.load_id = None
        if self.channel:
            self._launch()

    def _launch(self):
        self.launched, self.launched_t = True, time.monotonic()
        self.launch_id = self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="LAUNCH", appId=self.want)

    def position(self):
        p = self.pos + (time.monotonic() - self.pos_t if self.phase == "playing" else 0)
        return min(p, self.v["duration"]) if self.v["duration"] else p

    def target(self):
        """Where the speaker's sound should be now: where the picture is, plus how much later the speaker is heard than
        the TV shows a picture (self.delay, measured once for the two)."""
        return self.position() + self.delay

    def save(self):
        """The place, as the player saves it. A busy database only costs this one save."""
        if not self.v or not self.started or self.v["item"] == MEASURE:
            return
        self.saved_t = time.monotonic()
        try:
            state.save_progress(self.agent.user, self.v["item"], self.position(), self.v["duration"], DEVICE)
        except Exception as e:  # noqa: BLE001
            print("saving the place: %s" % e, file=sys.stderr, flush=True)

    def report(self):
        """What the app is told: the video that plays, or the menu, or how it ended."""
        with self.lock:
            out = {"available": True, "session": None, "menu": None}
            if self.over:
                out["ended"] = self.last
            elif self.v:
                out["session"] = self.status()
            else:
                out["menu"] = {"device": {"id": self.device["id"], "name": self.device["name"]}, "state": "open" if self.phase == "menu" else "opening",
                               "volume": self.volume, "muted": self.muted}
                if self.last:
                    out["ended"] = self.last
            return out

    def status(self):
        with self.lock:
            v = self.v
            on = next((s for s in v["subs"] if s["id"] == v["sub"]), None)
            k = self.speaker
            return {"device": {"id": self.device["id"], "name": self.device["name"]}, "item": v["item"], "title": v["title"], "label": v["label"],
                    "state": "loading" if self.hold else self.phase, "position": round(self.position(), 2), "duration": v["duration"], "next": v["next"],
                    "volume": k.volume if k else self.volume, "muted": k.muted if k else self.muted, "art": v["art"], "subs": on["lang"] if on else None,
                    "subs_label": on["label"] if on else None, "note": self.note,
                    "sound": {"id": k.device["id"], "name": k.device["name"], "state": k.phase, "delay": round(self.delay * 1000),
                              "apart": round((k.position() - self.target()) * 1000) if k.ready() and self.phase == "playing" else None,
                              "heard": self.mean_heard(), "steady": k.steady(),
                              "moving": bool(k.nudge_until or k.phase == "buffering")} if k else None}

    # --- talking to it
    def _send(self, dest, ns, **body):
        if not self.channel:
            raise Refused("Not connected to %s at the moment." % self.device["name"])
        self.asked += 1
        self.channel.send(dest, ns, {**body, "requestId": self.asked})
        return self.asked

    def _media(self, kind, **body):
        if not self.transport or self.media is None:
            raise Refused("The video is still starting on %s." % self.device["name"])
        rid = self._send(self.transport, castv2.NS_MEDIA, type=kind, mediaSessionId=self.media, **body)
        if kind in MOVES:
            self.moved = rid  # an answer to a question asked before this is old news
        return rid

    def _url(self, name):
        return "http://%s:%d%s/%s" % (self.channel.local_ip, self.files.server_address[1], self.at, name)

    def _send_load(self):
        v = self.v
        meta = {"metadataType": 0, "title": v["title"], "subtitle": v["label"]}
        if v["poster"]:
            meta["images"] = [{"url": self._url("poster.jpg")}]
        tracks = [{"trackId": s["id"], "type": "TEXT", "subtype": "SUBTITLES", "trackContentId": self._url("%d.vtt" % s["id"]),
                   "trackContentType": "text/vtt", "name": s["label"], "language": s["lang"]} for s in v["subs"]]
        self.since = time.monotonic()
        self.load_id = self._send(self.transport, castv2.NS_MEDIA, type="LOAD", sessionId=self.app_session, autoplay=self.autoplay,
                                  currentTime=self.start_at, activeTrackIds=[v["sub"]] if v["sub"] else [],
                                  media={"contentId": self._url("video"), "contentType": v["mime"], "streamType": "BUFFERED", "duration": v["duration"],
                                         "metadata": meta, "tracks": tracks, "textTrackStyle": TEXT_STYLE})

    # --- the app's buttons
    def play(self):
        self.paused_by_hand = False
        self._media("PLAY")

    def pause(self):
        self.paused_by_hand = True
        self._media("PAUSE")

    def seek(self, to):
        with self.lock:
            to = max(0.0, float(to))
            if self.v["duration"]:
                to = min(to, max(0.0, self.v["duration"] - 1))
            self._media("SEEK", currentTime=to)
            self.pos, self.pos_t = to, time.monotonic()
            self.save()

    def set_volume(self, level=None, muted=None):
        with self.lock:
            if level is not None and self.volume is None:
                raise Refused("The sound of %s can only be changed with its own remote." % self.device["name"])
            if self.speaker:
                return self.speaker.set_volume(level, muted)
            if level is not None and float(level) > 0 and muted is None:
                muted = False  # (louder or softer also means: let me hear it; sent even when it looks unmuted, as a late
                #                status can still say "not mute" about a moment before the mute)
            if level is not None:
                self.volume = max(0.0, min(1.0, float(level)))
                self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="SET_VOLUME", volume={"level": self.volume})
            if muted is not None:
                self.muted = bool(muted)
                self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="SET_VOLUME", volume={"muted": self.muted})

    def set_subs(self, lang):
        with self.lock:
            hit = probe.pick_sub(self.v["subs"], lang)
            self.v["sub"] = hit["id"] if hit else None
            if self.media is not None:  # (still starting: the video is loaded with them, or they come right after)
                self._media("EDIT_TRACKS_INFO", activeTrackIds=[hit["id"]] if hit else [], textTrackStyle=TEXT_STYLE)

    # --- the sound on a speaker
    def set_sound(self, device, delay=0.0):
        """The sound from now on on this speaker (a device seen before), or back on the TV with None."""
        with self.lock:
            if self.speaker and (not device or device["id"] != self.speaker.device["id"]):
                self._sound_back()
            if not device or self.speaker:
                return
            if device["id"] == self.device["id"]:
                raise Refused("That is the TV itself.")
            self.delay, self.note = float(delay), None
            self.speaker = Speaker(self, device)
            self.speaker.start()
            if self.load_id is None and self.autoplay and Speaker.made(self.agent.data, self.v):  # not sent yet: both start together
                self.hold, self.hold_since, self.autoplay = True, time.monotonic(), False
            self.speaker.prepare(self.v)  # (else the picture plays on with its own sound until the speaker joins in)

    def tuning(self):
        return bool(self.v) and self.v["item"] == MEASURE and self.v["file"] == sound.TUNE

    def together_again(self):
        """Both stop and start again from where the picture is, together (as a video starts): the only way to place the
        speaker exactly, as a jump lands only about where it should."""
        with self.lock:
            self._show(self.v, self.position())

    def set_delay(self, seconds):
        """A new delay moves the speaker's sound by exactly the difference, by a short change of its speed (no jump: a
        jump is silent for a moment and lands only about where it should), so each tap of the tuning is heard as it is."""
        with self.lock:
            new = max(-2.0, min(2.0, float(seconds)))
            by, self.delay = new - self.delay, new
            k = self.speaker
            if k and self.tuning() and self.phase in ("playing", "loading"):
                self.together_again()  # (the tap is heard exactly as it is)
            elif k and k.ready() and self.phase == "playing" and k.phase == "playing":
                k.shift(by, time.monotonic())

    def _sound_back(self, why=None):
        k, self.speaker, self.hold = self.speaker, None, False
        if k:
            self.old_sounds.add(k.app_session)
            k.end()
            self.files.sounds = {}
        self.note = why
        self._quieten(False)

    def measure(self, how="clicks"):
        """Plays the measuring clip: the TV clicks low on every whole second, the speaker high on every half second, both
        heard at once; the phone works out how far apart they are (cast.js) and sends the delay."""
        tune = how == "tune"
        if not self.speaker and not (tune and self.v is None and self.agent.sound_for(self.device["id"]).get("id")):  # (from the menu the
            raise Refused("Choose the speaker first.")                                                           #  speaker comes with the clip)  # (by eye and ear: hits on the TV, their sound on the speaker alone)
        video, _ = sound.tuning(self.agent.data) if tune else sound.measuring(self.agent.data)
        with self.lock:
            if self.v and self.v["item"] != MEASURE:
                self.back = (self.v["item"], self.position())
            self.measuring = not tune
            if tune and not (self.v and self.v["item"] == MEASURE):
                self.tune_since = time.monotonic()
            self._show({"item": MEASURE, "file": sound.TUNE if tune else "measure4", "title": "Tuning the sound" if tune else "Measuring the sound",
                        "label": "Each hit with its sound" if tune else "Clicks from the TV and the speaker",
                        "path": video, "mime": "video/mp4", "stamp": stamp(video), "duration": sound.TUNE_CLIP if tune else sound.CLIP, "subs": [], "sub": None,
                        "poster": None, "art": None, "next": None, "position": 0, "watched": False}, 0)
            if not tune:
                self._quieten(False)

    def measured(self):
        """Back to what played before the measuring, where it was."""
        with self.lock:
            self.measuring, self.still, back, self.back = False, False, self.back, None
            if back:
                self.load(back[0], back[1])
            elif self.tune_only:
                self.end()
            elif self.v and self.v["item"] == MEASURE:
                self.video_over()

    def listen(self, on, d=None):
        """The phone listens now (on) or is done: meanwhile the speaker is left as it is, as a correction would be heard,
        and how far apart the two say they are is noted (self.heard): the phone's answer is on top of that."""
        with self.lock:
            k = self.speaker
            if on and k and k.nudge_until:  # (at its own speed while it is heard)
                k.nudge_until = 0
                k.set_rate(1.0)
            if on:
                self.heard = []
            self.still = bool(on) and self.measuring
            if not on and self.heard:
                print("while the phone listened the two said they were %d ms apart (%d looks, %d to %d ms); the phone heard the speaker %s ms later" %
                      (self.mean_heard(), len(self.heard), min(self.heard) * 1000, max(self.heard) * 1000,
                       "?" if not isinstance(d, (int, float)) else "%d" % d), flush=True)

    def mean_heard(self):
        return round(sum(self.heard) / len(self.heard) * 1000) if self.heard else None

    def _quieten(self, on):
        """The TV's own sound off while the speaker has it (the video's volume, not the TV's: that stays as it was)."""
        on = on and not self.measuring  # (both are heard while the delay is measured)
        if on == self.quiet:
            return
        self.quiet = on
        if self.media is not None and self.transport:
            self._media("SET_VOLUME", volume={"muted": on})

    def _sync(self, now):
        k = self.speaker
        if k and k.over:  # the speaker is gone: the picture goes on with its own sound
            self.kick, self.autoplay = self.hold or self.kick, self.autoplay or self.hold
            self._sound_back(k.why)
            k = None
        if self.kick and self.media is not None and self.phase == "paused":
            self.kick = False
            self._media("PLAY")
        if not k:
            return
        if self.hold:
            both = self.phase == "paused" and k.ready() and k.phase == "paused"
            self.both_since = (self.both_since or now) if both else 0
            if both and now - self.both_since >= READY_FOR:  # (a moment more for the TV to fill its buffer: it stalled right after the start)
                self.hold = False  # both are at the same second, waiting: off together
                self._quieten(True)
                if abs(k.position() - self.target()) > CLOSE_ENOUGH:
                    k.seek(self.target())
                # The TV first: it buffers for another half second or so after PLAY (seen every time on a real one), so the
                # speaker is let go only once the TV says it plays (_hear_media), or both would start that much apart.
                self._media("PLAY")
                self.phase, self.pos_t = "buffering", now
                self.go_t, self.paused_by_hand, self.sound_waits = now, False, now
                print("picture off at %.1f s; the sound follows once it plays (delay %d ms)" % (self.pos, self.delay * 1000), flush=True)
            elif now - self.hold_since > SOUND_WITHIN:
                k.end("%s took too long, so the sound stays on the TV." % k.device["name"])
            return
        if self.go_t and now - self.go_t < GO_WITHIN and self.phase == "paused" and not self.paused_by_hand and now - self.go_t > 2:
            self.go_t = now - 0.5 if now - self.go_t < GO_WITHIN - 2 else 0  # the PLAY was lost: once more, every 2 s for a while
            print("the TV stayed paused after the start: play again", flush=True)
            self._media("PLAY")
        self._quieten(k.ready())  # (a new video starts with the TV's sound until the speaker has it too)
        k.follow(now)

    def next(self):
        if not self.v["next"]:
            raise Refused("There is no next episode.")
        self.load(self.v["next"])

    def end(self, why=None):
        """Stops, and tells the app why when it wasn't asked for."""
        with self.lock:
            if self.over:
                return
            self.save()
            self.over, self.why = True, why
            if self.speaker:
                self.speaker.end()
            self.last = {"item": self.v["item"] if self.v else None, "why": why}
            if self.channel and self.app_session:
                try:
                    self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="STOP", sessionId=self.app_session)
                except Refused:
                    pass

    # --- the thread
    def run(self):
        name, lost = self.device["name"], None
        try:
            while not self.over:
                try:
                    channel = castv2.Channel(self.device["host"], self.device["port"])
                except OSError:
                    if not self.met:
                        self.end("%s doesn’t answer. Is it plugged in and on the home Wi-Fi?" % name)
                    elif time.monotonic() - lost > LOST_FOR:
                        self.end("Lost the connection to %s." % name)
                    else:
                        time.sleep(2)
                    continue
                try:
                    self._talk(channel)
                except OSError:
                    if not self.met:
                        self.end("%s dropped the connection." % name)
                    lost = time.monotonic()
                finally:
                    with self.lock:
                        self.channel = self.transport = None
                    channel.close()
        except Exception as e:  # noqa: BLE001 - whatever it is, the app must not go on showing a TV that plays
            print("cast: %r" % e, file=sys.stderr, flush=True)
            self.end("Casting stopped: %s" % e)
        finally:
            self.menu.close()
            self._see_off()
            self.agent.give_back_files(self)
            db.close()

    def _see_off(self):
        def replaced():  # a new start on this same TV: what runs there is that one's, and pushed ours out
            now = self.agent.session
            return now is not self and now.device["id"] == self.device["id"]
        see_off(self.device, self.launched, self.app_session, self.want, self.launched_t + LAUNCH_TAKES, replaced)

    def _talk(self, channel):
        with self.lock:
            self.channel = channel
            if not self.app_session:
                self.launched = False  # (asked for over the connection that broke: perhaps never heard)
            channel.send(castv2.PLATFORM, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
            self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="GET_STATUS")
        heard = pinged = looked = time.monotonic()
        while True:
            for src, _dest, ns, m in channel.poll(0 if self.over else (0.25 if self.speaker else 0.5)):
                heard = time.monotonic()
                if ns == castv2.NS_HEARTBEAT and m.get("type") == "PING":
                    channel.send(src, ns, {"type": "PONG"})
                elif not self.over:
                    with self.lock:
                        self._hear(src, ns, m)
            if self.over:
                channel.poll(0.3)  # the last messages go out
                return
            now = time.monotonic()
            if now - heard > SILENT:
                raise ConnectionResetError("silent")
            if now - pinged > PING_EVERY:
                pinged = now
                channel.send(castv2.PLATFORM, castv2.NS_HEARTBEAT, {"type": "PING"})
            with self.lock:
                if self.phase == "loading" and now - self.since > START_WITHIN:
                    self.video_over("The video didn’t start on %s." % self.device["name"])
                elif not self.v:
                    self._look_after_menu(now)
                elif self.phase == "playing" and now - self.saved_t > SAVE_EVERY:
                    self.save()
                if now - looked > (SYNC_EVERY if self.speaker else ASK_EVERY) and self.transport and self.media is not None:
                    looked = now
                    self._media("GET_STATUS")
                    k = self.speaker
                    if k:
                        k._media("GET_STATUS")
                    self._new_copy()
                self._sync(now)

    def _look_after_menu(self, now):
        if self.phase == "opening":
            if self.menu.seen:
                self.phase, self.agent.no_menu = "menu", False
            elif now - self.since > START_WITHIN:
                self._no_menu("Catfin’s menu didn’t open on %s. What you pick here still plays there." % self.device["name"])
            elif self.transport and now - self.page_asked > MENU_AGAIN:
                self.page_asked = now
                self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="GET_STATUS")  # (its answer leads to _show_page)
        elif now - self.touched > MENU_FOR:
            self.end()
        elif now - self.menu.seen > MENU_SILENT:
            self._open_menu()

    def _no_menu(self, why):
        self.agent.no_menu = True  # (videos then end on the TV's own picture, until the menu is asked for again)
        self.end(why)

    def _show_page(self, app):
        """Sends DashCast to our page, once it listens. `force`: the page itself, not in a frame (which couldn't show a
        plain http address)."""
        if any(n.get("name") == NS_MENU for n in app.get("namespaces") or []):
            self.page_asked = time.monotonic()
            self._send(self.transport, NS_MENU, url="http://%s:%d%s/" % (self.channel.local_ip, self.files.server_address[1], self.menu.at),
                       force=True, reload=False, reload_time=0)

    def _new_copy(self):
        """The server made this file again (another soundtrack): carry on with the new copy, at the same second."""
        try:
            changed = stamp(self.v["path"]) != self.v["stamp"]
        except OSError:
            return  # taken off the server: what the Chromecast has buffered plays out
        if changed:
            try:
                self.load(self.v["item"], self.position(), paused=self.phase == "paused")
            except Refused:
                pass  # not ready yet: looked at again in a few seconds

    def _hear(self, src, ns, m):
        kind = m.get("type")
        if ns == castv2.NS_RECEIVER and kind == "RECEIVER_STATUS":
            self._hear_device(m.get("status") or {})
        elif ns == castv2.NS_RECEIVER and kind == "LAUNCH_ERROR" and m.get("requestId") in (None, 0, self.launch_id):
            (self.end if self.v else self._no_menu)("%s couldn’t start its player (%s)." % (self.device["name"], m.get("reason") or "no reason given"))
        elif ns == castv2.NS_CONNECTION and kind == "CLOSE":
            if src == self.transport:  # its player is gone: ask the device what is running now
                self.transport = None
                if self.v or not self.menu.seen:  # (DashCast says goodbye when it leaves for our page: that's all right)
                    self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="GET_STATUS")
        elif ns == castv2.NS_MEDIA and src == self.transport and self.v:
            if kind == "MEDIA_STATUS":
                if not m.get("status") and self.media is not None:
                    return self.video_over()  # nothing loaded any more
                if 0 < (m.get("requestId") or 0) < self.moved:
                    return  # (said before it heard the last play, pause or jump)
                for st in m.get("status") or []:
                    if self.v:
                        self._hear_media(st)
            elif kind == "LOAD_FAILED" and m.get("requestId") == self.load_id:
                print("the Chromecast refused: %s" % json.dumps(m)[:500], file=sys.stderr, flush=True)
                self.video_over("%s can’t play this video." % self.device["name"])

    def _hear_device(self, status):
        vol = status.get("volume") or {}
        if vol.get("controlType") == "fixed":  # its sound goes out at full strength: only the TV or the amplifier changes it
            self.volume = None
        elif vol.get("level") is not None:
            self.volume = float(vol["level"])
        self.muted = bool(vol.get("muted", self.muted))
        apps = status.get("applications") or []
        app = next((a for a in apps if a.get("appId") == self.want and self.app_session in (None, a.get("sessionId")) and a.get("sessionId") not in self.stale), None)
        if not self.launched and self.want == MENU and app:  # an older one, which has long left for some page and can't be told anything
            self.stale.add(app["sessionId"])
            app = None
        if app and app.get("transportId"):
            self.met = self.launched = True
            if self.transport != app["transportId"]:
                self.app_session, self.transport = app["sessionId"], app["transportId"]
                self.channel.send(self.transport, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
                if not self.v:
                    pass
                elif self.load_id is None:
                    self._send_load()
                else:  # back after a dropped connection: the video kept playing
                    self._send(self.transport, castv2.NS_MEDIA, type="GET_STATUS")
            if not self.v and not self.menu.seen:
                self._show_page(app)
        elif self.app_session:
            self.app_session, self.launched = None, False  # (not ours to stop any more)
            other = any(not a.get("isIdleScreen") for a in apps)
            self.end("Something else was started on %s." % self.device["name"] if other and self.v else None)
        elif not self.launched:
            for a in apps:
                if a.get("appId") == self.want and a.get("sessionId") in self.stale:  # (its STOP was lost)
                    self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="STOP", sessionId=a["sessionId"])
            self._launch()

    def _hear_media(self, st):
        url = (st.get("media") or {}).get("contentId")
        if url and self.at in url:
            first = self.media is None
            self.media = st.get("mediaSessionId")
        elif url or self.media is None or st.get("mediaSessionId") != self.media:
            return  # the video before this one
        else:
            first = False
        now, player, before = time.monotonic(), st.get("playerState"), self.phase
        length = (st.get("media") or {}).get("duration")
        if length and not self.v["duration"]:
            self.v["duration"] = float(length)
        if player == "IDLE":
            why = st.get("idleReason")
            if why == "FINISHED":
                return self._finished()
            if why == "ERROR":
                return self.video_over("%s stopped: it couldn’t go on with this video." % self.device["name"])
            if why:
                return self.video_over()  # stopped from somewhere else (the Google Home app, a remote)
            return
        if st.get("currentTime") is not None:
            self.pos, self.pos_t = float(st["currentTime"]), now
            self.answers += 1
        self.phase = {"PLAYING": "playing", "PAUSED": "paused"}.get(player, "buffering")
        k = self.speaker
        if self.sound_waits and k and self.phase == "playing":  # the picture really moves now: the sound goes with it
            self.sound_waits = 0
            k.play()
            k.settle_until, k.base, k.samples = now + SETTLE, None, []
            print("picture and sound off together at %.1f s, the TV %d ms after its PLAY (delay %d ms)" % (self.pos, (now - self.go_t) * 1000, self.delay * 1000), flush=True)
        if self.speaker and before == "playing" and self.phase == "buffering":
            print("the TV stalled at %.1f s" % self.pos, flush=True)
        if self.phase in ("playing", "paused") and not self.started:
            self.started, self.saved_t = True, now
        if self.phase == "paused" and before != "paused":
            self.unattended = 0
            self.save()
        if first and (self.quiet or self.measuring or self.speaker):  # (a new video may keep the last one's mute: said every time)
            self._media("SET_VOLUME", volume={"muted": self.quiet, "level": 1.0})
        want = [self.v["sub"]] if self.v["sub"] else []
        if first and st.get("activeTrackIds") is not None and list(st["activeTrackIds"]) != want:
            self._media("EDIT_TRACKS_INFO", activeTrackIds=want, textTrackStyle=TEXT_STYLE)  # chosen while it was starting

    def _finished(self):
        if self.v["item"] == MEASURE and self.v["file"] == sound.TUNE and time.monotonic() - self.tune_since < TUNE_FOR:
            return self.measure("tune")  # (still tuning: from the start again)
        if self.v["item"] == MEASURE:  # (the clip ran out before the phone was done: back to the episode all the same)
            print("the measuring clip ran out", flush=True)
            return self.measured()
        self.pos, self.pos_t, self.phase = self.v["duration"] or self.pos, time.monotonic(), "ended"
        self.started = True
        nxt = self.v["next"]
        if not nxt:
            return self.video_over()
        # nobody has touched it for some episodes: the next one waits for a press on play, as the player asks
        most = state.still_watching()
        wait = 0 < most <= self.unattended
        self.unattended = 0 if wait else self.unattended + 1
        try:
            self.load(nxt, paused=wait)
        except Refused as e:
            self.video_over("The next episode can’t follow: %s" % e)


# ---------- the sound on a speaker (a Nest): the TV shows the picture without sound, the speaker plays the sound alone
SOUND_WITHIN = 150   # seconds for the sound file to be made and to load on the speaker before the picture goes on without it
SYNC_EVERY = 2       # seconds between two looks at where both are
CLOSE_ENOUGH = 0.04  # seconds apart that are left alone
SAMPLES = 3          # looks in a row that must agree before anything is corrected (one look can be off by a slow answer)
NUDGE = 0.05         # the speaker plays 5 % faster or slower to catch up; its player keeps the pitch
NUDGE_UP_TO = 1.0    # seconds apart that are caught up that way; more is a jump
USE_SPEED = False    # a Nest Mini moved further off with every change of speed (20 Dec): speakers are only ever jumped
CORRECT = False      # a Nest Mini didn't follow jumps under a second (20 Dec): the two are never corrected by what they
                     # report, only started again together after a pause, a jump or a stall (as at the start, and as tuned)
JUMP_OVER = 0.15     # without speed changes: seconds apart before a jump is worth its moment of silence
JUMP_NOW = 2.0       # seconds apart that are jumped at once (a seek, a stall)
SETTLE = 2.5         # seconds after a correction before the next look counts
READY_FOR = 1.5      # seconds both must have waited, paused, before they start together
GO_WITHIN = 10       # seconds after a start together in which a TV that stays paused is told to play again
MOVES = ("PLAY", "PAUSE", "SEEK", "SET_PLAYBACK_RATE", "LOAD")


def sound_of(data, v, gentle=False):
    """The video's sound alone, as a file the speaker plays (sound.py); made now if "Get ready" hasn't made it yet."""
    try:
        return sound.make(data, v["file"], v["path"], gentle)
    except OSError as e:
        print("making the sound: %s" % e, file=sys.stderr, flush=True)
        raise Refused("The sound couldn’t be taken out of this video.") from e


class Speaker(threading.Thread):
    """Plays the sound of what its Session shows, on a second cast device. The Session decides what and where (sync());
    this thread owns the connection to the speaker. Both work under the Session's lock."""

    make = staticmethod(sound_of)  # (the tests have no ffmpeg)
    made = staticmethod(lambda data, v: sound.fresh(data, v["file"], v["path"]))

    def __init__(self, session, device):
        super().__init__(daemon=True, name="cast-sound")
        self.s, self.device, self.lock = session, device, session.lock
        self.over, self.why = False, None
        self.channel = self.transport = self.app_session = None
        self.launched = False
        self.asked = 0
        self.volume, self.muted = None, False
        self.item = self.path = self.at = None  # the sound wanted, the file once made, its address
        self.media = self.load_id = self.rate_id = None
        self.phase, self.pos, self.pos_t, self.rate = "making", 0.0, time.monotonic(), 1.0
        self.can_nudge, self.nudge_until, self.lag, self.jumped = USE_SPEED, 0, 0.3, False
        self.base = 0.0  # how far apart the two settled after their start together (s; None: not looked yet): kept, as tuned with it
        self.rejoined = []  # when the tuning clip was started again on both to bring them together (not too often)
        self.samples, self.settle_until, self.moved, self.noted = [], 0, 0, 0.0
        self.answers, self.compared = 0, None  # statuses with a time from the speaker; the pair of answers compared last
        self.steady_since = None  # since when the two have stayed in step without a correction (for measuring)

    # --- what it plays
    def prepare(self, v):
        """Makes this video's sound (in a thread of its own: it takes a few seconds), then loads it paused where the picture is."""
        with self.lock:
            if self.phase == "playing":
                self._media("PAUSE")  # (another video comes: the old sound stops meanwhile)
            self.item, self.path, self.at, self.media, self.load_id, self.phase = v["item"], None, None, None, None, "making"
            self.rate, self.nudge_until, self.samples = 1.0, 0, []
        threading.Thread(target=self._make, args=(dict(v),), daemon=True, name="cast-sound-file").start()

    def _make(self, v):
        try:
            path = self.make(self.s.agent.data, v)
        except Refused as e:
            return self.end(str(e))
        except Exception as e:  # noqa: BLE001
            return self.end("The sound couldn’t be made: %s" % e)
        with self.lock:
            if self.over or self.item != v["item"]:
                return
            self.path = path
            self.at = self.s.files.show_sound(self.device["host"], path)
            self.phase = "loading"
            if self.transport:
                self._send_load()
        nxt = v.get("next")
        if nxt:  # the next episode's sound, ready before it is needed
            try:
                self.make(self.s.agent.data, source(self.s.agent.data, self.s.agent.user, nxt, self.s.device["model"]), True)
            except Exception:  # noqa: BLE001 - made when it comes, then
                pass
            finally:
                db.close()

    def ready(self):
        return self.media is not None and self.phase in ("paused", "playing", "buffering")

    def position(self, now=None):
        now = now or time.monotonic()
        return self.pos + ((now - self.pos_t) * self.rate if self.phase == "playing" else 0)

    # --- orders from the Session
    def _send(self, dest, ns, **body):
        if not self.channel:
            return None
        self.asked += 1
        self.channel.send(dest, ns, {**body, "requestId": self.asked})
        return self.asked

    def _media(self, kind, **body):
        if self.transport and self.media is not None:
            rid = self._send(self.transport, castv2.NS_MEDIA, type=kind, mediaSessionId=self.media, **body)
            if kind in MOVES:
                self.moved = rid
            return rid
        return None

    def _send_load(self):
        url = "http://%s:%d%s/sound" % (self.channel.local_ip, self.s.files.server_address[1], self.at)
        self.load_id = self._send(self.transport, castv2.NS_MEDIA, type="LOAD", sessionId=self.app_session, autoplay=False,
                                  currentTime=max(0.0, self.s.target()),
                                  media={"contentId": url, "contentType": "audio/mp4", "streamType": "BUFFERED", "duration": self.s.v["duration"],
                                         "metadata": {"metadataType": 0, "title": self.s.v["title"], "subtitle": self.s.v["label"]}})

    def play(self):
        self._media("PLAY")
        self.phase = "playing"
        self.pos_t = time.monotonic()

    def pause(self):
        self._media("PAUSE")
        self.pos, self.pos_t, self.phase = self.position(), time.monotonic(), "paused"

    def seek(self, to, then_play=False, why=""):
        """A jump: the speaker is silent while it finds the place, so it goes `lag` further, learned from the jumps before."""
        to = max(0.0, to + (self.lag if then_play else 0))
        print("sound: jump from %.2f to %.2f s%s" % (self.position(), to, why and " (%s)" % why), flush=True)
        if self.base is None:  # (moved before it was looked at: no starting point to keep)
            self.base = 0.0
        self._media("SEEK", currentTime=to, **({"resumeState": "PLAYBACK_START"} if then_play else {}))
        self.pos, self.pos_t = to, time.monotonic()
        self.jumped, self.samples, self.settle_until = then_play, [], time.monotonic() + SETTLE
        self.steady_since = None

    def set_rate(self, rate):
        now = time.monotonic()
        self.pos, self.pos_t, self.rate = self.position(now), now, rate
        self.steady_since = None
        self.rate_id = self._media("SET_PLAYBACK_RATE", playbackRate=rate)

    def set_volume(self, level=None, muted=None):
        if level is not None:
            self.volume = max(0.0, min(1.0, float(level)))
            if self.volume > 0 and muted is None:
                muted = False
            self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="SET_VOLUME", volume={"level": self.volume})
        if muted is not None:
            self.muted = bool(muted)
            self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="SET_VOLUME", volume={"muted": self.muted})

    def shift(self, by, now):
        """The sound `by` seconds further on than it is now (the delay changed by that): by speed where it can, else a jump.
        A speed change already under way is taken into account, so taps in a row add up exactly."""
        left = (self.nudge_until - now) * (self.rate - 1.0) if self.nudge_until and now < self.nudge_until else 0.0
        total = left + by  # (seconds the sound still has to gain; below 0: to lose)
        self.samples, self.steady_since = [], None
        if abs(total) < 0.002:
            if self.nudge_until:
                self.nudge_until, self.settle_until = 0, now + SETTLE
                self.set_rate(1.0)
            return
        if self.can_nudge and abs(total) <= NUDGE_UP_TO:
            self.set_rate(1 + NUDGE if total > 0 else 1 - NUDGE)
            until = self.nudge_until = now + abs(total) / NUDGE
            timer = threading.Timer(abs(total) / NUDGE, self._back_to_speed, (until,))  # (on time: the loop looks only 4 times a second)
            timer.daemon = True
            timer.start()
            print("sound: moved %+d ms by speed (%.1f s)" % (total * 1000, abs(total) / NUDGE), flush=True)
        else:
            self.nudge_until = 0
            self.seek(self.s.target() + (self.base or 0), then_play=True, why="the delay changed by %+d ms" % (by * 1000))

    def _back_to_speed(self, until):
        with self.lock:
            if self.nudge_until == until and not self.over:
                self.nudge_until, self.settle_until = 0, time.monotonic() + SETTLE
                self.set_rate(1.0)

    def steady(self):
        """For how many seconds the two have stayed in step by themselves (0: not now)."""
        return round(time.monotonic() - self.steady_since, 1) if self.steady_since and self.phase == "playing" else 0

    def end(self, why=None):
        with self.lock:
            if self.over:
                return
            self.over, self.why = True, why
            if self.channel and self.app_session:
                self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="STOP", sessionId=self.app_session)

    # --- keeping in step (called by the Session's thread, under the lock)
    def follow(self, now):
        """The picture leads: the speaker plays, pauses and jumps after it, and is caught up when it drifts."""
        s = self.s
        if not self.ready():
            return
        if self.nudge_until and now >= self.nudge_until:
            self.nudge_until, self.settle_until = 0, now + SETTLE
            self.set_rate(1.0)
        if s.phase != "playing":
            self.steady_since = None
            if self.phase == "playing":
                self.pause()
            return
        if self.phase == "buffering" and now < self.settle_until + 8 or self.phase != "playing" and now < self.settle_until:
            return  # (on its way)
        if s.tuning() or not CORRECT:  # nothing is moved underneath; if one stalled, both start again together, as at first
            if self.phase != "playing" and now >= self.settle_until + 3:
                self.rejoined = [t for t in self.rejoined if now - t < 60] + [now]
                if len(self.rejoined) <= 3:
                    print("sound: both again together from %.1f s (the sound wasn't playing)" % s.position(), flush=True)
                    s.together_again()
                    return
            else:
                return
            # (it keeps stalling: the sound joins the picture the ordinary way rather than stay silent)
        if self.phase != "playing":  # the picture goes on (after a pause, a jump, a stall): the sound joins it where it is now
            self.seek(s.target() + (self.base or 0), then_play=True, why="joining the picture; the speaker was %s" % self.phase)
            self.phase = "buffering"
            return
        if s.still:  # the phone is listening to the measuring clicks: only noted
            if not s.heard or now - self.noted >= 0.5:
                self.noted = now
                s.heard.append(self.position(now) - s.target())
            return
        if now < self.settle_until or self.nudge_until:
            return
        # Only a fresh answer from each counts: between answers both positions are only worked out, and one answer that
        # came late (or a picture that hung for a moment) must not be enough to jump the sound back.
        pair = (s.answers, self.answers)
        if self.compared is not None and (pair[0] == self.compared[0] or pair[1] == self.compared[1]):
            return
        self.compared = pair
        apart = self.position(now) - s.target() - (self.base or 0)  # more than 0: the sound is ahead (of where it started)
        if self.jumped:  # how far that jump fell short: the next one goes that much further (not from a wild answer)
            if abs(apart) < NUDGE_UP_TO:
                self.lag = max(0.0, min(1.5, self.lag - apart))
            self.jumped = False
        self.samples = (self.samples + [apart])[-SAMPLES:]
        if len(self.samples) >= 2 and all(abs(a) > JUMP_NOW for a in self.samples[-2:]):  # far off, twice: at once
            return self.seek(s.target() + (self.base or 0), then_play=True, why="%d and %d ms apart" % (self.samples[-2] * 1000, apart * 1000))
        if len(self.samples) < SAMPLES:
            return
        off = sorted(self.samples)[SAMPLES // 2]
        if self.base is None:  # just started together: how they stand now is how they were tuned (the TV says PLAYING
            self.base = off if abs(off) < NUDGE_UP_TO else 0.0  # only once it is ~0.4 s in): kept, only changes from it are corrected
            self.samples = []
            print("sound: started %d ms from the picture's place; kept as the starting point" % (self.base * 1000), flush=True)
            return
        if abs(off) <= (CLOSE_ENOUGH if self.can_nudge else JUMP_OVER):
            self.steady_since = self.steady_since or now
            return
        self.steady_since = None
        looks = ", ".join("%d" % (a * 1000) for a in self.samples)
        if self.can_nudge and abs(off) <= NUDGE_UP_TO:
            self.samples = []
            self.set_rate(1 - NUDGE if off > 0 else 1 + NUDGE)
            self.nudge_until = now + abs(off) / NUDGE
            print("sound: %s for %.1f s (%s ms apart)" % ("slower" if off > 0 else "faster", abs(off) / NUDGE, looks), flush=True)
        else:
            self.seek(s.target() + (self.base or 0), then_play=True, why="%s ms apart" % looks)

    # --- the thread
    def run(self):
        name, lost = self.device["name"], None
        try:
            while not self.over:
                try:
                    channel = castv2.Channel(self.device["host"], self.device["port"])
                except OSError:
                    if not self.app_session:
                        self.end("%s doesn’t answer, so the sound stays on the TV." % name)
                    elif time.monotonic() - lost > LOST_FOR:
                        self.end("Lost %s, so the sound is back on the TV." % name)
                    else:
                        time.sleep(2)
                    continue
                try:
                    self._talk(channel)
                except OSError:
                    if not self.app_session:
                        self.end("%s dropped the connection, so the sound stays on the TV." % name)
                    lost = time.monotonic()
                finally:
                    with self.lock:
                        self.channel = self.transport = None
                    channel.close()
        except Exception as e:  # noqa: BLE001
            print("cast sound: %r" % e, file=sys.stderr, flush=True)
            self.end("The sound stopped on %s: %s" % (name, e))
        finally:
            see_off(self.device, self.launched, self.app_session)

    def _talk(self, channel):
        with self.lock:
            self.channel = channel
            channel.send(castv2.PLATFORM, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
            self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="GET_STATUS")
        heard = pinged = time.monotonic()
        while True:
            for src, _dest, ns, m in channel.poll(0 if self.over else 0.25):
                heard = time.monotonic()
                if ns == castv2.NS_HEARTBEAT and m.get("type") == "PING":
                    channel.send(src, ns, {"type": "PONG"})
                elif not self.over:
                    with self.lock:
                        self._hear(src, ns, m)
            if self.over:
                channel.poll(0.3)
                return
            now = time.monotonic()
            if now - heard > SILENT:
                raise ConnectionResetError("silent")
            if now - pinged > PING_EVERY:
                pinged = now
                channel.send(castv2.PLATFORM, castv2.NS_HEARTBEAT, {"type": "PING"})

    def _hear(self, src, ns, m):
        kind = m.get("type")
        if ns == castv2.NS_RECEIVER and kind == "RECEIVER_STATUS":
            st = m.get("status") or {}
            vol = st.get("volume") or {}
            if vol.get("level") is not None:
                self.volume = float(vol["level"])
            self.muted = bool(vol.get("muted", self.muted))
            app = next((a for a in st.get("applications") or [] if a.get("appId") == APP and self.app_session in (None, a.get("sessionId"))
                        and a.get("sessionId") not in self.s.old_sounds), None)
            if app and app.get("transportId"):
                if self.transport != app["transportId"]:
                    self.app_session, self.transport = app["sessionId"], app["transportId"]
                    self.channel.send(self.transport, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
                    if self.at and self.load_id is None:
                        self._send_load()
                    else:
                        self._send(self.transport, castv2.NS_MEDIA, type="GET_STATUS")
            elif self.app_session:
                self.app_session, self.launched = None, False
                self.end("%s was given something else to play, so the sound is back on the TV." % self.device["name"])
            elif not self.launched:
                self.launched = True
                self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="LAUNCH", appId=APP)
        elif ns == castv2.NS_RECEIVER and kind == "LAUNCH_ERROR":
            self.end("%s couldn’t start its player, so the sound stays on the TV." % self.device["name"])
        elif ns == castv2.NS_CONNECTION and kind == "CLOSE" and src == self.transport:
            self.transport = None
            self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="GET_STATUS")
        elif ns == castv2.NS_MEDIA and src == self.transport:
            rid = m.get("requestId")
            if kind in ("INVALID_REQUEST", "ERROR") and rid and rid == self.rate_id:
                self.can_nudge, self.nudge_until, self.rate = False, 0, 1.0  # this speaker can't: it jumps instead
                print("sound: %s won't change its speed, so it jumps instead" % self.device["name"], flush=True)
            elif kind == "LOAD_FAILED" and rid == self.load_id:
                self.end("%s can’t play this sound, so it stays on the TV." % self.device["name"])
            elif kind == "MEDIA_STATUS" and not 0 < (rid or 0) < self.moved:
                for st in m.get("status") or []:
                    self._hear_media(st, rid)

    def _hear_media(self, st, rid):
        url = (st.get("media") or {}).get("contentId")
        if url and self.at and self.at in url:
            self.media = st.get("mediaSessionId")
        elif url or self.media is None or st.get("mediaSessionId") != self.media:
            return
        player = st.get("playerState")
        if player == "IDLE":
            if st.get("idleReason") in ("CANCELLED", "INTERRUPTED", "ERROR"):
                self.end("The sound was stopped on %s; it is back on the TV." % self.device["name"])
            return
        if st.get("playbackRate") is not None:
            rate = float(st["playbackRate"])
            if rid and rid == self.rate_id and abs(rate - self.rate) > 0.001:
                self.can_nudge, self.nudge_until = False, 0
                print("sound: %s kept its own speed, so it jumps instead" % self.device["name"], flush=True)
            self.rate = rate
        if st.get("currentTime") is not None:
            self.pos, self.pos_t = float(st["currentTime"]), time.monotonic()
            self.answers += 1
        before, self.phase = self.phase, {"PLAYING": "playing", "PAUSED": "paused"}.get(player, "buffering")
        if before == "playing" and self.phase == "buffering" and not self.jumped:
            print("sound: %s stalled at %.1f s" % (self.device["name"], self.pos), flush=True)


def see_off(device, launched, app_session, app_id=APP, until=0.0, replaced=lambda: False):
    """Makes sure a device has really stopped Catfin's player (or menu). A Chromecast can throw away a STOP whose connection closes
    right behind it, and then plays on with nobody in charge; so this asks again, on a connection of its own, until it is gone.
    `until`: an app asked for a moment ago may still appear before that time, and is then stopped too."""
    for _ in range(4):
        if not launched or replaced():
            return  # never started, or something else runs there by now
        try:
            channel = castv2.Channel(device["host"], device["port"])
            try:
                channel.send(castv2.PLATFORM, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
                channel.send(castv2.PLATFORM, castv2.NS_RECEIVER, {"type": "GET_STATUS", "requestId": 1})
                end = max(time.monotonic() + 4, until + 1)
                while time.monotonic() < end:
                    heard = channel.poll(0.3)
                    if replaced():
                        return
                    if not heard and not app_session:
                        channel.send(castv2.PLATFORM, castv2.NS_RECEIVER, {"type": "GET_STATUS", "requestId": 1})
                    for _src, _dest, ns, m in heard:
                        if ns != castv2.NS_RECEIVER or m.get("type") != "RECEIVER_STATUS":
                            continue
                        app = next((a for a in (m.get("status") or {}).get("applications") or []
                                    if a.get("appId") == app_id and app_session in (None, a.get("sessionId"))), None)
                        if not app and (app_session or time.monotonic() > until):
                            return
                        if app:
                            app_session = app["sessionId"]
                            channel.send(castv2.PLATFORM, castv2.NS_RECEIVER, {"type": "STOP", "sessionId": app_session, "requestId": 2})
            finally:
                channel.close()
        except OSError:
            time.sleep(2)
    print("%s may still be playing" % device["name"], file=sys.stderr, flush=True)


# ---------- the agent
class Agent:
    def __init__(self, data, user, port=PORT):
        self.data, self.user, self.port = data, user, port
        self.session, self.lock = None, threading.Lock()
        self.turns, self.hands = threading.Condition(), {}  # each phone's next button (turn())
        self.files, self.files_lock = None, threading.Lock()
        self.no_menu = False  # videos end on the TV's own picture: the menu wasn't asked for, or it didn't open the last time

    def take_files(self, session, host):
        """The address the Chromecast reads from, for this session from now on. A session that is still winding down
        hands its server over rather than holding the port (a new start from another phone must never find it in use)."""
        with self.files_lock:
            f = self.files
            if f is None:
                f = self.files = FileServer(self.port, host)
                threading.Thread(target=f.serve_forever, daemon=True, name="cast-files").start()
            else:
                f.hang_up()  # (what the last device kept open is not for this one)
            f.owner, f.menu, f.shown, f.sounds = session, session.menu, {"host": host, "files": {}}, {}
            return f

    def give_back_files(self, session):
        """Closes the server when the session that ends is still the one using it."""
        with self.files_lock:  # (held to the end: a start meanwhile waits for the port, at most half a second)
            f = self.files
            if not f or f.owner is not session:
                return
            self.files = None
            f.shutdown()
            f.server_close()

    def remembered(self):
        try:
            return json.loads(db.get_meta("cast_devices") or "[]")
        except ValueError:
            return []

    def devices(self):
        """The Chromecasts that are on now. One seen before that missed the question is tried at its last address."""
        found = castv2.discover()
        ids = {d["id"] for d in found}
        old = [d for d in self.remembered() if d["id"] not in ids]
        found += [d for d in old if castv2.answers(d["host"], d["port"])]
        db.set_meta("cast_devices", json.dumps((found + [d for d in old if d not in found])[:12]))
        return [{"id": d["id"], "name": d["name"], "model": d["model"]} for d in found]

    def status(self):
        return self.session.report() if self.session else {"available": True, "session": None, "menu": None}

    def stop_all(self, seconds=8):
        """Ends what plays and waits until the TV and the speaker have been told (their threads see them off)."""
        s = self.session
        if not s or not s.is_alive():
            return
        k = s.speaker
        s.end("Casting restarted on the server.")
        s.join(seconds)
        if k:
            k.join(seconds)

    def running(self, q):
        """The session on the Chromecast that is meant (none named: whichever there is)."""
        s = self.session
        return s if s and not s.over and q.get("device") in (None, s.device["id"]) else None

    def start(self, q):
        """A video there, or (no item) the menu."""
        iid, position = q.get("item"), q.get("position")
        s = self.running(q)
        if s:
            s.touched = time.monotonic()
            if iid:  # (or something plays already: the menu comes after it)
                s.load(iid, position)
                s.menu.place = None  # (that is for what was picked on the TV itself)
            return
        device = next((d for d in self.remembered() if d["id"] == q.get("device")), None)
        if not device:
            raise Refused("That Chromecast isn’t there any more.")
        s = self.session
        if s and not s.over:
            s.end()  # (another device, or another phone: the last one stops, the new one takes over)
        self.no_menu = bool(iid) and q.get("menu") is not True  # (after a video the menu comes only if it was wanted)
        new = Session(self, device, iid, position)
        if s:  # (its apps may be there for another moment: not to be taken for the new ones)
            if s.device["id"] == device["id"]:
                new.stale.add(s.app_session)
            new.old_sounds |= s.old_sounds | {s.speaker and s.speaker.app_session}
        self.session = new
        new.start()
        if iid:
            self.give_sound(self.session)

    def give_sound(self, s):
        """A video starts: this TV's sound goes to the speaker that was chosen for it before, if any."""
        sound = self.sound_for(s.device["id"])
        spk = next((d for d in self.remembered() if d["id"] == sound.get("id")), None)
        if spk:
            s.set_sound(spk, (sound.get("delays") or {}).get(spk["id"], 0))

    def sound_for(self, tv):
        """{"id": the speaker that plays this TV's sound, or None; "delay": seconds, kept for the pair}"""
        try:
            return json.loads(db.get_meta("cast_sound") or "{}").get(tv) or {}
        except ValueError:
            return {}

    def keep_sound(self, tv, **what):
        try:
            all_ = json.loads(db.get_meta("cast_sound") or "{}")
        except ValueError:
            all_ = {}
        all_[tv] = {**(all_.get(tv) or {}), **what}
        db.set_meta("cast_sound", json.dumps(all_))

    def sound(self, s, q):
        tv = s.device["id"]
        if "delay" in q and q["delay"] is not None:
            seconds = float(q["delay"]) / 1000
            print("the speaker's delay: %d ms (was %d)" % (seconds * 1000, s.delay * 1000), flush=True)
            s.set_delay(seconds)
            spk = s.speaker
            if spk:
                delays = {**(self.sound_for(tv).get("delays") or {}), spk.device["id"]: s.delay}
                self.keep_sound(tv, delays=delays)
            return
        want = q.get("device")
        spk = next((d for d in self.remembered() if d["id"] == want), None) if want else None
        if want and not spk:
            raise Refused("That speaker isn’t there any more.")
        s.set_sound(spk, (self.sound_for(tv).get("delays") or {}).get(want, 0) if want else 0)
        self.keep_sound(tv, id=want if spk else None)

    def key(self, q):
        """Buttons of the remote, for the menu ("down down ok"). Where it is closed, the first one opens it again."""
        keys = str(q.get("key") or "").split()
        if not keys or len(keys) > tvmenu.KEEP or any(k not in tvmenu.KEYS for k in keys):
            raise ValueError("key")
        s = self.running(q)
        if not s:
            return self.start({"device": q.get("device")})
        s.touched = time.monotonic()
        if not s.v:
            s.menu.press(keys, q.get("took"))

    @contextlib.contextmanager
    def turn(self, q):
        """The remote sends every button by itself, so one may overtake another: each waits here until those before it are
        through. For a moment only, because one may never come."""
        hand, no = q.get("from"), q.get("no")
        if q.get("do") != "key" or not isinstance(hand, str) or not isinstance(no, int) or len(hand) > 32:
            yield
            return
        with self.turns:
            self.turns.wait_for(lambda: no <= self.hands.get(hand, 1), 0.3)
        try:
            yield
        finally:
            with self.turns:
                self.hands[hand] = max(no + 1, self.hands.pop(hand, 1))  # (the one used last stands last)
                while len(self.hands) > 8:
                    del self.hands[next(iter(self.hands))]
                self.turns.notify_all()

    def handle(self, q):
        with self.turn(q):
            return self._handle(q)

    def _handle(self, q):
        """One question from the web service; always an answer, with an "error" in words when it can't be done."""
        do = q.get("do")
        try:
            if do == "devices":
                return {"devices": self.devices()}
            with self.lock:
                s = self.session
                if do == "load" and q.get("item"):
                    self.start(q)
                elif do == "tune":  # by eye and ear: from whatever is there, or from nothing (then it ends with the tuning)
                    if not (s and not s.over and s.speaker) and not self.sound_for(q.get("device") or (s.device["id"] if s else "")).get("id"):
                        raise Refused("Choose a speaker for this TV’s sound first: play something there, then the cast button and “Sound on …”.")
                    if not self.running(q):
                        self.start({"device": q.get("device")})
                        self.session.tune_only = True
                    s = self.session
                    s.unattended, s.touched = 0, time.monotonic()
                    s.measure("tune")
                elif do == "menu":
                    self.start({"device": q.get("device")})
                elif do == "key":
                    self.key(q)
                elif do == "close":  # disconnected: the TV goes back to its own picture
                    if self.running(q):
                        s.end()
                elif do != "status":
                    if not s or s.over or not s.v and do != "volume":
                        raise Refused("Nothing is playing on a Chromecast.")
                    s.unattended, s.touched = 0, time.monotonic()
                    {"play": s.play, "pause": s.pause, "next": s.next, "stop": s.video_over, "seek": lambda: s.seek(q.get("position")),
                     "volume": lambda: s.set_volume(q.get("level"), q.get("muted")), "subs": lambda: s.set_subs(q.get("lang")), "sound": lambda: self.sound(s, q), "measure": s.measure, "measured": s.measured, 
                     "listen": lambda: s.listen(True), "listened": lambda: s.listen(False, q.get("d"))}[do]()
            return self.status()
        except Refused as e:
            return {**self.status(), "error": str(e)}
        except (KeyError, TypeError, ValueError):
            return {"error": "bad request"}
        except Exception as e:  # noqa: BLE001
            print("cast: %r" % e, file=sys.stderr, flush=True)
            return {"error": "That didn’t work: %s" % e}


def serve(agent, path):
    class Ask(socketserver.StreamRequestHandler):
        timeout = 10

        def handle(self):
            try:
                self.wfile.write(json.dumps(agent.handle(json.loads(self.rfile.readline(65536)))).encode() + b"\n")
            except (OSError, ValueError, AttributeError):
                pass
            finally:
                db.close()

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    if os.path.exists(path):
        os.remove(path)
    with Server(path, Ask) as server:
        os.chmod(path, 0o600)
        print("cast agent listening on %s" % path, flush=True)
        server.serve_forever()


def leftovers(agent):
    """At the start: a TV or speaker still playing something of an agent before this one (stopped without a word, or a
    restart) is stopped. Only what this server gave it, by its address and port."""
    pairs = []
    try:
        for tv, v in json.loads(db.get_meta("cast_sound") or "{}").items():
            pairs += [tv, (v or {}).get("id")]
    except ValueError:
        return
    for d in agent.remembered():
        if d["id"] not in pairs:
            continue
        try:
            channel = castv2.Channel(d["host"], d["port"], timeout=3)
        except OSError:
            continue
        try:
            channel.send(castv2.PLATFORM, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
            channel.send(castv2.PLATFORM, castv2.NS_RECEIVER, {"type": "GET_STATUS", "requestId": 1})
            ours, app, end = ":%d/" % agent.port, None, time.monotonic() + 4
            while time.monotonic() < end:
                for _src, _dest, ns, m in channel.poll(0.3):
                    if ns == castv2.NS_RECEIVER and m.get("type") == "RECEIVER_STATUS" and not app:
                        app = next((a for a in (m.get("status") or {}).get("applications") or [] if a.get("appId") == APP), None)
                        if not app:
                            end = 0  # (nothing of that kind there: the next device)
                            break
                        channel.send(app["transportId"], castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
                        channel.send(app["transportId"], castv2.NS_MEDIA, {"type": "GET_STATUS", "requestId": 2})
                    elif ns == castv2.NS_MEDIA and m.get("type") == "MEDIA_STATUS" and app:
                        if any(ours in ((st.get("media") or {}).get("contentId") or "") for st in m.get("status") or []):
                            print("stopping what was left playing on %s" % d["name"], flush=True)
                            channel.send(castv2.PLATFORM, castv2.NS_RECEIVER, {"type": "STOP", "sessionId": app["sessionId"], "requestId": 3})
                            channel.poll(0.5)
                        end = 0
                        break
        except OSError:
            pass
        finally:
            channel.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Catfin's cast agent")
    ap.add_argument("--config", default="/etc/catfin/config.json")
    a = ap.parse_args(argv)
    with open(a.config, encoding="utf-8") as f:
        conf = json.load(f)
    data = conf.get("data", "/srv/data/catfin")
    db.open_db(os.path.join(data, "catfin.db"))
    agent = Agent(data, conf["owner_login"].lower())
    threading.Thread(target=lambda: (leftovers(agent), db.close()), daemon=True, name="cast-leftovers").start()

    def stop(*_):  # (systemd's stop, a restart, a deploy): the TV and the speaker stop too, never one without the other
        agent.stop_all()
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    serve(agent, cast.SOCKET)


if __name__ == "__main__":
    main()
