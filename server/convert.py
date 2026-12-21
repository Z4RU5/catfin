"""The background worker: once per file, what a browser can't play as it is becomes something it can.

- needs_convert: MKV or E-AC-3/AC-3/DTS audio -> MP4 with the video copied (no re-encode) and the audio copied when a
  browser decodes it, else AAC stereo 192k. Written to converted/<file id>.mp4.tmp, renamed when ffmpeg succeeds,
  only then becomes the file's play_path. The original is never touched.
- subtitles: every text subtitle inside the file, and .srt/.ass files beside it, become converted/<file id>.<n>.vtt.
One job at a time, at the lowest priority.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

import db
import probe

_wake = threading.Event()


def wake():
    _wake.set()


def _next_job():
    f = db.row("SELECT * FROM files WHERE role='video' AND status='needs_convert' ORDER BY rel_path LIMIT 1")
    if f:
        return f
    for f in db.rows("SELECT * FROM files WHERE role='video' AND status IN ('ok','converted') ORDER BY rel_path"):
        if '"vtt"' not in (f["probe_json"] or ""):
            return f
    return None


def _ffmpeg(args, duration, on_progress):
    exe = shutil.which("ffmpeg")
    if not exe:
        raise OSError("ffmpeg is not installed")
    cmd = ([shutil.which("nice"), "-n", "15"] if shutil.which("nice") else []) + [exe, "-hide_banner", "-nostdin", "-v", "error", "-y"] + args
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    err = []
    t = threading.Thread(target=lambda: err.extend(p.stderr), daemon=True)
    t.start()
    last = 0
    for line in p.stdout:
        m = re.match(r"out_time_us=(\d+)", line)
        if m and duration and time.time() - last > 2:
            on_progress(min(0.99, int(m.group(1)) / 1e6 / duration))
            last = time.time()
    p.wait()
    t.join(timeout=5)
    if p.returncode != 0:
        raise OSError(("".join(err).strip() or "ffmpeg failed (exit %d)" % p.returncode)[-400:])


def group_of(item_id):
    """Choices of soundtrack and subtitles are kept per show (all its episodes) or per film."""
    it = db.row("SELECT id, kind, parent_id FROM items WHERE id=?", (item_id,))
    if not it:
        return item_id
    return it["parent_id"] if it["kind"] == "episode" and it["parent_id"] else it["id"]


def track_pref(item_id):
    return db.row("SELECT audio, subs FROM track_prefs WHERE group_id=?", (group_of(item_id),)) or {}


def wanted_audio(item_id):
    """The soundtrack languages to try, in order: the show's (or film's) own choice, the Settings default, English."""
    out = []
    own = track_pref(item_id).get("audio")
    if own:
        out.append(own)
    out.append(db.get_meta("pref_audio") or "eng")
    return out + ["eng"]


def pick_for(f):
    """The soundtrack entry {index, lang, codec} this file should be prepared with, or None (one or no soundtrack)."""
    info = json.loads(f["probe_json"] or "{}")
    audio = [a for a in info.get("audio") or [] if a.get("index") is not None]
    return probe.pick_by(audio, wanted_audio(f["item_id"])) if audio else None


def _mp4_args(f):
    """The output options of the browser-ready MP4: the video copied, the chosen soundtrack (copied when a browser
    plays it, else AAC stereo), no subtitles, data or chapters inside."""
    audio_copy = f["acodec"] in probe.AUDIO_OK - {"vorbis", "flac"}
    # the soundtrack probe.pick_audio chose (English before a dub that comes first in the file)
    pick = json.loads(f["probe_json"] or "{}").get("audio_pick")
    args = ["-map", "0:v:0", "-map", ("0:%d" % pick) if pick is not None else "0:a:0?", "-c:v", "copy"]
    args += ["-c:a", "copy"] if audio_copy else ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
    if f["vcodec"] == "hevc":
        args += ["-tag:v", "hvc1"]  # Apple and some Android decoders want this tag for HEVC in MP4
    return args + ["-sn", "-dn", "-map_chapters", "-1", "-movflags", "+faststart", "-f", "mp4"]


def _progress_of(f):
    def progress(p):  # only for the app's percentage: a busy database must never stop the conversion
        try:
            db.run("UPDATE files SET progress=? WHERE id=?", (p, f["id"]))
        except sqlite3.Error:
            pass
    return progress


def _external_subs(data, f, n):
    """.srt/.ass files beside the video (small, one quick run each), numbered from n on."""
    made = []
    out_dir = os.path.join(data, "converted")
    for s in db.rows("SELECT rel_path FROM files WHERE item_id=? AND role='subtitle' ORDER BY rel_path", (f["item_id"],)):
        name = s["rel_path"].rsplit("/", 1)[-1]
        m = re.search(r"\.([a-z]{2,3})\.[a-z]{3}$", name, re.I)
        lang = m.group(1).lower() if m else "und"
        final = os.path.join(out_dir, "%s.%d.vtt" % (f["id"], n))
        try:
            _ffmpeg(["-i", os.path.join(data, "library", s["rel_path"]), "-map", "0:s:0", "-c:s", "webvtt", "-f", "webvtt", final + ".tmp"], None, lambda p: None)
            os.replace(final + ".tmp", final)
            made.append({"n": n, "lang": lang, "label": probe.language_name(lang)})
            n += 1
        except OSError:
            if os.path.exists(final + ".tmp"):
                os.remove(final + ".tmp")
    return made


def plan(data, f):
    """What one read of a file makes: `args` (ffmpeg's options after its input), `outs` ((tmp, final) pairs), and
    what record() needs afterwards. The drive agent uses it too, feeding ffmpeg the bytes as it copies them."""
    info = json.loads(f["probe_json"] or "{}")
    p = pick_for(f)  # the choice as it stands now (a show's own soundtrack may have been chosen since the probe)
    if p:
        info["audio_pick"] = p["index"]
        f = dict(f, acodec=p.get("codec") or f["acodec"], probe_json=json.dumps(info))
    out_dir = os.path.join(data, "converted")
    os.makedirs(out_dir, exist_ok=True)
    remuxing = f["status"] in ("needs_convert", "converting")
    embedded = sorted((s for s in info.get("subs", []) if s.get("text")), key=lambda s: probe.rank(s.get("lang")))
    args, outs = [], []
    if remuxing:
        final = os.path.join(out_dir, f["id"] + ".mp4")
        args += _mp4_args(f) + [final + ".tmp"]
        outs.append((final + ".tmp", final))
    for n, s in enumerate(embedded):
        final = os.path.join(out_dir, "%s.%d.vtt" % (f["id"], n))
        args += ["-map", "0:%d" % s["index"], "-c:s", "webvtt", "-f", "webvtt", final + ".tmp"]
        outs.append((final + ".tmp", final))
    return {"f": f, "info": info, "pick": p, "remuxing": remuxing, "embedded": embedded, "args": args, "outs": outs}


def discard(pl):
    for tmp, _ in pl["outs"]:
        if os.path.exists(tmp):
            os.remove(tmp)


def keep(pl):
    for tmp, final in pl["outs"]:
        os.replace(tmp, final)


def record(data, pl):
    """The files row once the plan's outputs are in place: the subtitles it has, and the MP4 as what plays."""
    f, info, p, embedded = pl["f"], pl["info"], pl["pick"], pl["embedded"]
    made = [{"n": n, "lang": s.get("lang") or "und", "label": probe.language_name(s.get("lang"), s.get("title"))} for n, s in enumerate(embedded)]
    made = _external_subs(data, f, len(embedded)) + made  # a file put beside the video wins over the same language inside it
    if pl["remuxing"]:
        if p:
            info["prepared_audio"] = probe.canon(p.get("lang"))  # what the copy on the server really holds
        db.run("UPDATE files SET status='converted', progress=1, play_path=?, mime='video/mp4', acodec=? WHERE id=?",
               ("converted/%s.mp4" % f["id"], f["acodec"], f["id"]))
    info["vtt"] = made
    db.run("UPDATE files SET probe_json=? WHERE id=?", (json.dumps(info), f["id"]))


def prepare(data, f):
    """Everything in one read of the file (a pass per subtitle language would read a large file once per language):
    the MP4 when one is needed, and every text subtitle inside the file as WebVTT. Raises OSError when ffmpeg fails; work() then tries the old way."""
    pl = plan(data, f)
    if pl["outs"]:
        if pl["remuxing"]:
            db.run("UPDATE files SET status='converting', progress=0, error=NULL WHERE id=?", (f["id"],))
        src = os.path.join(data, "library", f["rel_path"])
        try:
            _ffmpeg(["-progress", "pipe:1", "-i", src] + pl["args"], f["duration"] if pl["remuxing"] else None, _progress_of(f))
        except Exception:
            discard(pl)
            raise
        keep(pl)
    record(data, pl)


def remux(data, f):
    """The MP4 alone (the fallback when the one-pass prepare() failed)."""
    src = os.path.join(data, "library", f["rel_path"])
    out_dir = os.path.join(data, "converted")
    os.makedirs(out_dir, exist_ok=True)
    final = os.path.join(out_dir, f["id"] + ".mp4")
    tmp = final + ".tmp"
    args = ["-progress", "pipe:1", "-i", src] + _mp4_args(f) + [tmp]
    db.run("UPDATE files SET status='converting', progress=0, error=NULL WHERE id=?", (f["id"],))
    try:
        _ffmpeg(args, f["duration"], _progress_of(f))
        os.replace(tmp, final)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    db.run("UPDATE files SET status='converted', progress=1, play_path=?, mime='video/mp4' WHERE id=?",
           ("converted/%s.mp4" % f["id"], f["id"]))


def subtitles(data, f):
    """Writes the VTT files and records them in probe_json['vtt'] (an empty list when there are none)."""
    info = json.loads(f["probe_json"] or "{}")
    src = os.path.join(data, "library", f["rel_path"])
    out_dir = os.path.join(data, "converted")
    os.makedirs(out_dir, exist_ok=True)
    made, n, beside = [], 0, []
    jobs = [(src, "0:%d" % s["index"], s.get("lang") or "und", s.get("title")) for s in info.get("subs", []) if s.get("text")]
    for s in db.rows("SELECT rel_path FROM files WHERE item_id=? AND role='subtitle' ORDER BY rel_path", (f["item_id"],)):
        name = s["rel_path"].rsplit("/", 1)[-1]
        m = re.search(r"\.([a-z]{2,3})\.[a-z]{3}$", name, re.I)
        beside.append((os.path.join(data, "library", s["rel_path"]), "0:s:0", m.group(1).lower() if m else "und", None))
    jobs = beside + jobs
    jobs.sort(key=lambda j: probe.rank(j[2]))  # the preferred languages first in the player's menu
    for path, stream, lang, title in jobs:
        final = os.path.join(out_dir, "%s.%d.vtt" % (f["id"], n))
        try:
            _ffmpeg(["-i", path, "-map", stream, "-c:s", "webvtt", "-f", "webvtt", final + ".tmp"], None, lambda p: None)
            os.replace(final + ".tmp", final)
            made.append({"n": n, "lang": lang, "label": probe.language_name(lang, title)})
            n += 1
        except OSError:
            if os.path.exists(final + ".tmp"):
                os.remove(final + ".tmp")
    info["vtt"] = made
    db.run("UPDATE files SET probe_json=? WHERE id=?", (json.dumps(info), f["id"]))


def convert(data, f):
    """One file: everything in one read of it. When that fails (a damaged subtitle track, say) the video alone, then the
    subtitles together, and only when those fail too one at a time: a read of the whole file each, hours for a large one
    with 50 of them."""
    try:
        return prepare(data, f)
    except OSError as e:
        print("one pass failed:", f["rel_path"], "|", e, file=sys.stderr, flush=True)
    f = db.row("SELECT * FROM files WHERE id=?", (f["id"],))
    if f["status"] in ("needs_convert", "converting"):
        remux(data, f)
        f = db.row("SELECT * FROM files WHERE id=?", (f["id"],))
        try:
            return prepare(data, f)
        except OSError:
            pass
    subtitles(data, f)


def work(data):
    """The worker's loop (a daemon thread in the server). A job that was cut off (restart) starts again."""
    db.run("UPDATE files SET status='needs_convert', progress=NULL WHERE status='converting'")
    while True:
        try:
            f = _next_job()
        except sqlite3.Error:
            time.sleep(10)  # the database was busy for over a minute: look again, never stop the worker
            continue
        if not f:
            _wake.wait(30)  # the import is another process: it can't wake this one, so look again soon
            _wake.clear()
            continue
        try:
            convert(data, f)
        except sqlite3.Error:
            # the database, not the file: back in the queue, tried again after a pause
            time.sleep(10)
            try:
                db.run("UPDATE files SET status=CASE WHEN status='converting' THEN 'needs_convert' ELSE status END, progress=NULL WHERE id=?", (f["id"],))
            except sqlite3.Error:
                pass
            continue
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the worker
            db.run("UPDATE files SET status='failed', error=?, progress=NULL WHERE id=?", (str(e)[:400], f["id"]))
            info = json.loads(f["probe_json"] or "{}")
            info.setdefault("vtt", [])
            db.run("UPDATE files SET probe_json=? WHERE id=?", (json.dumps(info), f["id"]))


def repick(lang=None, where="1=1", args=()):
    """A soundtrack choice changed (Settings ▸ Sound when lang is given, or a show's or film's own choice): the files
    on the server (all, or those `where` picks) choose their soundtrack again; where that changes the track, the file is
    prepared again (its old copy keeps playing meanwhile). Returns how many."""
    if lang:
        probe.set_prefer(lang)
    n = 0
    for f in db.rows("SELECT id, item_id, status, probe_json FROM files WHERE role='video' AND status IN "
                     "('ok','converted','needs_convert','failed') AND (%s)" % where, args):
        info = json.loads(f["probe_json"] or "{}")
        audio = info.get("audio") or []
        if len(audio) < 2 or any(a.get("index") is None for a in audio):
            continue  # one soundtrack only (or an old probe): nothing to choose
        pick = pick_for(f)["index"]
        if pick == info.get("audio_pick"):
            continue
        info["audio_pick"] = pick
        codec = next(a.get("codec") for a in audio if a["index"] == pick)
        playable_as_is = f["status"] == "ok" and pick == audio[0]["index"]
        db.run("UPDATE files SET probe_json=?, acodec=?, status=?, error=NULL WHERE id=?",
               (json.dumps(info), codec, f["status"] if playable_as_is else "needs_convert", f["id"]))
        n += 1
    wake()
    return n


def set_track_pref(item_id, audio=None, subs=None):
    """The player's Audio & subtitles choice, kept for the whole show (or film). Returns how many episodes on the server
    are prepared again for a new soundtrack."""
    g = group_of(item_id)
    old = db.row("SELECT audio, subs FROM track_prefs WHERE group_id=?", (g,)) or {}
    db.run("""INSERT INTO track_prefs (group_id, audio, subs, updated_at) VALUES (?,?,?,?)
              ON CONFLICT(group_id) DO UPDATE SET audio=excluded.audio, subs=excluded.subs, updated_at=excluded.updated_at""",
           (g, audio if audio is not None else old.get("audio"), subs if subs is not None else old.get("subs"), db.now()))
    if audio is None or audio == old.get("audio"):
        return 0
    return repick(where="item_id IN (SELECT id FROM items WHERE id=? OR parent_id=?)", args=(g, g))


def queue_length():
    r = db.row("SELECT COUNT(*) n FROM files WHERE role='video' AND status IN ('needs_convert','converting')")
    return r["n"] if r else 0


def start(data):
    threading.Thread(target=work, args=(data,), daemon=True, name="convert").start()
