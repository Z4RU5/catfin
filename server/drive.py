"""The drive as the shelf: its remembered list, the queue of what the owner picked, and taking things off the server
again.

The drive agent (catfin_drive.py) reads the drive and copies; the server (catfin.py) queues, cancels and removes.
Both meet in the database: drive_files (what the drive had at its last plug-in) and wanted (the picks).
"""
import os
import shutil

import db
import library
import names
import probe

HEARTBEAT_OK = 15  # seconds: the agent writes one every few; older than this = the drive is not connected


# ---------- the drive's list (agent side)
def catalogue(src):
    """Lists the drive's media folder into drive_files and the items. Only a complete listing marks what is gone."""
    seen, videos, subs = set(), {}, []
    now = db.now()
    for root, dirs, files in os.walk(src, onerror=_raise):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ("$RECYCLE.BIN", "System Volume Information"))
        for name in sorted(files):
            full = os.path.join(root, name)
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            ext = os.path.splitext(name)[1].lower()
            if names.skipped(rel):
                continue
            if ext in names.SUBS:
                subs.append(rel)
                continue
            info = names.classify(rel)
            if not info:
                continue
            st = os.stat(full)
            iid = library.item_for(info)
            _upsert(rel, iid, "video", st, now)
            seen.add(rel)
            videos[os.path.splitext(rel)[0].lower()] = iid
    for rel in subs:
        base = os.path.splitext(rel)[0]
        iid = videos.get(base.lower()) or videos.get(os.path.splitext(base)[0].lower())
        if iid:
            _upsert(rel, iid, "subtitle", os.stat(os.path.join(src, *rel.split("/"))), now)
            seen.add(rel)
    db.run("UPDATE drive_files SET present=0 WHERE seen_at < ?", (now,))
    library.update_missing()
    db.set_meta("drive_listed", now)
    return len(seen)


def _raise(e):
    raise e  # a folder that can't be read: the listing is incomplete, so nothing is marked as gone


def _upsert(rel, iid, role, st, now):
    old = db.row("SELECT size, mtime FROM drive_files WHERE rel_path=?", (rel,))
    changed = not old or old["size"] != st.st_size or abs((old["mtime"] or 0) - st.st_mtime) > 1
    db.run("""INSERT INTO drive_files (rel_path, item_id, role, size, mtime, present, seen_at) VALUES (?,?,?,?,?,1,?)
              ON CONFLICT(rel_path) DO UPDATE SET item_id=excluded.item_id, role=excluded.role, size=excluded.size,
                mtime=excluded.mtime, present=1, seen_at=excluded.seen_at""" +
           (", probed_at=NULL, duration=NULL, vcodec=NULL, acodec=NULL, container=NULL, error=NULL" if changed else ""),
           (rel, iid, role, st.st_size, st.st_mtime, now))


def probe_one(src):
    """Probes one drive video not probed yet (length and codecs for the app). False when there is none left."""
    f = db.row("SELECT rel_path FROM drive_files WHERE role='video' AND present=1 AND probed_at IS NULL ORDER BY rel_path LIMIT 1")
    if not f:
        return False
    full = os.path.join(src, *f["rel_path"].split("/"))
    try:
        s = probe.summarize(probe.ffprobe(full), os.path.splitext(full)[1].lower())
        db.run("UPDATE drive_files SET duration=?, vcodec=?, acodec=?, container=?, probed_at=?, error=NULL WHERE rel_path=?",
               (s["duration"], s["vcodec"], s["acodec"], s["container"], db.now(), f["rel_path"]))
    except (OSError, ValueError) as e:
        if not os.path.exists(full):
            raise OSError("the drive went away") from e
        db.run("UPDATE drive_files SET probed_at=?, error=? WHERE rel_path=?", (db.now(), str(e)[:300], f["rel_path"]))
    return True


# ---------- picks (server side)
def _items(iid, season=None):
    """The episode and film ids a pick stands for: a film, an episode, a show, or one season of a show."""
    it = db.row("SELECT id, kind FROM items WHERE id=?", (iid,))
    if not it:
        raise KeyError(iid)
    if it["kind"] != "show":
        return [iid]
    sql, args = "SELECT id FROM items WHERE parent_id=? AND kind='episode'", [iid]
    if season is not None:
        sql += " AND season=?"
        args.append(int(season))
    return [r["id"] for r in db.rows(sql, args)]


def on_server(iid):
    return db.row("SELECT 1 FROM files WHERE item_id=? AND role='video'", (iid,)) is not None


def get(iid, season=None):
    """Queues the drive's files of a pick that the server doesn't have yet. Returns {queued, bytes}."""
    n, size = 0, 0
    for i in _items(iid, season):
        if on_server(i):
            continue
        at = db.now()  # (one time for its files: the drive agent then takes the subtitles before the video)
        for f in db.rows("SELECT rel_path, size FROM drive_files WHERE item_id=? AND present=1 ORDER BY role DESC, rel_path", (i,)):
            w = db.row("SELECT status FROM wanted WHERE rel_path=?", (f["rel_path"],))
            if w and w["status"] in ("queued", "copying"):
                continue
            db.run("""INSERT INTO wanted (rel_path, item_id, size, status, bytes_done, requested_at, updated_at)
                      VALUES (?,?,?,'queued',0,?,?) ON CONFLICT(rel_path) DO UPDATE SET status='queued', message=NULL,
                      size=excluded.size, requested_at=excluded.requested_at, updated_at=excluded.updated_at""",
                   (f["rel_path"], i, f["size"], at, at))
            n += 1
            size += f["size"] or 0
    return {"queued": n, "bytes": size}


def cancel(iid, season=None):
    """Drops a pick from the queue; a file being copied stops at its next piece (the agent sees 'cancelled')."""
    ids = _items(iid, season)
    marks = ",".join("?" * len(ids)) or "''"
    db.run("DELETE FROM wanted WHERE status IN ('queued','failed') AND item_id IN (%s)" % marks, ids)
    db.run("UPDATE wanted SET status='cancelled', updated_at=? WHERE status='copying' AND item_id IN (%s)" % marks, [db.now()] + ids)
    return {"ok": True}


def remove(data, iid, season=None):
    """Takes the server's copy away, for items the drive still has (so a tap never loses anything). {removed, kept, bytes}"""
    removed, kept, freed = 0, 0, 0
    lib, conv = os.path.join(data, "library"), os.path.join(data, "converted")
    for i in _items(iid, season):
        if not on_server(i):
            continue
        if not db.row("SELECT 1 FROM drive_files WHERE item_id=? AND role='video' AND present=1", (i,)):
            kept += 1
            continue
        for f in db.rows("SELECT id, rel_path FROM files WHERE item_id=?", (i,)):
            paths = [os.path.join(lib, *f["rel_path"].split("/"))]
            if os.path.isdir(conv):
                paths += [os.path.join(conv, n) for n in os.listdir(conv) if n.startswith(f["id"] + ".")]
            for p in paths:
                try:
                    freed += os.path.getsize(p)
                    os.remove(p)
                except FileNotFoundError:
                    pass
            _prune(os.path.dirname(paths[0]), lib)
            db.run("DELETE FROM files WHERE id=?", (f["id"],))
        db.run("DELETE FROM wanted WHERE item_id=?", (i,))
        removed += 1
    library.update_missing()
    return {"removed": removed, "kept": kept, "bytes": freed}


def _prune(folder, top):
    """Removes folders left empty, up to (not including) the library folder."""
    top = os.path.realpath(top)
    folder = os.path.realpath(folder)
    while folder != top and folder.startswith(top + os.sep):
        try:
            os.rmdir(folder)
        except OSError:
            return
        folder = os.path.dirname(folder)


# ---------- what the app shows
def where(iid):
    """server, copying, queued, failed, drive or gone: where an episode or film can be had from."""
    if on_server(iid):
        return "server"
    w = db.row("""SELECT status FROM wanted w JOIN drive_files d USING (rel_path)
                  WHERE w.item_id=? AND d.role='video' ORDER BY w.requested_at DESC LIMIT 1""", (iid,))
    if w and w["status"] in ("copying", "queued", "failed"):
        return w["status"]
    if db.row("SELECT 1 FROM drive_files WHERE item_id=? AND role='video' AND present=1", (iid,)):
        return "drive"
    return "gone"


def copy_progress(iid):
    w = db.row("""SELECT w.bytes_done, w.size, w.message FROM wanted w JOIN drive_files d USING (rel_path)
                  WHERE w.item_id=? AND d.role='video' ORDER BY w.requested_at DESC LIMIT 1""", (iid,))
    return w


def connected():
    beat = db.get_meta("drive_heartbeat")
    return bool(beat) and db.now() - float(beat) < HEARTBEAT_OK


def rate():
    """Bytes a second the last copies from the drive managed, for "ready in about 5 min" (a USB disk's usual, until known)."""
    return float(db.get_meta("drive_rate") or 0) or 20e6


def status():
    queue = db.rows("""SELECT w.rel_path, w.item_id, w.size, w.status, w.bytes_done, w.message, i.title
                       FROM wanted w LEFT JOIN items i ON i.id=w.item_id
                       WHERE w.status IN ('queued','copying','failed') ORDER BY w.status='copying' DESC, w.requested_at, w.rel_path""")
    counts = db.row("""SELECT COUNT(*) n, COALESCE(SUM(size),0) bytes FROM drive_files WHERE present=1 AND role='video'""")
    seen = db.get_meta("drive_seen")
    return {"connected": connected(), "last_seen": float(seen) if seen else None, "files": counts["n"],
            "bytes": counts["bytes"], "queue": queue, "speed_bps": float(db.get_meta("drive_speed") or 0) or None,
            "message": db.get_meta("drive_message") or None}


def server_bytes():
    return (db.row("SELECT COALESCE(SUM(size),0) n FROM files WHERE role<>'audio'") or {"n": 0})["n"]


def free_bytes(data):
    return shutil.disk_usage(data).free
