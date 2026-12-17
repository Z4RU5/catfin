"""Audiobooks: their own folder (data/books), beside the videos and never mixed with them.

  <anything>/Title.m4b          a book of its own, chapters and all (a folder may hold a whole series)
  <anything>/Title/01.mp3 ...   several sound files in one folder are one book: joined once into one .m4b, a chapter each
  .../Title/CD1/01.mp3 ...      the same, over folders called CD1, Disc 2, Part 3

Title, author, narrator, chapters and cover come from the file; what it lacks (chapter names, the series, a
description) catfin_meta.py looks up. A book is an item (kind 'book') with one file (role 'audio'), so the place,
the tick and the stars work as they do for a film; bookmarks and the time listened are in tables of their own.
"""
import colorsys
import json
import os
import re
import subprocess
import sys
import threading

import db
import probe
import state

AUDIO = {".m4b", ".m4a", ".mp3", ".ogg", ".opus", ".flac", ".aac", ".wma"}
PICTURES = {".jpg", ".jpeg", ".png", ".webp"}
PART_DIR = re.compile(r"(?i)^(?:cd|disc|disk|part)[\s._\-]*\d+$")
COVER_WIDTH = 1000
_lock = threading.Lock()


# ---------- names
def clean(title):
    """('Stone Harbour', 2) from 'Stone Harbour, Book 2 (Unabridged)': the title alone, and its number if it says one."""
    t = re.sub(r"\s*[\(\[][^\)\]]*(?:[\)\]]|$)", "", title or "")          # (Unabridged), [MP3], also cut off half-way
    t = re.sub(r"(?i)\s*[-:,]?\s*\b(?:un)?abridged\b", "", t)
    n = None
    m = re.search(r"(?i)[\s,:\-]+(?:book|vol(?:ume)?\.?|part|#)\s*(\d{1,3}(?:\.\d)?)\s*$", t)
    if m:
        n, t = float(m.group(1)), t[:m.start()]
    return re.sub(r"\s+", " ", t).strip(" -–,:") or (title or "").strip(), n


def from_name(rel):
    """Title, author and number from a file or folder name: '03 - Ann Author - Stone Harbour'."""
    base = rel.rsplit("/", 1)[-1]
    stem, ext = os.path.splitext(base)
    s = re.sub(r"_+", " ", stem if ext.lower() in AUDIO else base).strip()
    m = re.match(r"^(\d{1,3})(?:\s*[.\-–]\s*|\s+)(?=\D)", s)
    s, n = (s[m.end():], float(m.group(1))) if m else (s, None)
    author, sep, rest = s.partition(" - ")
    title, n2 = clean(rest if sep else s)
    return {"title": title, "author": author.strip() if sep else None, "n": n2 if n2 is not None else n}


_NUMBERED = re.compile(r"(?i)^(?:chapter\s+)?(\d{1,3})\s*(?:[:.\-–]\s*(.*))?$")


def chapter_name(raw, i):
    """(number, title) as the app shows them: '7: The Lamp' is 7 and 'The Lamp', '007' is 7 and no title."""
    raw = (raw or "").strip()
    m = _NUMBERED.match(raw)
    if m:
        return int(m.group(1)), (m.group(2) or "").strip()
    return (None, raw) if raw else (i + 1, "")


def _key(s):
    """Lower case, letters and digits of any alphabet, single spaces."""
    return " ".join(re.sub(r"[\W_]+", " ", (s or "").lower()).split())


# ---------- the folder
def _natural(s):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", s)]


def find(base):
    """The books in a folder: [{rel, parts: [paths under base, in order]}]."""
    out, folders = [], {}
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        rel = os.path.relpath(root, base).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext not in AUDIO or name.startswith("."):
                continue
            if ext == ".m4b" or not rel:
                out.append({"rel": rel + name, "parts": [rel + name]})
                continue
            folder = rel[:-1]
            while PART_DIR.match(folder.rsplit("/", 1)[-1]) and "/" in folder:
                folder = folder.rsplit("/", 1)[0]
            folders.setdefault(folder, []).append(rel + name)
    for folder, parts in folders.items():
        parts.sort(key=_natural)
        out.append({"rel": parts[0] if len(parts) == 1 else folder, "parts": parts})
    return sorted(out, key=lambda b: _natural(b["rel"]))


def scan(data):
    """Brings the database up to date with data/books, then reads (and if need be joins) what is new."""
    with _lock:
        base = os.path.join(data, "books")
        os.makedirs(base, exist_ok=True)
        seen, keys = set(), set()
        for b in find(base):
            stats = [os.stat(os.path.join(base, *p.split("/"))) for p in b["parts"]]
            size, mtime = sum(s.st_size for s in stats), max(s.st_mtime for s in stats)
            rel = "books/" + b["rel"]
            fid = db.hid(rel)
            seen.add(fid)
            info = from_name(b["rel"])
            key = "book:" + _key(b["rel"].rsplit("/", 1)[-1])  # by name, not by path: a book that moves keeps its place
            if key in keys:
                key = "book:" + _key(b["rel"])
            keys.add(key)
            iid = db.hid(key)
            db.run("""INSERT INTO items (id, kind, key, title, sort_title, episode, added_at, missing) VALUES (?,'book',?,?,?,?,?,0)
                      ON CONFLICT(id) DO UPDATE SET missing=0""",
                   (iid, key, info["title"], _key(info["title"]), info["n"], db.now()))
            old = db.row("SELECT size, mtime FROM files WHERE id=?", (fid,))
            if old and old["size"] == size and abs((old["mtime"] or 0) - mtime) < 1:
                db.run("UPDATE files SET item_id=? WHERE id=?", (iid, fid))
                continue
            _drop(os.path.join(data, "converted", fid + ".m4b"))
            db.run("""INSERT INTO files (id, item_id, rel_path, role, size, mtime, status, play_path, probe_json)
                      VALUES (?,?,?,'audio',?,?,'new',?,?)
                      ON CONFLICT(id) DO UPDATE SET item_id=excluded.item_id, size=excluded.size, mtime=excluded.mtime,
                        status='new', play_path=excluded.play_path, probe_json=excluded.probe_json, error=NULL, progress=NULL""",
                   (fid, iid, rel, size, mtime, "books/" + b["parts"][0], json.dumps({"parts": b["parts"]})))
        for f in db.rows("SELECT id FROM files WHERE role='audio'"):
            if f["id"] not in seen:
                db.run("DELETE FROM files WHERE id=?", (f["id"],))
                _drop(os.path.join(data, "converted", f["id"] + ".m4b"))
        db.run("""UPDATE items SET missing = CASE WHEN EXISTS (SELECT 1 FROM files f WHERE f.item_id=items.id) THEN 0 ELSE 1 END
                  WHERE kind='book'""")
        for f in db.rows("SELECT * FROM files WHERE role='audio' AND status IN ('new','converting') ORDER BY rel_path"):
            try:
                prepare(data, f)
            except Exception as e:  # noqa: BLE001 - one broken book must not stop the others
                db.run("UPDATE files SET status='failed', error=?, probed_at=? WHERE id=?", (str(e)[:300], db.now(), f["id"]))
    if db.row("SELECT 1 FROM items WHERE kind='book' AND missing=0 AND meta_json NOT LIKE '%\"looked\"%'"):
        os.makedirs(os.path.join(data, "requests"), exist_ok=True)
        with open(os.path.join(data, "requests", "meta"), "w", encoding="utf-8") as fh:
            fh.write("new books\n")


def scan_in_background(data):
    def go():
        try:
            scan(data)
        except Exception as e:  # noqa: BLE001
            print("books: %s" % e, file=sys.stderr, flush=True)
        finally:
            db.close()  # the thread ends here

    threading.Thread(target=go, daemon=True, name="books").start()


def _drop(path):
    if os.path.exists(path):
        os.remove(path)


# ---------- what is inside
def read(path):
    """Length, sound, tags and chapters of one sound file, and whether it carries a picture."""
    d = probe.ffprobe(path, chapters=True)
    audio = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not audio:
        raise ValueError("no sound in this file")
    tags = {k.lower(): v for k, v in {**(audio.get("tags") or {}), **(d.get("format", {}).get("tags") or {})}.items()}
    return {"duration": float(d.get("format", {}).get("duration") or audio.get("duration") or 0), "codec": audio.get("codec_name"),
            "channels": int(audio.get("channels") or 1), "tags": tags,
            "picture": any(s.get("codec_type") == "video" for s in d.get("streams", [])),
            "chapters": [{"start": round(float(c["start_time"]), 3), "title": (c.get("tags") or {}).get("title") or ""}
                         for c in d.get("chapters", [])]}


def prepare(data, f):
    base = os.path.join(data, "books")
    parts = json.loads(f["probe_json"])["parts"]
    paths = [os.path.join(base, *p.split("/")) for p in parts]
    inside = [read(p) for p in paths]
    first, tags = inside[0], inside[0]["tags"]
    if len(parts) == 1:
        chapters, duration = first["chapters"], first["duration"]
    else:
        chapters, duration = [], 0.0
        for p, x in zip(parts, inside):
            chapters.append({"start": round(duration, 3), "title": x["tags"].get("title") or from_name(p)["title"]})
            duration += x["duration"]
        if len({c["title"] for c in chapters}) == 1:  # (every file tagged with the book's own title)
            chapters = [{**c, "title": ""} for c in chapters]
    play = f["play_path"]
    if len(parts) > 1 or first["codec"] not in probe.AUDIO_OK:
        play = "converted/%s.m4b" % f["id"]
        if not os.path.isfile(os.path.join(data, *play.split("/"))):
            join(data, f["id"], paths, duration, first["channels"])
    cover = _cover(data, f["item_id"], paths[0], first["picture"], alone=len(find_siblings(base, parts)) == 0)
    _describe(f["item_id"], f["rel_path"], tags, cover, len(parts) > 1)
    mime = {".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".aac": "audio/aac"}.get(
        os.path.splitext(play)[1].lower(), "audio/mp4")
    db.run("UPDATE files SET status='ok', progress=NULL, duration=?, acodec=?, mime=?, play_path=?, probe_json=?, probed_at=?, error=NULL WHERE id=?",
           (duration, first["codec"], mime, play, json.dumps({"parts": parts, "chapters": chapters}), db.now(), f["id"]))


def find_siblings(base, parts):
    """Other books' files in the same folder (then a loose picture there is not this book's cover)."""
    folder = os.path.dirname(os.path.join(base, *parts[0].split("/")))
    mine = {p.rsplit("/", 1)[-1] for p in parts}
    return [n for n in os.listdir(folder) if os.path.splitext(n)[1].lower() in AUDIO and n not in mine]


def join(data, fid, paths, duration, channels):
    """Several files, or a sound no browser plays, into one .m4b (AAC), once, with the lowest priority."""
    out = os.path.join(data, "converted", fid + ".m4b")
    tmp, listing = out + ".part", out + ".txt"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(listing, "w", encoding="utf-8") as fh:
        for p in paths:
            fh.write("file '%s'\n" % p.replace(os.sep, "/").replace("'", "'\\''"))
    db.run("UPDATE files SET status='converting', progress=0 WHERE id=?", (fid,))
    cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", listing, "-map", "0:a:0",
           "-map_metadata", "-1", "-c:a", "aac", "-b:a", "96k" if channels > 1 else "64k", "-ac", str(min(2, channels)), "-movflags", "+faststart",
           "-progress", "pipe:1", "-f", "mp4", tmp]
    if os.name != "nt":
        cmd = ["nice", "-n", "15"] + cmd
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        said, last = [], 0.0
        for line in p.stdout:
            m = re.match(r"out_time_us=(\d+)", line)
            if m and duration:
                done = int(m.group(1)) / 1e6 / duration
                if done - last > 0.01:
                    last = done
                    db.run("UPDATE files SET progress=? WHERE id=?", (min(1, done), fid))
            elif "=" not in line:
                said.append(line.strip())
        if p.wait() != 0:
            raise ValueError("could not join it: " + " ".join(said)[-200:])
        os.replace(tmp, out)
    finally:
        _drop(tmp)
        _drop(listing)


# ---------- the cover, and the colour its pages take from it
def save_cover(data, iid, source, stream=None):
    """meta/<item>/cover.jpg from a picture (bytes or a path) or a sound file's own one. True when it worked."""
    out = os.path.join(data, "meta", iid, "cover.jpg")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp, raw = out + ".tmp.jpg", isinstance(source, bytes)
    r = subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-y", "-i", "pipe:0" if raw else source]
                       + (["-map", stream] if stream else []) +
                       ["-frames:v", "1", "-vf", "scale='min(%d,iw)':-2" % COVER_WIDTH, "-q:v", "3", tmp],
                       **({"input": source} if raw else {"stdin": subprocess.DEVNULL}), capture_output=True, timeout=60)
    ok = r.returncode == 0 and os.path.isfile(tmp)
    if ok:
        os.replace(tmp, out)
    _drop(tmp)
    return ok


def _cover(data, iid, path, embedded, alone):
    if embedded and save_cover(data, iid, path, "0:v:0"):
        return True
    if alone:
        folder = os.path.dirname(path)
        pics = sorted((n for n in os.listdir(folder) if os.path.splitext(n)[1].lower() in PICTURES),
                      key=lambda n: (not re.search(r"(?i)cover|front|folder", n), n))
        if pics:
            return save_cover(data, iid, os.path.join(folder, pics[0]))
    return False


def cover_width(data, iid):
    try:
        d = probe.ffprobe(os.path.join(data, "meta", iid, "cover.jpg"))
        return int(d["streams"][0]["width"])
    except (OSError, ValueError, KeyError, IndexError):
        return 0


def tint(data, iid):
    """A dark shade of the cover's strongest colour ('#1c2733'), for the background of the book's pages."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-i", os.path.join(data, "meta", iid, "cover.jpg"),
                        "-vf", "scale=24:24", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], capture_output=True, timeout=30)
    return shade(r.stdout) if r.returncode == 0 and r.stdout else None


def shade(rgb):
    """The same from raw pixels: hues in twelve groups, each pixel counting by how colourful it is."""
    groups = {}
    for i in range(0, len(rgb) - 2, 3):
        h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in rgb[i:i + 3]))
        w = s * (1 - abs(2 * l - 1))
        g = groups.setdefault(int(h * 12) % 12, [0.0, 0.0, 0.0])
        g[0] += w
        g[1] += w * h
        g[2] += w * s
    best = max(groups.values(), key=lambda g: g[0], default=None)
    if not best or best[0] < len(rgb) / 3 * 0.02:
        return "#17171a"  # a grey cover
    r, g, b = colorsys.hls_to_rgb(best[1] / best[0], 0.115, min(0.5, best[2] / best[0]))
    return "#%02x%02x%02x" % tuple(round(c * 255) for c in (r, g, b))


def _describe(iid, rel, tags, cover, joined):
    """What the file says about itself, kept in the item; what was looked up before stays."""
    name = from_name(rel)
    title, n = clean(tags.get("album") if joined else tags.get("title") or tags.get("album"))
    m = _meta(iid)
    year = re.search(r"\b(1[5-9]|20)\d\d\b", tags.get("date") or tags.get("year") or "")
    m["file"] = {"title": title or name["title"], "author": tags.get("album_artist") or tags.get("artist") or name["author"],
                 "narrator": tags.get("narrator") or tags.get("composer"), "n": n if n is not None else name["n"],
                 "series": tags.get("series") or tags.get("mvnm"), "year": int(year.group(0)) if year else None,
                 "asin": tags.get("asin") or tags.get("audible_asin"),
                 "summary": max(tags.get("description") or "", tags.get("synopsis") or "", tags.get("comment") or "", key=len).strip() or None}
    m["cover"] = cover
    if cover:
        m["tint"] = tint(os.path.dirname(db.PATH), iid)
    db.run("UPDATE items SET meta_json=?, title=?, sort_title=?, episode=?, year=? WHERE id=?",
           (json.dumps(m), m["file"]["title"], _key(m["file"]["title"]), m["file"]["n"], m["file"]["year"], iid))


def _meta(iid):
    try:
        return json.loads((db.row("SELECT meta_json FROM items WHERE id=?", (iid,)) or {}).get("meta_json") or "{}")
    except ValueError:
        return {}


# ---------- chapter names from elsewhere, laid over the file's own chapters
def match_chapters(own, duration, web, web_duration):
    """The file's chapters with names from another list of the same recording, or None when the two don't fit.
    The lists rarely start at the same second (a jingle cut off, the credits a chapter of their own), so the shift with
    the most chapter starts on top of each other is looked for; a chapter gets the name it overlaps most."""
    if not web:
        return None
    if len(own) < 2:  # no chapters in the file: theirs, if it is as long as theirs
        if abs(duration - web_duration) > max(10, 0.004 * web_duration):
            return None
        return [{"start": c["start"], "title": c["title"]} for c in web if c["start"] < duration]
    starts = [c["start"] for c in web]

    def hits(shift):
        return sum(any(abs(c["start"] - s - shift) < 6 for s in starts) for c in own[1:])
    shifts = {round(o["start"] - s, 1) for o in own[1:6] for s in starts[:8]}
    best = max((x for x in shifts if abs(x) < 900), key=lambda x: (hits(x), -abs(x)), default=None)
    if best is None or hits(best) < 0.7 * (len(own) - 1):
        return None
    ends = starts[1:] + [max(web_duration, starts[-1] + 1)]
    out = []
    for i, c in enumerate(own):
        a, b = c["start"] - best, (own[i + 1]["start"] if i + 1 < len(own) else duration) - best
        over = [min(b, e) - max(a, s) for s, e in zip(starts, ends)]
        j = over.index(max(over))
        out.append({"start": c["start"], "title": web[j]["title"] if over[j] > 0 else c["title"]})
    return out


# ---------- what the app shows
def _file(iid):
    return db.row("SELECT * FROM files WHERE item_id=? AND role='audio' ORDER BY status<>'ok', size DESC LIMIT 1", (iid,))


def chapters(f, m):
    own = m.get("chapters") or json.loads((f or {}).get("probe_json") or "{}").get("chapters") or []
    total = (f or {}).get("duration") or 0
    out = []
    for i, c in enumerate(own):
        n, title = chapter_name(c["title"], i)
        out.append({"n": n, "title": title, "start": c["start"], "end": own[i + 1]["start"] if i + 1 < len(own) else total})
    return out or [{"n": None, "title": "", "start": 0, "end": total}]


def brief(user, it, full=False):
    """One book for a shelf; `full` adds its description, its bookmarks and what the player needs."""
    m, f, st = _meta(it["id"]), _file(it["id"]), state.place(user, it["id"]) or {}
    own = m.get("file") or {}
    series = m.get("series") or ({"name": own["series"], "n": own.get("n")} if own.get("series") else None)
    dur = (f or {}).get("duration") or 0
    pos = st.get("position") or 0
    out = {"id": it["id"], "kind": "book", "title": m.get("name") or it["title"], "author": m.get("author") or own.get("author"),
           "narrator": m.get("narrator") or own.get("narrator"), "series": series, "year": m.get("year") or own.get("year"),
           "cover": "/art/%s/cover.jpg" % it["id"] if m.get("cover") else None, "tint": m.get("tint"),
           "duration": dur, "position": pos, "watched": bool(st.get("watched")), "updated_at": st.get("updated_at"), "device": st.get("device"),
           "started": pos > state.MIN_RESUME and pos < dur - state.BOOK_END, "added_at": it["added_at"],
           "where": "server" if f else "gone", "status": (f or {}).get("status"), "progress": (f or {}).get("progress"),
           "playable": bool(f) and f["status"] == "ok", "file_id": (f or {}).get("id"), "size": (f or {}).get("size"),
           "chapters": chapters(f, m)}
    if full:
        play = os.path.join(os.path.dirname(db.PATH), *((f or {}).get("play_path") or "-").split("/"))
        size = os.path.getsize(play) if os.path.isfile(play) else out["size"]  # (a joined book's copy has another size)
        out.update({"summary": m.get("summary") or own.get("summary"), "publisher": m.get("publisher"), "stars": m.get("stars"),
                    "votes": m.get("votes"), "rating": state.rating(user, it["id"]), "size": size,
                    "file": f and {"id": f["id"], "status": f["status"], "mime": f["mime"], "size": size, "duration": dur, "error": f["error"], "subtitles": []},
                    "bookmarks": bookmarks(user, it["id"])})
    return out


def all_books(user):
    out = [brief(user, it) for it in db.rows("SELECT * FROM items WHERE kind='book' AND missing=0 ORDER BY sort_title")]
    return [b for b in out if b["duration"] or b["status"] != "ok"]


def view(user, iid):
    it = db.row("SELECT * FROM items WHERE id=? AND kind='book'", (iid,))
    if not it:
        return None
    out = brief(user, it, full=True)
    if out["series"]:
        out["others"] = [b for b in all_books(user) if b["series"] and b["series"]["name"] == out["series"]["name"]]
        out["others"].sort(key=_order)
        ids = [b["id"] for b in out["others"]]
        i = ids.index(iid) if iid in ids else len(ids)
        out["next"] = ids[i + 1] if i + 1 < len(ids) else None
    return out


def _order(b):
    n = (b["series"] or {}).get("n")
    return (n is None, n or 0, b["title"])


def listening(user, books=None):
    """The books in the middle of being listened to, the latest first."""
    now = [b for b in (all_books(user) if books is None else books) if b["started"]]
    return sorted(now, key=lambda b: -(b["updated_at"] or 0))


def shelf(user):
    """The Books page: where you are, what you listened to lately, the series, the rest."""
    books = all_books(user)
    series = {}
    for b in books:
        if b["series"]:
            series.setdefault(b["series"]["name"], []).append(b)
    groups = [{"name": n, "books": sorted(v, key=_order)} for n, v in series.items() if len(v) > 1]
    grouped = {b["id"] for g in groups for b in g["books"]}
    touched = lambda g: -max(b["updated_at"] or 0 for b in g["books"])  # noqa: E731
    return {"listening": listening(user, books), "series": sorted(groups, key=lambda g: (touched(g), g["name"])),
            "books": [b for b in books if b["id"] not in grouped], **listened(user)}


# ---------- bookmarks and the time listened
def bookmarks(user, iid):
    return db.rows("SELECT id, position, note, made_at FROM bookmarks WHERE user=? AND item_id=? ORDER BY position", (user, iid))


def set_bookmark(user, iid, body):
    """The app makes the id, so a bookmark made offline can be sent twice without becoming two."""
    bid = str(body.get("id") or "")
    if not re.fullmatch(r"[0-9a-z]{8,32}", bid):
        raise ValueError("bad bookmark id")
    if not db.row("SELECT 1 FROM items WHERE id=? AND kind='book'", (iid,)):
        raise KeyError(iid)
    if body.get("delete"):
        db.run("DELETE FROM bookmarks WHERE id=? AND user=?", (bid, user))
    else:
        db.run("""INSERT INTO bookmarks (id, user, item_id, position, note, made_at) VALUES (?,?,?,?,?,?)
                  ON CONFLICT(id) DO UPDATE SET note=excluded.note""",
               (bid, user, iid, max(0.0, float(body.get("position") or 0)), str(body.get("note") or "")[:500], db.now()))
    return {"bookmarks": bookmarks(user, iid)}


def heard(user, iid, seconds, day):
    """Adds to the time listened on a day (the day as the listener's own clock has it)."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", str(day or "")):
        return
    seconds = min(86400.0, float(seconds or 0))
    if seconds > 0:
        db.run("""INSERT INTO heard (user, day, item_id, seconds) VALUES (?,?,?,?)
                  ON CONFLICT(user, day, item_id) DO UPDATE SET seconds=MIN(86400, seconds+excluded.seconds)""", (user, day, iid, seconds))


def listened(user):
    """The seconds listened on the latest days (the page shows seven), and in all."""
    latest = db.rows("SELECT day, SUM(seconds) s FROM heard WHERE user=? GROUP BY day ORDER BY day DESC LIMIT 31", (user,))
    total = db.row("SELECT COALESCE(SUM(seconds),0) s FROM heard WHERE user=?", (user,))["s"]
    return {"days": {r["day"]: round(r["s"]) for r in latest}, "heard": round(total)}
