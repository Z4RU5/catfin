"""Per-person state: where you are in each episode or film, what you've watched, your own ratings; and the views the
app shows (home with Continue watching, a show, one item with its next and previous episode)."""
import hashlib
import json
import time

import convert
import db
import drive
import gallery
import keep
import probe
import segments

STILL_WATCHING = 3    # episodes that start by themselves with nothing touched before the next one asks (Settings; 0: never)
WATCHED_AT = 0.90     # this share of the duration counts as watched
BOOK_END = 90         # an audiobook counts as finished this many seconds before its end (a tenth of one is hours)
MIN_RESUME = 30       # seconds: less than this isn't worth resuming
NEW_DAYS = 7          # this long after it arrived a title stands near the front of its row


def still_watching():
    try:
        return int(db.get_meta("still_watching") or STILL_WATCHING)
    except ValueError:
        return STILL_WATCHING


def set_still_watching(n):
    if not 0 <= int(n) <= 50:
        raise ValueError("still watching: after 1 to 50 episodes, or 0 for never")
    db.set_meta("still_watching", str(int(n)))


def place(user, iid):
    return db.row("SELECT position, duration, watched, updated_at, device FROM state WHERE user=? AND item_id=?", (user, iid))


def rating(user, iid):
    r = db.row("SELECT rating FROM ratings WHERE user=? AND item_id=?", (user, iid))
    return r["rating"] if r else 0


def item(iid):
    return db.row("SELECT * FROM items WHERE id=?", (iid,))


def save_progress(user, iid, position, duration, device=None, base=None):
    """`base` is the updated_at this player last knew. If another player saved after that, this save is old news (a
    phone left open in the background, or a save queued offline): it is not kept, and the newer place is sent back
    so the player can move there. The same player (same `device`, which carries a per-page id) never loses to itself."""
    it = item(iid)
    if not it or it["kind"] not in ("episode", "film", "book"):
        raise KeyError(iid)
    position = max(0.0, float(position))
    duration = float(duration) if duration else None
    device = (device or "")[:60]
    t = db.now()
    old = place(user, iid)
    if base is not None and old and old["updated_at"] > float(base) and old["device"] != device:
        return {"stale": True, "position": old["position"], "watched": bool(old["watched"]),
                "updated_at": old["updated_at"], "device": old["device"]}
    over = duration and position >= (duration - BOOK_END if it["kind"] == "book" else WATCHED_AT * duration)
    watched = 1 if over else (old["watched"] if old else 0)
    newly = watched and not (old and old["watched"])
    db.run("""INSERT INTO state (user, item_id, position, duration, watched, watched_at, updated_at, device)
              VALUES (?,?,?,?,?,?,?,?)
              ON CONFLICT(user, item_id) DO UPDATE SET position=excluded.position,
                duration=COALESCE(excluded.duration, state.duration), watched=excluded.watched,
                watched_at=CASE WHEN ? THEN excluded.watched_at ELSE state.watched_at END,
                updated_at=excluded.updated_at, device=excluded.device""",
           (user, iid, position, duration, watched, db.now() if newly else None, t, device, 1 if newly else 0))
    return {"watched": bool(watched), "updated_at": t}


def set_watched(user, iid, watched):
    """An episode or a film; a show marks (or clears) every episode. Either way the position goes back to 0."""
    it = item(iid)
    if not it:
        raise KeyError(iid)
    ids = [r["id"] for r in db.rows("SELECT id FROM items WHERE parent_id=? AND kind='episode'", (iid,))] if it["kind"] == "show" else [iid]
    t = db.now()
    for i in ids:
        db.run("""INSERT INTO state (user, item_id, position, watched, watched_at, updated_at) VALUES (?,?,0,?,?,?)
                  ON CONFLICT(user, item_id) DO UPDATE SET position=0, watched=excluded.watched,
                    watched_at=excluded.watched_at, updated_at=excluded.updated_at""",
               (user, i, 1 if watched else 0, t if watched else None, t))
    return {"ok": True, "count": len(ids)}


def set_rating(user, iid, rating):
    rating = int(rating)
    if rating not in (0, 2, 4, 6, 8, 10) and not (0 < rating <= 10):
        raise ValueError("rating is 0 to 10")
    if not item(iid):
        raise KeyError(iid)
    if rating == 0:
        db.run("DELETE FROM ratings WHERE user=? AND item_id=?", (user, iid))
    else:
        db.run("""INSERT INTO ratings VALUES (?,?,?,?) ON CONFLICT(user, item_id)
                  DO UPDATE SET rating=excluded.rating, updated_at=excluded.updated_at""", (user, iid, rating, db.now()))
    return {"ok": True}


def main_file(iid):
    """The video file to play for an item: a playable one first, then the biggest."""
    order = {"ok": 0, "converted": 0, "converting": 1, "needs_convert": 1, "new": 2, "unsupported": 3, "failed": 4}
    files = db.rows("SELECT * FROM files WHERE item_id=? AND role='video'", (iid,))
    files.sort(key=lambda f: (order.get(f["status"], 5), -(f["size"] or 0)))
    return files[0] if files else None


def _playable(f):
    """Whether it can be played now: an episode being prepared again for another soundtrack keeps playing its old copy."""
    return f["status"] in ("ok", "converted") or (
        f["status"] in ("needs_convert", "converting") and (f["play_path"] or "").startswith("converted/"))


def _file_view(f):
    if not f:
        return None
    extra = json.loads(f["probe_json"] or "{}")
    subs = [{"id": s["id"], "label": s["rel_path"].rsplit("/", 1)[-1]} for s in
            db.rows("SELECT id, rel_path FROM files WHERE item_id=? AND role='subtitle'", (f["item_id"],))]
    vtts = [s for s in extra.get("vtt", [])]
    playing_converted = (f["play_path"] or "").startswith("converted/")
    # soundtracks: what the file has, what the copy on the server plays now, what the show's (or film's) choice wants
    audio = [a for a in extra.get("audio", []) if a.get("index") is not None]
    langs = []
    for a in audio:
        c = probe.canon(a.get("lang"))
        if c not in [x["lang"] for x in langs]:
            langs.append({"lang": c, "label": probe.language_name(c)})
    if playing_converted:
        now = extra.get("prepared_audio") or probe.canon(next((a.get("lang") for a in audio if a["index"] == extra.get("audio_pick")), None))
    else:
        now = probe.canon(audio[0].get("lang")) if audio else None
    want = convert.pick_for(f)
    tracks = {"audio": langs, "playing": now, "wanted": probe.canon(want.get("lang")) if want else now,
              "pref": convert.track_pref(f["item_id"])}
    playable = _playable(f)
    return {"id": f["id"], "status": f["status"], "progress": f["progress"], "error": f["error"], "tracks": tracks, "playable": playable,
            "mime": f["mime"], "container": f["container"],
            "vcodec": f["vcodec"], "acodec": "aac" if playing_converted and f["acodec"] not in ("aac", "mp3", "opus", "flac") else f["acodec"],
            "width": f["width"], "height": f["height"], "duration": f["duration"], "size": f["size"],
            "name": f["rel_path"].rsplit("/", 1)[-1], "audio": extra.get("audio", []),
            "subtitles": probe.own_labels([{"url": "/subs/%s/%d.vtt" % (f["id"], v["n"]), "lang": v.get("lang", "und"), "label": v.get("label") or v.get("lang", "und")} for v in vtts]),
            "external_subs": subs}


def info(it):
    """What catfin_meta.py found for an item: description, genres, ratings, and its pictures' addresses."""
    try:
        m = json.loads(it.get("meta_json") or "{}")
    except ValueError:
        m = {}
    return {"summary": m.get("summary"), "genres": m.get("genres") or [], "imdb": m.get("imdb_rating"),
            "imdb_votes": m.get("imdb_votes"), "rt": m.get("rt"), "first_year": m.get("year"), "ended": m.get("ended"),
            "network": m.get("network"), "runtime": m.get("runtime"), "airdate": m.get("airdate"),
            "art": {k: "/art/%s/%s.jpg" % (it["id"], k) for k in ("poster", "backdrop", "still") if m.get(k) is True},
            "display": m.get("name") if it["kind"] in ("show", "film") else None}


def title_of(it):
    """A show's or film's proper title as the film database has it ("Moon Rovers: Vol. 2"), else the name from the files."""
    if it["kind"] in ("show", "film"):
        return info(it)["display"] or it["title"]
    return it["title"]


def _brief(user, it):
    st = place(user, it["id"]) or {}
    f = main_file(it["id"]) or {}
    d = db.row("""SELECT duration, size FROM drive_files WHERE item_id=? AND role='video'
                  ORDER BY present DESC, size DESC""", (it["id"],)) or {}  # (a file that is gone still tells the length)
    where = drive.where(it["id"])
    out = {"id": it["id"], "kind": it["kind"], "title": title_of(it), "season": it["season"], "episode": it["episode"],
           "episode_title": it["episode_title"], "year": it["year"], "stereo": it["stereo"],
           "duration": st.get("duration") or f.get("duration") or d.get("duration"),
           "position": st.get("position", 0), "watched": bool(st.get("watched")), "updated_at": st.get("updated_at"),
           "device": st.get("device"), "rating": rating(user, it["id"]), "status": f.get("status"), "playable": bool(f) and _playable(f), "where": where,
           "file_id": f.get("id"), "size": f.get("size") or d.get("size"), "mime": f.get("mime")}
    out.update(info(it))
    if where in ("copying", "queued", "failed"):
        w = drive.copy_progress(it["id"]) or {}
        out["copy"] = {"done": w.get("bytes_done") or 0, "size": w.get("size") or 0, "message": w.get("message")}
    return out


def touched(user):
    """Everything this person watched or is in the middle of: {item id: when last}."""
    return {r["item_id"]: r["at"] or 0 for r in db.rows("""SELECT item_id, COALESCE(watched_at, updated_at) AS at FROM state
              WHERE user=? AND (watched=1 OR position>?)""", (user, MIN_RESUME))}


def episodes(show_id, seen):
    """A show's episodes. Once some of it was watched (`seen`: touched()), the ones whose files are gone stay in the list,
    so deleting what was watched changes nothing about how far the show is."""
    eps = db.rows("SELECT * FROM items WHERE parent_id=? AND kind='episode' ORDER BY season, episode", (show_id,))
    return eps if any(e["id"] in seen for e in eps) else [e for e in eps if not e["missing"]]


def neighbours(it):
    """(previous, next) episode ids of an episode, None for a film or at either end. Ones whose files are gone are passed over."""
    if it["kind"] != "episode":
        return None, None
    eps = db.rows("""SELECT id FROM items WHERE parent_id=? AND kind='episode' AND (missing=0 OR id=?)
                     ORDER BY season, episode""", (it["parent_id"], it["id"]))
    eps = [e["id"] for e in eps]
    i = eps.index(it["id"])
    return (eps[i - 1] if i > 0 else None), (eps[i + 1] if i + 1 < len(eps) else None)


def item_view(user, iid):
    it = item(iid)
    if not it or it["kind"] not in ("episode", "film"):
        return None
    prev, nxt = neighbours(it)
    out = _brief(user, it)
    out.update({"file": _file_view(main_file(iid)), "prev": prev, "next": nxt, "drive_connected": drive.connected(), "drive_rate": drive.rate(),
                "segments": segments.view(iid),  # where the recap and the intro are, for the skip button
                "next_brief": _brief(user, item(nxt)) if nxt else None})
    if it["kind"] == "film":
        out["pictures"] = gallery.addresses(iid)
    if it["kind"] == "episode":
        show = item(it["parent_id"])
        out["show"] = {"id": show["id"], "title": title_of(show), "art": info(show)["art"]}
    return out


def show_view(user, sid):
    show = item(sid)
    if not show or show["kind"] != "show":
        return None
    eps = [_brief(user, e) for e in episodes(sid, touched(user))]
    if not eps:
        return None
    seasons = {}
    for e in eps:
        seasons.setdefault(e["season"], []).append(e)
    up = _up_next(eps)
    return {**info(show), "id": sid, "kind": "show", "title": title_of(show), "rating": rating(user, sid),
            "watched": sum(e["watched"] for e in eps), "total": len(eps),
            "gone": all(e["where"] == "gone" for e in eps), "on_server": sum(e["where"] == "server" for e in eps), "drive_connected": drive.connected(),
            "drive_rate": drive.rate(), "keep_ready": keep.is_on(sid), "keep": dict(zip(("ahead", "after"), keep.settings())),
            "seasons": [{"season": s, "episodes": seasons[s]} for s in sorted(seasons)],
            "up_next": up["id"] if up else None, "pictures": gallery.addresses(sid)}


def _up_next(eps):
    """The episode to play for a show: one in progress, else the first unwatched after the last watched, else the first.
    Never one whose file is gone, but a watched one that is gone still counts as the last watched."""
    here = [e for e in eps if not e["watched"] and e["where"] != "gone"]
    started = [e for e in here if e["position"] > MIN_RESUME]
    if started:
        return max(started, key=lambda e: e["updated_at"] or 0)
    last = max((i for i, e in enumerate(eps) if e["watched"]), default=-1, key=lambda i: (eps[i]["updated_at"] or 0, i))
    return next((e for e in eps[last + 1:] if e in here), None) or next(iter(here), None)


def _day():
    return int(time.time() // 86400)


def _row_order(iid, at, ready, added):
    """Where a title stands in its row: what you have started (the latest first), what is ready to watch, what is new, then
    the rest. All but the first are shuffled, anew every day and the same all day."""
    if at:
        return 0, -at, ""
    return (1 if ready else 2 if db.now() - added < NEW_DAYS * 86400 else 3), 0, hashlib.sha1(("%d %s" % (_day(), iid)).encode()).hexdigest()


def home(user):
    """The rows. What was watched to the end has a row of its own, and so has what was stopped partway and is gone from
    the drive; both keep their page. What is gone and was never started isn't shown."""
    seen, cont = touched(user), []
    rows = {"shows": [], "films": [], "watched": [], "stopped": []}

    def put(x, finished, at, added):
        row = "watched" if finished else "stopped" if x["gone"] else x["kind"] + "s"
        ready = x["on_server"] if x["kind"] == "show" else x["playable"]
        rows[row].append((_row_order(x["id"], at, ready, added), dict(x, added=added)))

    for s in db.rows("SELECT * FROM items WHERE kind='show'"):
        its = episodes(s["id"], seen)
        if not its:
            continue
        eps = [_brief(user, e) for e in its]
        watched = sum(e["watched"] for e in eps)
        put({**info(s), "id": s["id"], "kind": "show", "title": title_of(s), "watched": watched, "total": len(eps),
             "on_server": sum(e["where"] == "server" for e in eps), "busy": any(e["where"] in ("copying", "queued") for e in eps),
             "gone": all(e["where"] == "gone" for e in eps), "seasons": sorted({e["season"] for e in eps}), "rating": rating(user, s["id"])},
            watched == len(eps), max((seen[e["id"]] for e in eps if e["id"] in seen), default=0), max(e["added_at"] for e in its))
        up = _up_next(eps)
        if up and (up["position"] > MIN_RESUME or watched):
            cont.append(dict(up, show={"id": s["id"], "title": title_of(s), "art": info(s)["art"], "summary": info(s)["summary"]},
                             sort=max(e["updated_at"] or 0 for e in eps)))
    for f in db.rows("SELECT * FROM items WHERE kind='film'"):
        if f["missing"] and f["id"] not in seen:
            continue
        b = _brief(user, f)
        b["gone"] = b["where"] == "gone"
        put(b, b["watched"], seen.get(f["id"], 0), f["added_at"])
        if not b["watched"] and not b["gone"] and b["position"] > MIN_RESUME:
            cont.append(dict(b, sort=b["updated_at"] or 0))
    cont.sort(key=lambda c: -c.pop("sort"))
    rows = {k: [x for _, x in sorted(v, key=lambda r: r[0])] for k, v in rows.items()}
    return {"hero": _hero(cont, rows["shows"], rows["films"]), "continue": cont[:20], **rows, "drive": drive.status()}


def _hero(cont, shows, films):
    """The big picture at the top of home: what you are in the middle of, else something with a background,
    the same one for a whole day (not a new one at every look)."""
    for c in cont:
        art = (c.get("show") or {}).get("art") or c.get("art") or {}
        if art.get("backdrop"):
            return {"from": "continue", "item": c}
    pool = sorted((x for x in shows + films if x["art"].get("backdrop")), key=lambda x: x["id"])
    if not pool:
        return None
    pick = pool[_day() % len(pool)]
    return {"from": "pick", "item": pick}
