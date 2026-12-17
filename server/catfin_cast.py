#!/usr/bin/env python3
"""The cast agent: plays Catfin's videos on a Chromecast on the home network (catfin-cast.service).

  catfin_cast.py --config /etc/catfin/config.json

A Chromecast isn't on Tailscale and can't open Catfin's own address. So the server drives it: the app (on any device,
anywhere on the tailnet) is only the remote control, and may be closed while the TV plays on. This is a process of its
own because it is the one part that talks to the home network; the web service stays on localhost and asks it through a
Unix socket (cast.py).

- It finds the Chromecasts (castv2.py), starts Google's own plain player on the chosen one and gives it an address.
- That address is a small web server (port 8197) that exists only while something is cast, answers only the Chromecast in
  use, and only under a long random path that is new for every video. It serves that one video, its subtitles and poster.
- It saves the place every 10 s like the player does, goes on to the next episode at the end, and picks up a new copy of
  the file (another soundtrack) by itself. Lost Wi-Fi: it looks for the running player again for a minute.
"""
import argparse
import json
import os
import secrets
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
import state  # noqa: E402
import stream  # noqa: E402

APP = "CC1AD845"      # Google's Default Media Receiver: a plain video player every Chromecast has
PORT = 8197
DEVICE = "Chromecast"  # how its saves are marked (state.device)
SAVE_EVERY, ASK_EVERY, PING_EVERY = 10, 5, 5
SILENT = 20           # seconds without a word from the device: the connection is dead
START_WITHIN = 45     # seconds for the player to start, or a video to begin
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
    return {"item": iid, "title": show["title"] if show else view["title"], "label": label, "path": path, "mime": f["mime"] or "video/mp4",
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

    def answer(self, head=False):
        shown = self.server.shown
        hit = shown["files"].get(self.path.split("?")[0]) if self.client_address[0] == shown["host"] else None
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
        self.shown = {"host": host, "files": {}}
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


# ---------- one evening on one Chromecast
class Session(threading.Thread):
    """Its thread owns the connection. The app's commands come in from other threads, under the same lock."""

    def __init__(self, agent, device, iid, position=None):
        super().__init__(daemon=True, name="cast")
        self.agent, self.device = agent, device
        self.lock = threading.RLock()
        self.over, self.why = False, None
        self.channel = self.transport = self.app_session = None
        self.launched = False
        self.asked = self.unattended = 0
        self.volume, self.muted = None, False
        self.v = None
        self.files = None
        self.load(iid, position)  # refuses before anything starts
        self.files = FileServer(agent.port, device["host"])
        self.at = self.files.show(self.v)
        threading.Thread(target=self.files.serve_forever, daemon=True, name="cast-files").start()

    # --- what is playing
    def load(self, iid, position=None, paused=False):
        v = source(self.agent.data, self.agent.user, iid, self.device["model"])
        with self.lock:
            self.save()
            self.v, self.phase, self.media, self.started = v, "loading", None, False
            self.start_at = resume_at(v) if position is None else max(0.0, float(position))
            self.pos, self.pos_t = self.start_at, time.monotonic()
            self.autoplay, self.load_id, self.since = not paused, None, time.monotonic()
            if self.files:
                self.at = self.files.show(v)
            if self.transport:
                self._send_load()

    def position(self):
        p = self.pos + (time.monotonic() - self.pos_t if self.phase == "playing" else 0)
        return min(p, self.v["duration"]) if self.v["duration"] else p

    def save(self):
        """The place, as the player saves it. A busy database only costs this one save."""
        if not self.v or not self.started:
            return
        self.saved_t = time.monotonic()
        try:
            state.save_progress(self.agent.user, self.v["item"], self.position(), self.v["duration"], DEVICE)
        except Exception as e:  # noqa: BLE001
            print("saving the place: %s" % e, file=sys.stderr, flush=True)

    def status(self):
        with self.lock:
            v = self.v
            on = next((s for s in v["subs"] if s["id"] == v["sub"]), None)
            return {"device": {"id": self.device["id"], "name": self.device["name"]}, "item": v["item"], "title": v["title"], "label": v["label"],
                    "state": self.phase, "position": round(self.position(), 2), "duration": v["duration"], "next": v["next"],
                    "volume": self.volume, "muted": self.muted, "art": v["art"], "subs": on["lang"] if on else None,
                    "subs_label": on["label"] if on else None}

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
        return self._send(self.transport, castv2.NS_MEDIA, type=kind, mediaSessionId=self.media, **body)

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
        self._media("PLAY")

    def pause(self):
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
            if level is not None and float(level) > 0 and self.muted and muted is None:
                muted = False  # (louder or softer also means: let me hear it)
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
                    if not self.app_session:
                        self.end("%s doesn’t answer. Is it plugged in and on the home Wi-Fi?" % name)
                    elif time.monotonic() - lost > LOST_FOR:
                        self.end("Lost the connection to %s." % name)
                    else:
                        time.sleep(2)
                    continue
                try:
                    self._talk(channel)
                except OSError:
                    if not self.app_session:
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
            self._see_off()
            self.files.shutdown()
            self.files.server_close()
            db.close()

    def _see_off(self):
        """Makes sure the TV has really stopped. A Chromecast can throw away a STOP whose connection closes right behind
        it, and then plays on with nobody in charge; so this asks again, on a connection of its own, until it is gone."""
        for _ in range(4):
            if not self.launched:
                return  # never started, or something else runs there by now
            try:
                channel = castv2.Channel(self.device["host"], self.device["port"])
                try:
                    channel.send(castv2.PLATFORM, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
                    channel.send(castv2.PLATFORM, castv2.NS_RECEIVER, {"type": "GET_STATUS", "requestId": 1})
                    end = time.monotonic() + 4
                    while time.monotonic() < end:
                        for _src, _dest, ns, m in channel.poll(0.3):
                            if ns != castv2.NS_RECEIVER or m.get("type") != "RECEIVER_STATUS":
                                continue
                            app = next((a for a in (m.get("status") or {}).get("applications") or []
                                        if a.get("appId") == APP and self.app_session in (None, a.get("sessionId"))), None)
                            if not app:
                                return
                            channel.send(castv2.PLATFORM, castv2.NS_RECEIVER, {"type": "STOP", "sessionId": app["sessionId"], "requestId": 2})
                finally:
                    channel.close()
            except OSError:
                time.sleep(2)
        print("%s may still be playing" % self.device["name"], file=sys.stderr, flush=True)

    def _talk(self, channel):
        with self.lock:
            self.channel = channel
            channel.send(castv2.PLATFORM, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
            self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="GET_STATUS")
        heard = pinged = looked = time.monotonic()
        while True:
            for src, _dest, ns, m in channel.poll(0 if self.over else 0.5):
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
                    self.end("The video didn’t start on %s." % self.device["name"])
                elif self.phase == "playing" and now - self.saved_t > SAVE_EVERY:
                    self.save()
                if now - looked > ASK_EVERY and self.transport and self.media is not None:
                    looked = now
                    self._media("GET_STATUS")
                    self._new_copy()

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
        elif ns == castv2.NS_RECEIVER and kind == "LAUNCH_ERROR":
            self.end("%s couldn’t start its player (%s)." % (self.device["name"], m.get("reason") or "no reason given"))
        elif ns == castv2.NS_CONNECTION and kind == "CLOSE":
            if src == self.transport:  # its player is gone: ask the device what is running now
                self.transport = None
                self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="GET_STATUS")
        elif ns == castv2.NS_MEDIA and src == self.transport:
            if kind == "MEDIA_STATUS":
                if not m.get("status") and self.media is not None:
                    self.end()  # nothing loaded any more
                for st in m.get("status") or []:
                    self._hear_media(st)
            elif kind == "LOAD_FAILED" and m.get("requestId") == self.load_id:
                print("the Chromecast refused: %s" % json.dumps(m)[:500], file=sys.stderr, flush=True)
                self.end("%s can’t play this video." % self.device["name"])

    def _hear_device(self, status):
        vol = status.get("volume") or {}
        if vol.get("controlType") == "fixed":  # its sound goes out at full strength: only the TV or the amplifier changes it
            self.volume = None
        elif vol.get("level") is not None:
            self.volume = float(vol["level"])
        self.muted = bool(vol.get("muted", self.muted))
        app = next((a for a in status.get("applications") or [] if a.get("appId") == APP and self.app_session in (None, a.get("sessionId"))), None)
        if app and app.get("transportId"):
            if self.transport != app["transportId"]:
                self.app_session, self.transport = app["sessionId"], app["transportId"]
                self.channel.send(self.transport, castv2.NS_CONNECTION, {"type": "CONNECT", "origin": {}})
                if self.load_id is None:
                    self._send_load()
                else:  # back after a dropped connection: the video kept playing
                    self._send(self.transport, castv2.NS_MEDIA, type="GET_STATUS")
        elif self.app_session:
            self.app_session, self.launched = None, False  # (not ours to stop any more)
            self.end("Something else was started on %s." % self.device["name"] if status.get("applications") else None)
        elif not self.launched:
            self.launched = True
            self._send(castv2.PLATFORM, castv2.NS_RECEIVER, type="LAUNCH", appId=APP)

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
                return self.end("%s stopped: it couldn’t go on with this video." % self.device["name"])
            if why:
                return self.end()  # stopped from somewhere else (the Google Home app, a remote)
            return
        if st.get("currentTime") is not None:
            self.pos, self.pos_t = float(st["currentTime"]), now
        self.phase = {"PLAYING": "playing", "PAUSED": "paused"}.get(player, "buffering")
        if self.phase in ("playing", "paused") and not self.started:
            self.started, self.saved_t = True, now
        if self.phase == "paused" and before != "paused":
            self.unattended = 0
            self.save()
        want = [self.v["sub"]] if self.v["sub"] else []
        if first and st.get("activeTrackIds") is not None and list(st["activeTrackIds"]) != want:
            self._media("EDIT_TRACKS_INFO", activeTrackIds=want, textTrackStyle=TEXT_STYLE)  # chosen while it was starting

    def _finished(self):
        self.pos, self.pos_t, self.phase = self.v["duration"] or self.pos, time.monotonic(), "ended"
        self.started = True
        nxt = self.v["next"]
        if not nxt:
            return self.end()
        # nobody has touched it for some episodes: the next one waits for a press on play, as the player asks
        most = state.still_watching()
        wait = 0 < most <= self.unattended
        self.unattended = 0 if wait else self.unattended + 1
        try:
            self.load(nxt, paused=wait)
        except Refused as e:
            self.end("The next episode can’t follow: %s" % e)


# ---------- the agent
class Agent:
    def __init__(self, data, user, port=PORT):
        self.data, self.user, self.port = data, user, port
        self.session, self.lock = None, threading.Lock()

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
        s = self.session
        if s and s.over:
            return {"available": True, "session": None, "ended": {"item": s.v["item"], "why": s.why}}
        return {"available": True, "session": s.status() if s else None}

    def start(self, q):
        iid, position = q.get("item"), q.get("position")
        s = self.session
        if s and not s.over and q.get("device") in (None, s.device["id"]):
            return s.load(iid, position)
        device = next((d for d in self.remembered() if d["id"] == q.get("device")), None)
        if not device:
            raise Refused("That Chromecast isn’t there any more.")
        if s and not s.over:
            s.end()
        if s:
            s.join(10)  # its port is free again
        self.session = Session(self, device, iid, position)
        self.session.start()

    def handle(self, q):
        """One question from the web service; always an answer, with an "error" in words when it can't be done."""
        do = q.get("do")
        try:
            if do == "devices":
                return {"devices": self.devices()}
            with self.lock:
                s = self.session
                if do == "load":
                    self.start(q)
                elif do != "status":
                    if not s or s.over:
                        raise Refused("Nothing is playing on a Chromecast.")
                    s.unattended = 0
                    {"play": s.play, "pause": s.pause, "next": s.next, "stop": s.end, "seek": lambda: s.seek(q.get("position")),
                     "volume": lambda: s.set_volume(q.get("level"), q.get("muted")), "subs": lambda: s.set_subs(q.get("lang"))}[do]()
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


def main(argv=None):
    ap = argparse.ArgumentParser(description="Catfin's cast agent")
    ap.add_argument("--config", default="/etc/catfin/config.json")
    a = ap.parse_args(argv)
    with open(a.config, encoding="utf-8") as f:
        conf = json.load(f)
    data = conf.get("data", "/srv/data/catfin")
    db.open_db(os.path.join(data, "catfin.db"))
    serve(Agent(data, conf["owner_login"].lower()), cast.SOCKET)


if __name__ == "__main__":
    main()
