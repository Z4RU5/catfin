"""Scanning the library folder into the database. Items are keyed by what they are (show + season + episode, film +
year), not by path, so renaming or converting a file keeps its position, tick and rating."""
import json
import os
import threading

import convert
import db
import names
import probe
import segments

_scan_lock = threading.Lock()


def item_id(key):
    return db.hid(key)


def _upsert_item(kind, key, title, parent_id=None, season=None, episode=None, episode_title=None, year=None, stereo=None):
    iid = item_id(key)
    sort = names.norm(title)
    for art in ("the ", "a ", "an "):
        if sort.startswith(art):
            sort = sort[len(art):]
            break
    if season is not None:
        sort = "%s %03d %04d" % (sort, season, episode or 0)
    db.run("""INSERT INTO items (id, kind, parent_id, key, title, sort_title, season, episode, episode_title, year, stereo, added_at, missing)
              VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)
              ON CONFLICT(id) DO UPDATE SET title=excluded.title, sort_title=excluded.sort_title, parent_id=excluded.parent_id,
                season=excluded.season, episode=excluded.episode,
                episode_title=COALESCE(excluded.episode_title, items.episode_title), year=COALESCE(excluded.year, items.year),
                stereo=COALESCE(excluded.stereo, items.stereo),
                added_at=CASE WHEN items.missing=1 THEN excluded.added_at ELSE items.added_at END, missing=0""",
           (iid, kind, parent_id, key, title, sort, season, episode, episode_title, year, stereo, db.now()))
    return iid


def _film_key(title, year):
    """A film's key. One release names the year and another leaves it out: the film known under the other key is still
    the same one, with its place, tick and rating, so its key is used when there is no doubt which film is meant."""
    top = "film:%s|" % names.norm(title)
    key = top + str(year or "")
    if db.row("SELECT 1 FROM items WHERE key=?", (key,)):
        return key
    known = db.rows("SELECT key, year, missing, meta_json FROM items WHERE kind='film' AND substr(key, 1, ?)=?", (len(top), top))
    if not year:  # the only film of that name
        return known[0]["key"] if len(known) == 1 else key
    for k in known:
        if k["key"] == top:  # known without a year: the film database's year decides; without one, only a film that is gone
            found = k["year"] or json.loads(k["meta_json"] or "{}").get("year")
            if abs(found - year) <= 1 if found else k["missing"]:
                return top
    return key


def item_for(info):
    if info["kind"] == "film":
        return _upsert_item("film", _film_key(info["title"], info["year"]), info["title"],
                            year=info["year"], stereo=info["stereo"])
    show = _upsert_item("show", "show:" + names.norm(info["show"]), info["show"])
    key = "ep:%s|s%02de%03d" % (names.norm(info["show"]), info["season"], info["episode"])
    title = "%s S%d E%d" % (info["show"], info["season"], info["episode"])
    return _upsert_item("episode", key, title, parent_id=show, season=info["season"], episode=info["episode"],
                        episode_title=info["episode_title"])


def scan(data, do_probe=True):
    """Walks data/library and brings the database up to date. Returns counts."""
    with _scan_lock:
        result = _scan(data, do_probe)
    convert.wake()  # anything new to convert or to pull subtitles from
    return result


def _scan(data, do_probe):
    lib = os.path.join(data, "library")
    os.makedirs(lib, exist_ok=True)
    seen, videos, subs, added = set(), {}, [], 0
    for root, dirs, files in os.walk(lib):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            full = os.path.join(root, name)
            rel = os.path.relpath(full, lib).replace(os.sep, "/")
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
            iid = item_for(info)
            fid = db.hid(rel)
            seen.add(fid)
            old = db.row("SELECT size, mtime, status FROM files WHERE id=?", (fid,))
            if old and old["size"] == st.st_size and abs((old["mtime"] or 0) - st.st_mtime) < 1:
                db.run("UPDATE files SET item_id=? WHERE id=?", (iid, fid))
            else:
                added += 1
                stale = os.path.join(data, "converted", fid + ".mp4")  # made from the file before it changed
                if old and os.path.exists(stale):  # (a new file's one was made while it was copied: catfin_drive.Tee)
                    os.remove(stale)
                db.run("""INSERT INTO files (id, item_id, rel_path, role, size, mtime, status, play_path)
                          VALUES (?,?,?,?,?,?,'new',?)
                          ON CONFLICT(id) DO UPDATE SET item_id=excluded.item_id, size=excluded.size, mtime=excluded.mtime,
                            status='new', play_path=excluded.play_path, error=NULL, progress=NULL""",
                       (fid, iid, rel, "video", st.st_size, st.st_mtime, "library/" + rel))
            videos[os.path.splitext(rel)[0].lower()] = (iid, fid)
    # subtitle files beside a video with the same stem ("Name.mkv" + "Name.srt" / "Name.en.srt")
    for rel in subs:
        base = os.path.splitext(rel)[0]
        stem2 = os.path.splitext(base)[0]
        owner = videos.get(base.lower()) or videos.get(stem2.lower())
        if not owner:
            continue
        fid = db.hid(rel)
        seen.add(fid)
        full = os.path.join(lib, rel)
        st = os.stat(full)
        db.run("""INSERT INTO files (id, item_id, rel_path, role, size, mtime, status, play_path) VALUES (?,?,?,?,?,?,'sub',?)
                  ON CONFLICT(id) DO UPDATE SET item_id=excluded.item_id, size=excluded.size, mtime=excluded.mtime""",
               (fid, owner[0], rel, "subtitle", st.st_size, st.st_mtime, "library/" + rel))
    # what's gone from the server: its file rows go (the item stays while the drive still has it)
    gone = [r["id"] for r in db.rows("SELECT id FROM files WHERE role<>'audio'") if r["id"] not in seen]
    for fid in gone:
        db.run("DELETE FROM files WHERE id=?", (fid,))
    update_missing()
    probed = probe_new(data) if do_probe else 0
    db.set_meta("last_scan", db.now())
    request_meta(data)
    return {"files": len(seen), "new_or_changed": added, "removed": len(gone), "probed": probed}


def request_meta(data):
    """Leaves data/requests/meta when a show or film has no pictures and ratings yet, or an episode on the server has
    not had its intro looked for: catfin-meta.path sees it and starts catfin-meta.service, the one part of Catfin that
    may go to the internet."""
    if db.row("SELECT 1 FROM items WHERE kind IN ('show','film') AND missing=0 AND meta_json IS NULL") or segments.wanted():
        d = os.path.join(data, "requests")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "meta"), "w", encoding="utf-8") as f:
            f.write("new titles\n")


def update_missing():
    """An item is missing when it is neither on the server nor on the drive's last list. State and ratings stay; state.py
    still shows it when some of it was watched."""
    db.run("""UPDATE items SET missing = CASE WHEN EXISTS (SELECT 1 FROM files f WHERE f.item_id=items.id AND f.role='video')
              OR EXISTS (SELECT 1 FROM drive_files d WHERE d.item_id=items.id AND d.role='video' AND d.present=1)
              THEN 0 ELSE 1 END WHERE kind IN ('episode','film')""")
    db.run("""UPDATE items SET missing = CASE WHEN EXISTS (SELECT 1 FROM items e WHERE e.parent_id=items.id AND e.missing=0)
              THEN 0 ELSE 1 END WHERE kind='show'""")


def probe_new(data):
    probe.set_prefer(db.get_meta("pref_audio") or "eng")  # which soundtrack to keep: Settings ▸ Sound
    n = 0
    for f in db.rows("SELECT id, rel_path, item_id FROM files WHERE role='video' AND status='new'"):
        full = os.path.join(data, "library", f["rel_path"])
        try:
            s = probe.summarize(probe.ffprobe(full), os.path.splitext(full)[1].lower())
        except (OSError, ValueError) as e:
            db.run("UPDATE files SET status='failed', error=?, probed_at=? WHERE id=?", (str(e)[:300], db.now(), f["id"]))
            continue
        # a converted copy made earlier for this exact file is reused
        conv = os.path.join(data, "converted", f["id"] + ".mp4")
        play, status = "library/" + f["rel_path"], s["status"]
        if status == "needs_convert" and os.path.isfile(conv):
            play, status = "converted/%s.mp4" % f["id"], "converted"
        db.run("""UPDATE files SET container=?, vcodec=?, acodec=?, width=?, height=?, duration=?, probe_json=?, status=?,
                  mime=?, play_path=?, probed_at=?, error=NULL WHERE id=?""",
               (s["container"], s["vcodec"], s["acodec"], s["width"], s["height"], s["duration"], s["probe_json"], status,
                s["mime"] if status != "converted" else "video/mp4", play, db.now(), f["id"]))
        convert.repick(where="id=?", args=(f["id"],))  # the show's own soundtrack choice, if it has one
        # a "3D" film without half/full in its name: the picture's shape tells (full side by side is about 32:9)
        if s["width"] and s["height"]:
            full_sbs = s["width"] / s["height"] >= 3
            db.run("UPDATE items SET stereo=? WHERE id=? AND stereo='sbs'", ("sbs-full" if full_sbs else "sbs-half", f["item_id"]))
        n += 1
    return n


def scan_in_background(data):
    if _scan_lock.locked():
        return False
    def go():
        try:
            scan(data)
        finally:
            db.close()  # the thread ends here

    threading.Thread(target=go, daemon=True, name="scan").start()
    return True
