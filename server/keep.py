"""Keep ready, per show: the next few unwatched episodes are fetched onto the server from the drive, and watched ones
leave the server again some time after (the drive keeps them, and so do the place, the watched ticks and the ratings).

Turning it off stops both and keeps whatever is on the server; only the copies it queued itself and that haven't
started arriving are dropped. Settings ▸ Keep ready sets how many ahead and when watched ones go.
"""
import sys
import threading
import time

import db
import drive

MOST_AHEAD, MOST_DAYS = 50, 365
DEFAULT_AHEAD, DEFAULT_AFTER = 3, 1
QUIET = 600        # seconds: an episode whose place was saved this recently is still being watched; it never goes
WATCHED_AT = 0.90  # (as in state.py) a watched episode played again from before this share is being rewatched
MIN_PLAYED = 30    # seconds: (as state.py's MIN_RESUME) less than this isn't playing it again
EVERY = 600        # seconds between rounds in the background
# tables (db.py): keep_ready = the shows it is on for; keep_picks = the copies it queued itself, so turning it off
# drops only those


def settings():
    """(how many ahead, when watched ones go: 'now', a number of days, or 'never')."""
    try:
        ahead = int(db.get_meta("keep_ahead") or DEFAULT_AHEAD)
    except ValueError:
        ahead = DEFAULT_AHEAD
    after = db.get_meta("keep_after") or ""
    after = {"day": 1, "week": 7}.get(after, after)  # (as it was kept before any number could be set)
    if after not in ("now", "never"):
        try:
            after = int(after)
        except ValueError:
            after = DEFAULT_AFTER
    return ahead, after


def set_settings(ahead=None, after=None):
    if ahead is not None:
        if not 1 <= int(ahead) <= MOST_AHEAD:
            raise ValueError("keep ready: 1 to %d ahead" % MOST_AHEAD)
        db.set_meta("keep_ahead", int(ahead))
    if after is not None:
        if after not in ("now", "never"):
            after = int(after)
            if not 1 <= after <= MOST_DAYS:
                raise ValueError("keep ready: now, never or 1 to %d days" % MOST_DAYS)
        db.set_meta("keep_after", after)


def is_on(show_id):
    return db.row("SELECT 1 FROM keep_ready WHERE show_id=?", (show_id,)) is not None


def set_on(data, user, show_id, on):
    """Turns Keep ready on or off for a show. {on, queued, removed, cancelled}"""
    it = db.row("SELECT kind FROM items WHERE id=?", (show_id,))
    if not it or it["kind"] != "show":
        raise KeyError(show_id)
    if on:
        db.run("INSERT INTO keep_ready VALUES (?,?) ON CONFLICT(show_id) DO NOTHING", (show_id, db.now()))
        return {"on": True, "cancelled": 0, **tick(data, user, show_id)}
    db.run("DELETE FROM keep_ready WHERE show_id=?", (show_id,))
    cancelled = 0
    for p in db.rows("SELECT item_id FROM keep_picks WHERE show_id=?", (show_id,)):
        if drive.where(p["item_id"]) in ("queued", "failed"):  # not arriving yet: dropped; one being copied finishes
            drive.cancel(p["item_id"])
            cancelled += 1
    db.run("DELETE FROM keep_picks WHERE show_id=?", (show_id,))
    return {"on": False, "queued": 0, "removed": 0, "cancelled": cancelled}


def _episodes(show_id):
    """The show's episodes in watching order, specials (season 0) last; also those whose files are gone, as watched ones
    that were deleted still say how far the show was watched."""
    return [r["id"] for r in db.rows("""SELECT id FROM items WHERE parent_id=? AND kind='episode'
                                        ORDER BY season=0, season, episode""", (show_id,))]


def _states(user, ids):
    marks = ",".join("?" * len(ids)) or "''"
    return {r["item_id"]: r for r in db.rows("""SELECT item_id, position, duration, watched, watched_at, updated_at
                                                FROM state WHERE user=? AND item_id IN (%s)""" % marks, [user] + ids)}


def ahead_of(user, show_id, n):
    """The next n unwatched episodes after the furthest one watched (from the start when none is)."""
    eps = _episodes(show_id)
    st = _states(user, eps)
    last = max((i for i, e in enumerate(eps) if st.get(e) and st[e]["watched"]), default=-1)
    return [e for e in eps[last + 1:] if not (st.get(e) and st[e]["watched"]) and drive.where(e) != "gone"][:n]


def _done_with(s, after, now):
    """A watched episode that may leave the server now."""
    if not s or not s["watched"]:
        return False
    if now - (s["updated_at"] or 0) < QUIET:
        return False  # still on its credits, or just played
    if s["duration"] and MIN_PLAYED < s["position"] < WATCHED_AT * s["duration"]:
        return False  # being watched again
    return now - (s["watched_at"] or s["updated_at"] or 0) >= after


def tick(data, user, show_id):
    """One round for one show. {queued, removed}"""
    ahead, after = settings()
    nxt = ahead_of(user, show_id, ahead)
    queued = 0
    for e in nxt:
        if drive.where(e) == "drive" and drive.get(e)["queued"]:
            db.run("INSERT INTO keep_picks VALUES (?,?,?) ON CONFLICT(item_id) DO UPDATE SET at=excluded.at",
                   (e, show_id, db.now()))
            queued += 1
    removed = 0
    if after != "never":
        wait = 0 if after == "now" else after * 86400
        eps = _episodes(show_id)
        st, now = _states(user, eps), db.now()
        for e in eps:
            if e not in nxt and drive.on_server(e) and _done_with(st.get(e), wait, now):
                removed += drive.remove(data, e)["removed"]
    for p in db.rows("SELECT item_id FROM keep_picks WHERE show_id=?", (show_id,)):
        if drive.where(p["item_id"]) not in ("queued", "copying", "failed"):
            db.run("DELETE FROM keep_picks WHERE item_id=?", (p["item_id"],))  # arrived (or gone): no longer pending
    return {"queued": queued, "removed": removed}


def tick_all(data, user):
    for r in db.rows("SELECT show_id FROM keep_ready"):
        try:
            tick(data, user, r["show_id"])
        except Exception as e:  # one show's trouble never stops the others
            print("keep ready: %s: %s" % (r["show_id"], e), file=sys.stderr, flush=True)


def after_watching(data, user, item_id):
    """Called when an episode was saved or marked: a round for its show, if Keep ready is on there."""
    it = db.row("SELECT parent_id FROM items WHERE id=? AND kind='episode'", (item_id,))
    if it and is_on(it["parent_id"]):
        tick(data, user, it["parent_id"])


def start(data, user, every=EVERY):
    """Rounds in the background, every few minutes (and once at start)."""
    def loop():
        while True:
            try:
                tick_all(data, user)
            except Exception as e:
                print("keep ready: %s" % e, file=sys.stderr, flush=True)
            time.sleep(every)
    t = threading.Thread(target=loop, name="keep-ready", daemon=True)
    t.start()
    return t
