"""A video's sound alone, for a cast speaker (a Nest) that plays it while the TV shows the picture (catfin_cast.py).

- make(): converted/<file id>.sound.m4a, AAC stereo, its second 0 the video's second 0. Made during "Get ready" by the
  converter once a speaker is paired with a TV (wanted()), so a cast never waits for it; else by the cast agent itself.
- measuring(): a short clip for measuring how much later the speaker is heard than the TV: the TV's sound clicks at
  1 kHz on every whole second, the speaker's at 3 kHz on every half second. The phone listens to both at once.
"""
import json
import os
import shutil
import subprocess
import sys

import db

RATE = "128k"
CLIP = 30  # seconds of the measuring clip
LOW, HIGH = 1000, 3000  # the TV's and the speaker's clicks (Hz)


def path_for(data, fid):
    return os.path.join(data, "converted", "%s.sound.m4a" % fid)


def fresh(data, fid, source):
    """Is there a sound file made from this copy of the video (not from one before it)?"""
    try:
        return os.stat(path_for(data, fid)).st_mtime_ns >= os.stat(source).st_mtime_ns
    except OSError:
        return False


def wanted():
    """Is any TV's sound sent to a speaker? Only then are sound files made ahead."""
    try:
        return any((v or {}).get("id") for v in json.loads(db.get_meta("cast_sound") or "{}").values())
    except ValueError:
        return False


def _ffmpeg(args, gentle):
    exe = shutil.which("ffmpeg")
    if not exe:
        raise OSError("ffmpeg is not installed")
    nice = [shutil.which("nice"), "-n", "15"] if gentle and shutil.which("nice") else []
    r = subprocess.run(nice + [exe, "-hide_banner", "-v", "error", "-nostdin", "-y"] + args, capture_output=True, timeout=1800)
    if r.returncode:
        raise OSError(r.stderr.decode("utf-8", "replace").strip()[-400:] or "ffmpeg failed (exit %d)" % r.returncode)


def make(data, fid, source, gentle=False):
    """The sound file for this video file (made now if it isn't there, or older than the video); its path. OSError on failure."""
    out = path_for(data, fid)
    if fresh(data, fid, source):
        return out
    tmp = "%s.%d.tmp" % (out, os.getpid())  # (the converter and the cast agent may both be at it)
    try:
        # aresample: silence in front where the sound starts after the picture, so both count from the same second 0
        _ffmpeg(["-i", source, "-map", "0:a:0", "-vn", "-sn", "-dn", "-af", "aresample=async=1:first_pts=0", "-ac", "2",
                 "-c:a", "aac", "-b:a", RATE, "-movflags", "+faststart", "-f", "mp4", tmp], gentle)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return out


def measuring(data):
    """(the clip for the TV, its sound for the speaker), made once."""
    video = os.path.join(data, "converted", "measure.mp4")
    sound = path_for(data, "measure")
    if os.path.isfile(video) and fresh(data, "measure", video):
        return video, sound
    click = "0.25*sin(2*PI*%d*t)*lt(mod(t-%s,1),0.04)"
    tmp = video + ".tmp"
    _ffmpeg(["-f", "lavfi", "-i", "color=c=black:s=640x360:r=25:d=%d" % CLIP,
             "-f", "lavfi", "-i", "aevalsrc='%s':s=48000:d=%d" % (click % (LOW, "0"), CLIP),
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", RATE, "-shortest", "-movflags", "+faststart", "-f", "mp4", tmp], False)
    os.replace(tmp, video)
    tmp = sound + ".tmp"
    _ffmpeg(["-f", "lavfi", "-i", "aevalsrc='%s':s=48000:d=%d" % (click % (HIGH, "0.5"), CLIP), "-ac", "2",
             "-c:a", "aac", "-b:a", RATE, "-movflags", "+faststart", "-f", "mp4", tmp], False)
    os.replace(tmp, sound)
    return video, sound


_failed = set()  # files whose sound couldn't be made: not tried again until the next start


def backfill(data):
    """One sound file that is missing for a video on the server, made gently; False when there is none to make."""
    if not wanted():
        return False
    for f in db.rows("SELECT id, play_path FROM files WHERE role='video' AND status IN ('ok','converted') AND play_path IS NOT NULL ORDER BY rel_path"):
        src = os.path.join(data, *f["play_path"].split("/"))
        if f["id"] not in _failed and os.path.isfile(src) and not fresh(data, f["id"], src):
            try:
                make(data, f["id"], src, gentle=True)
            except OSError as e:
                print("sound file for %s: %s" % (f["id"], e), file=sys.stderr, flush=True)
                _failed.add(f["id"])
                continue
            return True
    return False
