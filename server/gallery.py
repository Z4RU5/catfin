"""The pictures on a title's own page, beside its poster and background: meta/<item>/web-N.jpg, more backgrounds from the
internet (catfin_meta.py, series only), and meta/<item>/frame-N.jpg, frames from the video itself. A film needs no copy on
the server for them: the drive agent takes them from the drive while it is plugged in and has nothing to copy, and
catfin_meta.py from the server's own files while the drive is away.
"""
import os
import shutil
import subprocess
import tempfile

import db

WIDTH = 1280
MOST = 8                 # pictures of each kind
TRIES = 16               # frames taken; the ones with the most to see are kept
FIRST, LAST = 0.08, 0.6  # where in a video they come from: past the opening, and nothing of the ending


def shot(path, at, out, width, stereo=None):
    """One frame of a video as a JPEG (one eye of a 3D one). True when it worked."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return False
    tmp = out + ".tmp.jpg"
    vf = []
    if stereo and stereo.startswith("sbs"):
        vf.append("crop=iw/2:ih:0:0")
        if stereo == "sbs-half":
            vf.append("scale=iw*2:ih")  # half side by side is squeezed: one eye back to its shape
    vf.append("scale='min(%d,iw)':-2" % width)
    try:
        r = subprocess.run([exe, "-hide_banner", "-v", "error", "-y", "-ss", "%.1f" % at, "-i", path, "-frames:v", "1",
                            "-vf", ",".join(vf), "-q:v", "4", tmp], stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
        if r.returncode != 0 or not os.path.exists(tmp):
            return False
        os.replace(tmp, out)
        return True
    except subprocess.TimeoutExpired:
        return False
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def addresses(iid):
    p = db.row("SELECT web, frames FROM pictures WHERE item_id=?", (iid,)) or {}
    return ["/art/%s/%s-%d.jpg" % (iid, kind, n) for kind, count in (("web", p.get("web")), ("frame", p.get("frames")))
            for n in range(1, (count or 0) + 1)]


def note(iid, kind, count):
    """`kind`: web or frames. The time is kept also when there were none, so they aren't looked for at every run."""
    db.run("""INSERT INTO pictures (item_id, {0}, {0}_at) VALUES (?,?,?)
              ON CONFLICT(item_id) DO UPDATE SET {0}=excluded.{0}, {0}_at=excluded.{0}_at""".format(kind), (iid, count, db.now()))


def _files(it, on_drive):
    """The videos of a film or a series, in order: {season, stereo, path, duration}."""
    which = "i.id=?" if it["kind"] == "film" else "i.parent_id=?"
    if on_drive:
        return db.rows("""SELECT i.season, i.stereo, d.rel_path AS path, d.duration FROM drive_files d JOIN items i ON i.id=d.item_id
                          WHERE d.role='video' AND d.present=1 AND d.duration>0 AND """ + which +
                       " ORDER BY i.season, i.episode, d.size DESC", (it["id"],))
    return db.rows("""SELECT i.season, i.stereo, f.play_path AS path, f.duration FROM files f JOIN items i ON i.id=f.item_id
                      WHERE f.role='video' AND f.status IN ('ok','converted') AND f.duration>0 AND """ + which +
                   " ORDER BY i.season, i.episode, f.size DESC", (it["id"],))


def spots(files):
    """[(file, second)]: TRIES places spread over a film, or over the first season there is (later ones give things away)."""
    files = files[:1] if files[0]["season"] is None else [f for f in files if f["season"] == files[0]["season"]]
    out = []
    for n in range(TRIES):
        i, rest = divmod(n * len(files), TRIES)  # which file, and how far into it (between FIRST and LAST)
        out.append((files[i], files[i]["duration"] * (FIRST + (LAST - FIRST) * rest / TRIES)))
    return out


def take(folder, files, root, tick=lambda: None, stop=lambda: False):
    """Makes frame-1.jpg ... in `folder`. How many, or None when `stop` said that something else comes first."""
    os.makedirs(folder, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        got = []
        for n, (f, at) in enumerate(spots(files)):
            if stop():
                return None
            tick()
            out = os.path.join(tmp, "%d.jpg" % n)
            if shot(os.path.join(root, *f["path"].split("/")), at, out, WIDTH, f["stereo"]):
                got.append((os.path.getsize(out), n, out))  # (a dark or empty frame makes a small file)
        best = sorted(sorted(got, reverse=True)[:MOST], key=lambda g: g[1])
        for i, (_, _, out) in enumerate(best, 1):
            os.replace(out, os.path.join(folder, "frame-%d.jpg" % i))
    return len(best)


def frames_one(data, root, on_drive, tick=lambda: None, stop=lambda: False):
    """The frames of one film or series that has none yet, from the drive or from
    the server's files, under `root`. False when there is nothing (more) to do now."""
    for it in db.rows("""SELECT i.id, i.kind FROM items i LEFT JOIN pictures p ON p.item_id=i.id WHERE p.frames_at IS NULL
                         AND i.kind IN ('film','show') ORDER BY i.added_at DESC"""):
        files = _files(it, on_drive)
        if not files:
            continue
        n = take(os.path.join(data, "meta", it["id"]), files, root, tick, stop)
        if n is None:
            return False
        if n < TRIES // 2 and not os.path.exists(os.path.join(root, *files[0]["path"].split("/"))):
            raise OSError("the drive went away")  # (they are taken again at the next plug-in)
        note(it["id"], "frames", n)
        return True
    return False
