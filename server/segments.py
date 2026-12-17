"""Skip recap, skip intro and the next-episode card at the credits: where each episode's recap, intro and credits are.

Two sources, put together per episode:
  online  TheIntroDB (api.theintrodb.org, no account or key): the times people submitted, asked for by the show's IMDb
          id, the season, the episode and the file's length (it answers from submissions made with a file of about
          that length). Every episode gets these at once, even one still on the drive.
  local   the server's own files: the opening theme and the closing music sound the same in every episode of a
          season, so the audio fingerprints (Chromaprint, built into ffmpeg) of two episodes share one long stretch at
          the start and one at the end. Those are the intro and the credits, to the second, in these very files (the
          online times can be several seconds off for a copy from somewhere else). Needs two episodes of the season
          on the server.
What the files show wins; the online recap is moved by however much the online intro was off, and a recap that ends
just before the intro is made to end where the intro starts (combine()).

It runs inside catfin-meta.service, the only part of Catfin that may go to the internet.
  segments.py --compare <file> <file>     tries the local search on two files and prints what it found
"""
import json
import os
import shutil
import subprocess
import sys
import time

import db

POINT = 0.1238          # seconds of sound per fingerprint point (Chromaprint's default: 4096/3 samples at 11025 Hz)
LOOK = 600              # the intro is searched for in the first 10 minutes...
LOOK_SHARE = 0.35       # ...and the first third of an episode at most
MIN_INTRO, MAX_INTRO = 15, 180   # seconds
BITS = 6                # fingerprint points that differ in at most this many of 32 bits count as the same sound
GAP = 3.5               # seconds of difference a shared stretch may have inside it (a scene change, a sound effect)
TRIES = 3               # other episodes compared with one episode before giving up on finding its intro
ONLINE_EVERY = 30 * 86400        # online times are asked for again after a month...
ONLINE_RETRY = 7 * 86400         # ...and a week after nothing was found
API = "https://api.theintrodb.org/v4/media"
ONLINE_V = 2            # online times saved before this (no credits yet) are asked for again
KINDS = ("intro", "credits")     # what is looked for in the files' own sound
LOOK_END = 360          # the credits are searched for in the last 6 minutes...
LOOK_END_SHARE = 0.25   # ...and the last quarter of an episode at most
MAX_CREDITS = 360       # seconds of closing music at most
CREDITS_AFTER = 0.6     # credits start after this share of the episode
NEXT_TO = 20            # a recap that ends this close before the intro runs into it
RECAP_FROM = 10         # a recap starts within this many seconds of the beginning
PART = 15               # a local intro this much shorter than the online one is only part of it (talk over the theme)


def log(*a):
    print(*a, flush=True)


# ---------- the local search
def fingerprint(path, seconds, end=False):
    """The first (or with `end`, the last) `seconds` of a file's sound as Chromaprint points (32-bit numbers, one every
    POINT seconds)."""
    ff = shutil.which("ffmpeg")
    where = ["-sseof", "-%d" % seconds] if end else []
    r = subprocess.run([ff, "-hide_banner", "-v", "error"] + where + ["-i", path, "-t", "%d" % seconds, "-map", "0:a:0", "-ac", "1",
                        "-f", "chromaprint", "-fp_format", "raw", "-"], capture_output=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b"").decode("utf-8", "replace").strip()[-300:] or "ffmpeg failed")
    raw = r.stdout
    return [int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw) - 3, 4)]


def shared(a, b, most=None):
    """The longest stretch of sound two fingerprints share: ((start, end) in a, (start, end) in b) in seconds, or None.
    It is MIN_INTRO to `most` (default MAX_INTRO) seconds long.
    The same sound can sit at different times in the two (a longer recap before the theme), so every offset where
    points agree exactly is a candidate; at each, the points that nearly agree are walked through for the longest
    run without a hole longer than GAP."""
    where = {}
    for j, v in enumerate(b):
        where.setdefault(v, j)
    votes = {}
    for i, v in enumerate(a):
        j = where.get(v)
        if j is not None:
            votes[j - i] = votes.get(j - i, 0) + 1
    best, done = None, set()
    for shift, _n in sorted(votes.items(), key=lambda kv: -kv[1])[:25]:
        if shift in done:
            continue
        done.update((shift - 1, shift, shift + 1))
        lo, hi = max(1, -shift + 1), min(len(a), len(b) - shift - 1)
        run_start = last = None
        for i in range(lo, hi):
            # the two files' points needn't fall at the same instants: the neighbouring point counts too
            if min((a[i] ^ b[i + shift + d]).bit_count() for d in (-1, 0, 1)) > BITS:
                continue
            if last is not None and (i - last) * POINT <= GAP:
                last = i
            else:
                if run_start is not None:
                    best = _better(best, run_start, last, shift, most or MAX_INTRO)
                run_start = last = i
        if run_start is not None:
            best = _better(best, run_start, last, shift, most or MAX_INTRO)
    if not best:
        return None
    s, e, shift = best
    return (s * POINT, (e + 1) * POINT), ((s + shift) * POINT, (e + 1 + shift) * POINT)


def _better(best, s, e, shift, most):
    length = (e + 1 - s) * POINT
    if not MIN_INTRO <= length <= most:
        return best
    if best is None or e - s > best[1] - best[0]:
        return (s, e, shift)
    return best


# ---------- online
def online(get, imdb, season, episode, duration):
    """TheIntroDB's times for one episode, in seconds: {"intro": [s, e], "recap": [s, e], "credits": [s, e or None],
    "duration": the length of the files they were taken from}, a part None when it has none; None for nothing."""
    url = "%s?imdb_id=%s&season=%d&episode=%d&details=true" % (API, imdb, season, episode)
    if duration:
        url += "&duration_ms=%d" % int(duration * 1000)
    r = get(url)
    if not r:
        return None
    out = {"v": ONLINE_V, "duration": (r.get("group_duration_ms") or 0) / 1000 or None}
    for kind in ("intro", "recap"):
        segs = [x for x in r.get(kind) or [] if x.get("end_ms")]
        x = max(segs, key=lambda x: x["end_ms"] - (x.get("start_ms") or 0)) if segs else None  # the longest, if several
        out[kind] = [(x.get("start_ms") or 0) / 1000, x["end_ms"] / 1000] if x else None
    segs = [x for x in r.get("credits") or [] if x.get("start_ms")]
    x = min(segs, key=lambda x: x["start_ms"]) if segs else None
    out["credits"] = [x["start_ms"] / 1000, x["end_ms"] / 1000 if x.get("end_ms") else None] if x else None
    return out if out["intro"] or out["recap"] or out["credits"] else None


# ---------- putting the two together
def combine(local, net, duration=None):
    """What the player uses: {"recap": [s, e], "intro": [s, e], "credits": [s, e]}, each only when known; from what
    was found in the file itself ({"intro": [s, e], "credits": [s, e]}) and the online times.
    How far the online times are off in this file comes from the two intros. Usually both ends agree; when only one
    does, the local intro is part of it (talk over the start of the theme in one episode makes the sound differ there)
    and the online intro, moved by the end that agrees, gives the rest. Online credits are lined up by the files'
    lengths instead (they sit at the end), and are used only when the file's own credits weren't found."""
    local, net = local or {}, net or {}
    li, ni, recap = local.get("intro"), net.get("intro"), net.get("recap")
    if recap and recap[0] > RECAP_FROM:
        recap = None  # a recap is what an episode starts with; anything else is a wrong submission
    intro, off = li or ni, 0.0
    if li and ni:
        a, b = li[0] - ni[0], li[1] - ni[1]
        part = (ni[1] - ni[0]) - (li[1] - li[0]) > PART  # the local intro is clearly shorter: only a part of it
        off = b if part and abs(b) < abs(a) else a
        if abs(off) > 30:
            recap = None  # the online times are from a very different cut: only the local intro is trusted
        elif part:
            intro = [min(li[0], ni[0] + off), max(li[1], ni[1] + off)]
    if recap:
        recap = [max(0.0, recap[0] + off) if recap[0] > 1 else 0.0, recap[1] + off]
    if recap and intro and intro[0] - NEXT_TO <= recap[1] <= intro[0] + NEXT_TO:
        recap = [recap[0], intro[0]]
    if recap and intro and recap[1] > intro[0] and recap[0] < intro[1]:
        recap = None  # overlaps the intro in a way that makes no sense: keep only the intro
    credits = local.get("credits")
    nc = net.get("credits")
    if not credits and nc and duration:
        their = net.get("duration")
        shift = duration - their if their and abs(duration - their) <= 60 else 0.0
        credits = [nc[0] + shift, duration]
    if credits and duration and not (duration * CREDITS_AFTER <= credits[0] <= duration - 5):
        credits = None  # credits in the middle of an episode, or after its end: a wrong submission
    out = {}
    for kind, seg in (("recap", recap), ("intro", intro), ("credits", credits)):
        if seg and seg[1] - seg[0] >= 5 and (not duration or seg[1] <= duration + 1):
            out[kind] = [round(seg[0], 1), round(seg[1], 1)]
    return out


# ---------- the database
def get_row(iid):
    return db.row("SELECT * FROM segments WHERE item_id=?", (iid,))


def _found(row):
    """What was found in the file itself and which episodes it was compared with, per kind. (Before 10 Dec only the
    intro was looked for, and both columns held its list.)"""
    def load(text):
        v = json.loads(text) if text else None
        return {"intro": v} if isinstance(v, list) else (v or {})
    return load(row.get("local")), load(row.get("local_tried"))


def view(iid):
    """What the player needs: {"recap": [s, e], "intro": [s, e], "credits": [s, e]}, each missing when unknown."""
    r = get_row(iid)
    if not r:
        return {}
    try:
        return json.loads(r["result"] or "{}")
    except ValueError:
        return {}


def _save(iid, duration, **kv):
    old = get_row(iid) or {}
    row = {"local": old.get("local"), "local_tried": old.get("local_tried"), "local_at": old.get("local_at"),
           "online": old.get("online"), "online_at": old.get("online_at")}
    row.update(kv)
    local, _tried = _found(row)
    net = json.loads(row["online"]) if row["online"] else None
    result = json.dumps(combine(local, net, duration))
    db.run("""INSERT INTO segments (item_id, local, local_tried, local_at, online, online_at, result) VALUES (?,?,?,?,?,?,?)
              ON CONFLICT(item_id) DO UPDATE SET local=excluded.local, local_tried=excluded.local_tried,
                local_at=excluded.local_at, online=excluded.online, online_at=excluded.online_at, result=excluded.result""",
           (iid, row["local"], row["local_tried"], row["local_at"], row["online"], row["online_at"], result))


def _episodes():
    """Episodes with their show's IMDb id and, when on the server, their video file and its length."""
    rows = db.rows("""SELECT e.id, e.parent_id, e.season, e.episode, s.meta_json AS show_meta,
                        (SELECT f.rel_path FROM files f WHERE f.item_id=e.id AND f.role='video' ORDER BY f.size DESC LIMIT 1) AS rel_path,
                        (SELECT f.duration FROM files f WHERE f.item_id=e.id AND f.role='video' ORDER BY f.size DESC LIMIT 1) AS duration,
                        (SELECT d.duration FROM drive_files d WHERE d.item_id=e.id AND d.role='video' AND d.present=1 ORDER BY d.size DESC LIMIT 1) AS drive_duration
                      FROM items e JOIN items s ON s.id=e.parent_id
                      WHERE e.kind='episode' AND e.missing=0 AND e.season IS NOT NULL AND e.episode IS NOT NULL
                      ORDER BY e.parent_id, e.season, e.episode""")
    for r in rows:
        try:
            r["imdb"] = json.loads(r.pop("show_meta") or "{}").get("imdb")
        except ValueError:
            r["imdb"] = None
        r["duration"] = r["duration"] or r.pop("drive_duration")
    return rows


class Resting(Exception):
    """A site asked for a pause that isn't over yet: nothing was sent (catfin_meta.get)."""


def fetch_online(get, eps):
    now = time.time()
    for e in eps:
        if not e["imdb"]:
            continue
        old = get_row(e["id"]) or {}
        net = json.loads(old["online"]) if old.get("online") else None
        fresh = now - (old.get("online_at") or 0) < (ONLINE_EVERY if net else ONLINE_RETRY)
        if fresh and (not net or net.get("v") == ONLINE_V):
            continue
        try:
            net = online(get, e["imdb"], e["season"], e["episode"], e["duration"])
        except Resting as x:
            log("intro times later:", x)
            return
        except Exception as x:  # noqa: BLE001 - one episode must not stop the others
            log("intro times failed for", e["id"], x)
            continue
        _save(e["id"], e["duration"], online=json.dumps(net) if net else None, online_at=now)


def _seasons(eps):
    """Seasons with at least two episodes on the server: the ones whose sound can be compared."""
    seasons = {}
    for e in eps:
        if e["rel_path"]:
            seasons.setdefault((e["parent_id"], e["season"]), []).append(e)
    return [g for g in seasons.values() if len(g) > 1]


def find_local(data, eps, fingerprints=None):
    """For each season, the intro and the credits of every episode on the server that has none yet, by comparing its
    sound with its neighbours' in the season (the nearest first; the longest shared stretch wins, as one odd episode
    can share only part of it)."""
    fps = {} if fingerprints is None else fingerprints
    for group in _seasons(eps):
        for kind in KINDS:
            for e in group:
                local, tried = _found(get_row(e["id"]) or {})
                if local.get(kind) or (kind == "credits" and not e["duration"]):
                    continue
                done = set(tried.get(kind) or [])
                others = sorted((o for o in group if o["id"] != e["id"] and o["id"] not in done),
                                key=lambda o: abs(o["episode"] - e["episode"]))[:TRIES]
                if not others:
                    continue
                found = None
                for o in others:
                    done.add(o["id"])
                    try:
                        a, b = _fp(data, e, kind, fps), _fp(data, o, kind, fps)
                    except Exception as x:  # noqa: BLE001
                        log("fingerprint failed:", e["id"], o["id"], x)
                        continue
                    m = shared(a, b, MAX_CREDITS if kind == "credits" else MAX_INTRO)
                    if m and (not found or m[0][1] - m[0][0] > found[1] - found[0]):
                        found = m[0]
                tried[kind] = sorted(done)
                if found:
                    base = e["duration"] - len(_fp(data, e, kind, fps)) * POINT if kind == "credits" else 0.0
                    local[kind] = [round(base + found[0], 2), round(base + found[1], 2)]
                    log(kind, "of", e["id"], "%.1f-%.1f s" % tuple(local[kind]))
                _save(e["id"], e["duration"], local=json.dumps(local), local_tried=json.dumps(tried), local_at=time.time())


def _fp(data, e, kind, fps):
    """An episode's fingerprint: of its start for the intro, of its end for the credits (kept for this run)."""
    if (e["id"], kind) not in fps:
        dur = e["duration"] or LOOK / LOOK_SHARE
        path = os.path.join(data, "library", e["rel_path"])
        if kind == "credits":
            fps[(e["id"], kind)] = fingerprint(path, min(LOOK_END, dur * LOOK_END_SHARE), end=True)
        else:
            fps[(e["id"], kind)] = fingerprint(path, min(LOOK, dur * LOOK_SHARE))
    return fps[(e["id"], kind)]


def run(data, get):
    eps = _episodes()
    fetch_online(get, eps)
    find_local(data, eps)
    for e in eps:  # put together again: cheap, and a change to combine() reaches what was found before
        if get_row(e["id"]):
            _save(e["id"], e["duration"])


def wanted():
    """Is there an episode on the server whose intro or credits haven't been looked for in its sound? (The library
    scan asks catfin-meta then.)"""
    for group in _seasons(_episodes()):
        for e in group:
            local, tried = _found(get_row(e["id"]) or {})
            if any(not local.get(k) and not tried.get(k) for k in KINDS):
                return True
    return False


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--compare":
        t0 = time.time()
        fa, fb = fingerprint(sys.argv[2], LOOK), fingerprint(sys.argv[3], LOOK)
        t1 = time.time()
        m = shared(fa, fb)
        print("fingerprints %.1f s, compare %.1f s" % (t1 - t0, time.time() - t1))
        print("none found" if not m else "first %.1f-%.1f s, second %.1f-%.1f s" % (m[0] + m[1]))
    else:
        print(__doc__)


