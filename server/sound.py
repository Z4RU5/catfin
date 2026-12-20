"""A video's sound alone, for a cast speaker (a Nest) that plays it while the TV shows the picture (catfin_cast.py).

- make(): converted/<file id>.sound.m4a, AAC stereo, its second 0 the video's second 0. Made during "Get ready" by the
  converter once a speaker is paired with a TV (wanted()), so a cast never waits for it; else by the cast agent itself.
- measuring(): a short clip for measuring how much later the speaker is heard than the TV: the TV's sound clicks at
  1 kHz every 3 s, the speaker's at 3 kHz halfway between. The phone listens to both at once.
- tuning(): a clip for setting the delay by eye and ear: something hits something on every odd second (a ball and a
  wall, a falling block, two bars, a bar on a line, 8 s each, round and round), with a flash and a sound of its own.
"""
import json
import os
import shutil
import subprocess
import sys

import db

RATE = "128k"
CLIP = 240  # seconds of the measuring clip (long enough for any wait; it ends when the phone is done)
EVERY = 3  # seconds between two clicks of one device (the other clicks halfway: up to 1.5 s late or early can be told apart)
LOW, HIGH = 1000, 3000  # the TV's and the speaker's clicks (Hz)


TUNE_CLIP = 320  # seconds of the tuning clip (it starts again when it runs out)
TUNE = "tune1"   # its file id (a new one for each new kind of clip)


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
    video = os.path.join(data, "converted", "measure4.mp4")  # (a new name for each new kind of clip)
    sound = path_for(data, "measure4")
    if os.path.isfile(video) and fresh(data, "measure4", video):
        return video, sound
    click = "0.25*sin(2*PI*%%d*t)*lt(mod(t-%%s,%d),0.05)" % EVERY
    tmp = video + ".tmp"
    _ffmpeg(["-f", "lavfi", "-i", "color=c=black:s=640x360:r=25:d=%d" % CLIP,
             "-f", "lavfi", "-i", "aevalsrc='%s':s=48000:d=%d" % (click % (LOW, "0"), CLIP),
             "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", RATE, "-shortest", "-movflags", "+faststart", "-f", "mp4", tmp], False)
    os.replace(tmp, video)
    tmp = sound + ".tmp"
    _ffmpeg(["-f", "lavfi", "-i", "aevalsrc='%s':s=48000:d=%d" % (click % (HIGH, EVERY / 2), CLIP), "-ac", "2",
             "-c:a", "aac", "-b:a", RATE, "-movflags", "+faststart", "-f", "mp4", tmp], False)
    os.replace(tmp, sound)
    return video, sound


def tuning(data, gentle=False):
    """(the clip for the TV, its sound for the speaker), made once. Every scene's hit is on an odd second, exactly."""
    video, sound = os.path.join(data, "converted", TUNE + ".mp4"), path_for(data, TUNE)
    if os.path.isfile(video) and fresh(data, TUNE, video):
        return video, sound
    scene = "mod(floor(t/8),4)"
    m, u = "mod(t+1,2)", "(mod(t,2)-1)"  # m: seconds since the last hit; u: -1..1, 0 at a hit
    noise = "(random(0)*2-1)"
    hits = ["0.6*%s*exp(-40*%s)+0.7*sin(2*PI*150*t)*exp(-25*%s)" % (noise, m, m),  # a ball on a wall: a clack
            "0.9*sin(2*PI*80*t)*exp(-15*%s)+0.3*%s*exp(-60*%s)" % (m, noise, m),  # a block on the floor: a thud
            "0.8*%s*exp(-50*%s)" % (noise, m),  # two bars: a clap
            "0.5*sin(2*PI*1800*t)*exp(-10*%s)+0.3*sin(2*PI*3600*t)*exp(-14*%s)" % (m, m)]  # a bar on a line: a ding
    audio = "aevalsrc='lt(%s,0.4)*(%s)':s=48000:d=%d" % (m, "+".join("eq(%s,%d)*(%s)" % (scene, i, h) for i, h in enumerate(hits)), TUNE_CLIP)
    on = lambda i: "enable='eq(%s,%d)'" % (scene, i)
    picture = ("[0]drawbox=x=580:y=0:w=24:h=360:color=gray:t=fill:%s,drawbox=x=0:y=300:w=640:h=16:color=gray:t=fill:%s,"
               "drawbox=x=200:y=200:w=240:h=6:color=gray:t=fill:%s[bg];[1]split[b1][b2];[2]split[c1][c2];"
               "[bg][b1]overlay=x='540-abs%s*480':y=160:eval=frame:%s[a];"
               "[a][b2]overlay=x=300:y='260-%s*%s*240':eval=frame:%s[b];"
               "[b][c1]overlay=x='300-abs%s*260':y=120:eval=frame:%s[c];"
               "[c][c2]overlay=x='320+abs%s*260':y=120:eval=frame:%s[d];"
               "[d][3]overlay=x=260:y='180-abs%s*180':eval=frame:%s,"
               "drawbox=x=0:y=0:w=640:h=360:color=white:t=fill:enable='lt(%s,0.035)'[v]"
               % (on(0), on(1), on(3), u, on(0), u, u, on(1), u, on(2), u, on(2), u, on(3), m))
    tmp = "%s.%d.tmp" % (video, os.getpid())  # (the converter makes it ahead; the cast agent, if asked before that's done)
    _ffmpeg(["-f", "lavfi", "-i", "color=c=black:s=640x360:r=50:d=%d" % TUNE_CLIP, "-f", "lavfi", "-i", "color=c=white:s=40x40:r=50",
             "-f", "lavfi", "-i", "color=c=white:s=20x120:r=50", "-f", "lavfi", "-i", "color=c=white:s=120x20:r=50", "-f", "lavfi", "-i", audio,
             "-filter_complex", picture, "-map", "[v]", "-map", "4", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", RATE, "-shortest", "-movflags", "+faststart", "-f", "mp4", tmp], gentle)
    os.replace(tmp, video)
    tmp = "%s.%d.tmp" % (sound, os.getpid())
    _ffmpeg(["-f", "lavfi", "-i", audio, "-ac", "2", "-c:a", "aac", "-b:a", RATE, "-movflags", "+faststart", "-f", "mp4", tmp], gentle)
    os.replace(tmp, sound)
    return video, sound


_failed = set()  # files whose sound couldn't be made: not tried again until the next start
_tidied = False


def tidy(data):
    """Half-made sound files of a process that is gone (stopped while making one) are thrown away."""
    folder = os.path.join(data, "converted")
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        parts = name.split(".")
        if len(parts) > 3 and parts[-1] == "tmp" and parts[-3] in ("m4a", "mp4") and parts[-2].isdigit():
            try:
                os.kill(int(parts[-2]), 0)
                continue  # still at it
            except PermissionError:
                continue
            except OSError:
                pass
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass


def backfill(data):
    """One sound file that is missing for a video on the server, made gently; False when there is none to make."""
    global _tidied
    if not _tidied:
        _tidied = True
        tidy(data)
    if not wanted():
        return False
    if TUNE not in _failed and not fresh(data, TUNE, os.path.join(data, "converted", TUNE + ".mp4")):  # (for tuning the delay)
        try:
            tuning(data, gentle=True)
            return True
        except OSError as e:
            print("tuning clip: %s" % e, file=sys.stderr, flush=True)
            _failed.add(TUNE)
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
