#!/usr/bin/env python3
"""Posters, backgrounds, episode stills, descriptions and ratings for Catfin, from open sources with no account or key
(so no key ever sits in a file). Runs on the server as catfin-meta.service (started by a timer, and by the request
file the library scan and the drive agent leave when something new turns up); it is the only part of Catfin that goes
to the internet, and a phone never does: every picture is saved on the server and served from there.

  Series   TVmaze (api.tvmaze.com): the show, its poster and background, every episode's still and summary
  Films    IMDb's suggestion lookup (poster, IMDb id), Wikidata (Wikipedia article, genres, Rotten Tomatoes score),
           Wikipedia (the description), Metahub (the background, by IMDb id; where it has none, a frame of the film)
  Ratings  IMDb's own rating files (datasets.imdbws.com, for personal use), refreshed weekly: shows, films, episodes
  Books    Audible's public catalogue: the series, the description, the narrator, the chapter names (laid over the file's
           own chapters only when the two really are the same recording), and a cover where the file has none
  Intros   TheIntroDB, and the episodes' own sound, for Skip intro and Skip recap (segments.py)

  catfin_meta.py --config /etc/catfin/config.json [--refresh <item id>] [--all]
A wrong match is fixed in <data>/meta/overrides.json: {"<item id>": {"tvmaze": 123}} or {"<item id>": {"imdb": "tt..."}},
a book with {"<item id>": {"audible": "B0...", "shop": "co.uk"}}.
"""
import argparse
import csv
import gzip
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import books  # noqa: E402
import db  # noqa: E402
import drive  # noqa: E402
import gallery  # noqa: E402
import segments  # noqa: E402

VERSION = 1
AGENT = "catfin/1.0 (personal media library on a home server)"
RETRY_AFTER = 7 * 86400          # a title nothing was found for is tried again a week later
RATINGS_EVERY = 7 * 86400
SIZES = {"poster": 600, "backdrop": 1600, "still": 640, **{"web-%d" % n: gallery.WIDTH for n in range(1, gallery.MOST + 1)}}
RT = "Q105584"                   # Wikidata: Rotten Tomatoes
DATA = "/srv/data/catfin"


def log(*a):
    print(*a, flush=True)


# ---------- the network
# These sites are free and open: ask little, and when one says "too many" leave it alone for a good while. The rest is
# kept in the database, so a new run (or a restart) keeps to it as well.
GAP = {"query.wikidata.org": 600}    # seconds between two questions (there is one for all new films together)
REST, REST_MAX = 30 * 60, 24 * 3600  # after a refusal; doubled each time in a row
_last = [0.0]


Resting = segments.Resting


def rest(host, e):
    n = int(db.get_meta("rest_count:" + host) or 0) + 1
    asked = (e.headers.get("Retry-After") or "") if e.headers else ""
    pause = min(REST_MAX, max(REST * 2 ** (n - 1), int(asked) if asked.isdigit() else 0))
    db.set_meta("rest_count:" + host, n)
    db.set_meta("rest_until:" + host, time.time() + pause)
    raise Resting("%s asked for fewer requests: left alone for %d min" % (host, pause / 60)) from e


def get(url, binary=False, tries=3):
    host = urllib.parse.urlsplit(url).hostname
    if time.time() < float(db.get_meta("rest_until:" + host) or 0):
        raise Resting(host + " is still being left alone")
    if host in GAP:
        if time.time() - float(db.get_meta("asked_at:" + host) or 0) < GAP[host]:
            raise Resting(host + " was asked a moment ago")
        db.set_meta("asked_at:" + host, time.time())
        tries = 1
    for i in range(tries):
        wait = 0.6 - (time.time() - _last[0])  # TVmaze allows 20 calls in 10 s: stay well under
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "*/*"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
            if db.get_meta("rest_count:" + host) not in (None, "0"):
                db.set_meta("rest_count:" + host, 0)
            return body if binary else json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429:
                rest(host, e)
            raise
        except (urllib.error.URLError, TimeoutError):
            if i + 1 == tries:
                raise
            time.sleep(2)
    return None


def text(s):
    """Plain text from TVmaze's HTML summaries."""
    if not s:
        return None
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip() or None


# ---------- pictures: downloaded once, made the right size with ffmpeg, kept on the server
def art_dir(iid):
    d = os.path.join(DATA, "meta", iid)
    os.makedirs(d, exist_ok=True)
    return d


def ffmpeg():
    return shutil.which("ffmpeg")


def save_picture(src_bytes_or_path, iid, kind, crop_left=False, half_sbs=False):
    """Writes meta/<item>/<kind>.jpg at its width. True when it worked."""
    out = os.path.join(art_dir(iid), kind + ".jpg")
    tmp = out + ".tmp.jpg"
    vf = []
    if crop_left:
        vf.append("crop=iw/2:ih:0:0")
        if half_sbs:
            vf.append("scale=iw*2:ih")  # half side by side is squeezed: one eye back to its shape
    vf.append("scale='min(%d,iw)':-2" % SIZES[kind])
    if isinstance(src_bytes_or_path, bytes):
        with tempfile.NamedTemporaryFile(suffix=".img", delete=False) as f:
            f.write(src_bytes_or_path)
            src = f.name
    else:
        src = src_bytes_or_path
    try:
        r = subprocess.run([ffmpeg(), "-hide_banner", "-v", "error", "-y", "-i", src, "-frames:v", "1", "-vf", ",".join(vf),
                            "-q:v", "4", tmp], capture_output=True, timeout=60)
        if r.returncode != 0 or not os.path.exists(tmp):
            return False
        os.replace(tmp, out)
        return True
    finally:
        if isinstance(src_bytes_or_path, bytes):
            os.remove(src)
        if os.path.exists(tmp):
            os.remove(tmp)


def frame(path, at, iid, kind, stereo=None):
    """A frame from a video file as a picture (a background or a still)."""
    return gallery.shot(path, at, os.path.join(art_dir(iid), kind + ".jpg"), SIZES[kind], stereo)


def video_of(iid):
    """The playable file on the server of an episode or film: (path, duration) or (None, None)."""
    f = db.row("""SELECT play_path, duration FROM files WHERE item_id=? AND role='video' AND status IN ('ok','converted')
                  ORDER BY size DESC LIMIT 1""", (iid,))
    if not f:
        return None, None
    return os.path.join(DATA, *f["play_path"].split("/")), f["duration"]


# ---------- the database side
def meta_of(it):
    try:
        return json.loads(it["meta_json"] or "{}")
    except ValueError:
        return {}


def put_meta(iid, m):
    m["v"] = VERSION
    m["fetched"] = time.time()
    db.run("UPDATE items SET meta_json=? WHERE id=?", (json.dumps(m), iid))


def overrides():
    try:
        with open(os.path.join(DATA, "meta", "overrides.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def due(it, force_ids):
    m = meta_of(it)
    if it["id"] in force_ids:
        return True
    if m.get("v") != VERSION:
        return True
    return bool(m.get("none")) and time.time() - m.get("fetched", 0) > RETRY_AFTER


def same(a, b):
    """Does a database's name fit the title from the files? Letters and digits only, "the"/"and" ignored, and a year or
    a country tag may stand at the end ("The Office (US)", "Heist (2019)"); nothing else may differ, so a spin-off
    ("Harbour Lights: Next Tide") never takes the place of its show ("Harbour Lights")."""
    def n(x):
        words = re.sub(r"[^0-9a-z]+", " ", (x or "").lower().replace("&", " and ")).split()
        return [w for w in words if w not in ("the", "a", "an", "and")]

    def tag(w):
        return bool(re.fullmatch(r"(19|20)\d\d|[a-z]{2}", w))
    x, y = n(a), n(b)
    if not x or not y:
        return False
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    return long_[:len(short)] == short and all(tag(w) for w in long_[len(short):])


# ---------- series (TVmaze)
def backgrounds(images):
    """TVmaze's backgrounds of a show: its main one first, then the biggest."""
    bgs = [i for i in images if i.get("type") == "background" and ((i.get("resolutions") or {}).get("original") or {}).get("url")]
    return sorted(bgs, key=lambda i: (not i.get("main"), -(i["resolutions"]["original"].get("width") or 0)))


def fetch_show(show, force=False):
    ov = overrides().get(show["id"], {})
    if ov.get("tvmaze"):
        s = get("https://api.tvmaze.com/shows/%d?embed[]=episodes&embed[]=images" % int(ov["tvmaze"]))
    else:
        s = get("https://api.tvmaze.com/singlesearch/shows?q=%s&embed[]=episodes&embed[]=images" % urllib.parse.quote(show["title"]))
    if not s or (not ov.get("tvmaze") and not same(s.get("name"), show["title"])):
        put_meta(show["id"], {"none": True})
        log("no match for the show", show["title"], "(TVmaze offered %s)" % (s or {}).get("name"))
        return
    emb = s.get("_embedded", {})
    m = {"src": "tvmaze", "tvmaze": s["id"], "name": s.get("name"), "imdb": (s.get("externals") or {}).get("imdb"),
         "summary": text(s.get("summary")), "genres": s.get("genres") or [], "network": ((s.get("network") or s.get("webChannel") or {}) or {}).get("name"),
         "status": s.get("status"), "year": int(s["premiered"][:4]) if s.get("premiered") else None,
         "ended": int(s["ended"][:4]) if s.get("ended") else None, "runtime": s.get("runtime") or s.get("averageRuntime")}
    old = meta_of(show)
    m.update({k: old[k] for k in ("imdb_rating", "imdb_votes") if k in old})
    img = (s.get("image") or {}).get("original")
    m["poster"] = bool(img) and save_picture(get(img, binary=True), show["id"], "poster")
    bgs = backgrounds(emb.get("images", []))
    if bgs:
        m["backdrop"] = save_picture(get(bgs[0]["resolutions"]["original"]["url"], binary=True), show["id"], "backdrop")
    put_meta(show["id"], m)
    # the episodes: summary, name, air date, still
    eps = {(e.get("season"), e.get("number")): e for e in emb.get("episodes", [])}
    with open(os.path.join(art_dir(show["id"]), "tvmaze-episodes.json"), "w", encoding="utf-8") as f:
        json.dump(list(eps.values()), f)
    for ep in db.rows("SELECT * FROM items WHERE parent_id=? AND kind='episode'", (show["id"],)):
        fill_episode(ep, eps.get((ep["season"], ep["episode"])), force)
    log("show", show["title"], "->", s.get("name"), s["id"])


def fill_episode(ep, e, force=False):
    old = meta_of(ep)
    if not force and old.get("v") == VERSION and not old.get("none"):
        return
    if not e:
        put_meta(ep["id"], {"none": True, **{k: old[k] for k in ("imdb", "imdb_rating") if k in old}})
        return
    m = {"src": "tvmaze", "name": e.get("name"), "summary": text(e.get("summary")), "airdate": e.get("airdate"),
         "runtime": e.get("runtime"), **{k: old[k] for k in ("imdb", "imdb_rating", "imdb_votes") if k in old}}
    img = (e.get("image") or {}).get("original")
    m["still"] = bool(img) and save_picture(get(img, binary=True), ep["id"], "still")
    put_meta(ep["id"], m)
    if m["name"] and not ep["episode_title"]:
        db.run("UPDATE items SET episode_title=? WHERE id=?", (m["name"], ep["id"]))


def episodes_of_known_shows():
    """Episodes added later (a new season from the drive): filled from the show's saved TVmaze list."""
    for ep in db.rows("""SELECT e.* FROM items e JOIN items s ON s.id=e.parent_id
                         WHERE e.kind='episode' AND (e.meta_json IS NULL OR e.meta_json NOT LIKE '%"v": 1%')
                         AND s.meta_json LIKE '%"src": "tvmaze"%'"""):
        p = os.path.join(DATA, "meta", ep["parent_id"], "tvmaze-episodes.json")
        try:
            with open(p, encoding="utf-8") as f:
                eps = {(e.get("season"), e.get("number")): e for e in json.load(f)}
        except (OSError, ValueError):
            continue
        fill_episode(ep, eps.get((ep["season"], ep["episode"])))


# ---------- films (IMDb lookup, Wikidata, Wikipedia)
def imdb_lookup(title, year):
    q = re.sub(r"[^\w\s:'-]", " ", title).strip().lower()
    if not q:
        return None
    res = get("https://v2.sg.media-imdb.com/suggestion/%s/%s.json" % (urllib.parse.quote(q[0]), urllib.parse.quote(q))) or {}
    films = [d for d in res.get("d", []) if str(d.get("id", "")).startswith("tt") and d.get("q") in ("feature", "TV movie", "movie")
             and same(d.get("l"), title)]
    if year:
        near = [d for d in films if d.get("y") and abs(d["y"] - year) <= 1]
        films = near or films
    return films[0] if films else None


def wikidata(imdbs):
    """{IMDb id: its Wikipedia article, Rotten Tomatoes score, genres and length}, with one question for all of them."""
    query = """SELECT ?imdb ?article ?rt ?genreLabel ?dur WHERE {
      VALUES ?imdb { %s } ?item wdt:P345 ?imdb.
      OPTIONAL { ?article schema:about ?item; schema:isPartOf <https://en.wikipedia.org/>. }
      OPTIONAL { ?item p:P444 ?s. ?s ps:P444 ?rt; pq:P447 wd:%s. }
      OPTIONAL { ?item wdt:P136 ?genre. }
      OPTIONAL { ?item wdt:P2047 ?dur. }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". } }""" % (" ".join('"%s"' % i for i in imdbs), RT)
    r = get("https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(query)) or {}
    all_ = {i: {"article": None, "rt": None, "genres": [], "runtime": None} for i in imdbs}
    for b in (r.get("results") or {}).get("bindings", []):
        out = all_.get((b.get("imdb") or {}).get("value"))
        if out is None:
            continue
        if b.get("article"):
            out["article"] = b["article"]["value"]
        v = (b.get("rt") or {}).get("value", "")
        if v.endswith("%"):
            out["rt"] = v
        g = (b.get("genreLabel") or {}).get("value")
        if g and not re.match(r"^Q\d+$", g):
            g = re.sub(r" film$", "", g).capitalize()
            if g not in out["genres"] and len(out["genres"]) < 4:
                out["genres"].append(g)
        if b.get("dur"):
            try:
                out["runtime"] = int(float(b["dur"]["value"]))
            except ValueError:
                pass
    return all_


def fetch_film(film):
    ov = overrides().get(film["id"], {})
    hit = {"id": ov["imdb"]} if ov.get("imdb") else imdb_lookup(film["title"], film["year"])
    if not hit:
        put_meta(film["id"], {"none": True})
        log("no match for the film", film["title"])
        return
    m = {"src": "imdb", "imdb": hit["id"], "name": hit.get("l"), "year": hit.get("y") or film["year"]}
    old = meta_of(film)
    m.update({k: old[k] for k in ("imdb_rating", "imdb_votes") if k in old})
    img = ((hit.get("i") or {}).get("imageUrl"))
    if img:
        # Amazon's image server makes any size: ask for the poster's width
        img = re.sub(r"\._V1_.*(\.\w+)$", r"._V1_SX%d\1" % SIZES["poster"], img)
        m["poster"] = save_picture(get(img, binary=True), film["id"], "poster")
    if has_backdrop(film["id"]):
        m["backdrop"] = True
    m["more"] = True  # the description, score and genres: film_details(), for all new films in one go
    put_meta(film["id"], m)
    log("film", film["title"], "->", hit.get("l"), hit["id"])


def film_details():
    """The rest of every film that has only its poster so far. When a site needs a pause, the next run goes on."""
    films = [f for f in db.rows("SELECT * FROM items WHERE kind='film' AND missing=0 AND meta_json LIKE '%\"more\": true%'")][:40]
    if not films:
        return
    found = wikidata([meta_of(f)["imdb"] for f in films])
    for f in films:
        m = meta_of(f)
        w = found[m["imdb"]]
        m.update({"rt": w["rt"], "genres": w["genres"], "runtime": w["runtime"], "article": w["article"]})
        m["more"] = False
        db.run("UPDATE items SET meta_json=? WHERE id=?", (json.dumps(m), f["id"]))
    log("details for", len(films), "films")


def film_stories():
    for f in db.rows("SELECT * FROM items WHERE kind='film' AND missing=0 AND meta_json LIKE '%\"article\": \"http%'"):
        m = meta_of(f)
        page = urllib.parse.unquote(m["article"].rsplit("/", 1)[-1])
        s = get("https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(page, safe=""))
        if s:
            m["summary"] = s.get("extract")
        m["article"] = None
        db.run("UPDATE items SET meta_json=? WHERE id=?", (json.dumps(m), f["id"]))


# ---------- audiobooks (Audible's catalogue: open, no account)
SHOPS = ("co.uk", "com")


def audible(shop, path, **query):
    return get("https://api.audible.%s/1.0/%s?%s" % (shop, path, urllib.parse.urlencode(query))) or {}


def find_book(it, own):
    """(shop, product) of the same recording: the title must fit, and the narrator or the length."""
    about = dict(response_groups="product_desc,product_attrs,media,contributors,series,rating", image_sizes="1000")
    ov = overrides().get(it["id"], {})
    asin = ov.get("audible") or own.get("asin")
    if asin:
        shops = (ov["shop"],) if ov.get("shop") in SHOPS else SHOPS
        for shop in shops:
            p = audible(shop, "catalog/products/" + urllib.parse.quote(asin), **about).get("product") or {}
            if p.get("title"):
                return shop, p
    f = db.row("SELECT duration FROM files WHERE item_id=? AND role='audio'", (it["id"],)) or {}
    minutes = (f.get("duration") or 0) / 60
    narrators = {w.strip().lower() for w in re.split(r"[,;/&]", own.get("narrator") or "") if w.strip()}
    for shop in SHOPS:
        ask = {"title": own.get("title") or it["title"], "num_results": 10, "products_sort_by": "Relevance", **about}
        if own.get("author"):
            ask["author"] = own["author"]
        good = []
        for p in audible(shop, "catalog/products", **ask).get("products") or []:
            if not same(books.clean(p.get("title"))[0], own.get("title") or it["title"]):
                continue
            off = abs((p.get("runtime_length_min") or 0) - minutes) / max(minutes, 1)
            reads = bool(narrators & {n.get("name", "").lower() for n in p.get("narrators") or []})
            if (reads and off < 0.15) or off < 0.02:
                good.append((not reads, off, len(good), p))
        if good:
            return shop, min(good)[3]
    return None, None


def fetch_book(it):
    m = meta_of(it)
    own = m.get("file") or {}
    shop, p = find_book(it, own)
    m.update({"looked": True, "none": not p})
    if not p:
        put_meta(it["id"], m)
        log("no match for the book", it["title"])
        return
    name, n = books.clean(p.get("title"))
    of = [s for s in p.get("series") or [] if s.get("title")]  # (a book can be in two: the one its title speaks of)
    series = next((s for s in of if s["title"].lower() in name.lower()), of[0] if of else None)
    if series:
        first = re.match(r"\d+(?:\.\d+)?", str(series.get("sequence") or ""))
        series = {"name": books.clean(series["title"])[0], "n": float(first.group(0)) if first else n or own.get("n")}
    stars = (p.get("rating") or {}).get("overall_distribution") or {}
    m.update({"src": "audible", "asin": p["asin"], "name": name, "series": series,
              "author": ", ".join(a["name"] for a in (p.get("authors") or [])[:3]) or None,
              "narrator": ", ".join(a["name"] for a in (p.get("narrators") or [])[:3]) or None,
              "summary": text(re.sub(r"</p>\s*<p>|<br\s*/?>", "\n\n", p.get("publisher_summary") or "")), "publisher": p.get("publisher_name"),
              "year": int(p["release_date"][:4]) if p.get("release_date") else None,
              "stars": round(stars["average_rating"], 1) if stars.get("average_rating") else None, "votes": stars.get("num_ratings")})
    f = db.row("SELECT duration, probe_json FROM files WHERE item_id=? AND role='audio'", (it["id"],))
    info = (audible(shop, "content/%s/metadata" % p["asin"], response_groups="chapter_info").get("content_metadata") or {}).get("chapter_info") or {}
    web = [{"start": c["start_offset_ms"] / 1000, "title": c.get("title") or ""} for c in info.get("chapters") or []]
    found = books.match_chapters(json.loads(f["probe_json"]).get("chapters") or [], f["duration"], web, (info.get("runtime_length_ms") or 0) / 1000)
    m["chapters"] = found
    pic = (p.get("product_images") or {}).get("1000")
    if pic and not m.get("cover"):
        m["cover"] = books.save_cover(DATA, it["id"], get(pic, binary=True))
        m["tint"] = books.tint(DATA, it["id"]) if m["cover"] else None
    put_meta(it["id"], m)
    log("book", it["title"], "->", name, p["asin"], "with chapter names" if found else "without chapter names")


# ---------- several pictures for a title's page
def has_backdrop(iid):
    return os.path.exists(os.path.join(DATA, "meta", iid, "backdrop.jpg"))


def pictures(force=()):
    """A film's background (its poster came alone), and a series' other backgrounds. Once for each title; one without any
    background is tried again a week later. Frames from the videos come on top: gallery.py."""
    for it in db.rows("""SELECT i.*, p.web_at FROM items i LEFT JOIN pictures p ON p.item_id=i.id
                         WHERE i.kind IN ('film','show') AND i.meta_json IS NOT NULL ORDER BY i.added_at DESC"""):
        iid, m, n = it["id"], meta_of(it), 0
        if iid not in force and it["web_at"] and (has_backdrop(iid) or time.time() - it["web_at"] < RETRY_AFTER):
            continue
        try:
            if it["kind"] == "film" and m.get("imdb") and (iid in force or not has_backdrop(iid)):
                pic = get("https://images.metahub.space/background/large/%s/img" % m["imdb"], binary=True)
                if pic and save_picture(pic, iid, "backdrop"):
                    m["backdrop"] = True
                    db.run("UPDATE items SET meta_json=? WHERE id=?", (json.dumps(m), iid))
            elif it["kind"] == "show" and m.get("tvmaze"):
                for bg in backgrounds(get("https://api.tvmaze.com/shows/%d/images" % m["tvmaze"]) or [])[1:gallery.MOST + 1]:
                    pic = get(bg["resolutions"]["original"]["url"], binary=True)
                    if pic and save_picture(pic, iid, "web-%d" % (n + 1)):
                        n += 1
            gallery.note(iid, "web", n)
        except Resting:
            raise
        except Exception as e:  # noqa: BLE001 - one title must not stop the others
            log("no pictures for now:", it["title"], e)


def server_frames():
    """Frames from the server's own files, while the drive is away (plugged in, its agent takes them from there)."""
    while not drive.connected() and gallery.frames_one(DATA, DATA, False):
        pass


# ---------- backgrounds and stills from the videos themselves, where the internet had none
def frames():
    for it in db.rows("SELECT * FROM items WHERE kind IN ('film','show') AND missing=0"):
        if os.path.exists(os.path.join(DATA, "meta", it["id"], "backdrop.jpg")):
            continue
        iid = it["id"]
        if it["kind"] == "show":
            ep = db.row("""SELECT i.id, i.stereo FROM items i JOIN files f ON f.item_id=i.id AND f.role='video'
                           WHERE i.parent_id=? AND f.status IN ('ok','converted') ORDER BY i.season, i.episode LIMIT 1""", (iid,))
            path, dur = video_of(ep["id"]) if ep else (None, None)
        else:
            path, dur = video_of(iid)
        if path and dur:
            ok = frame(path, dur * 0.3, iid, "backdrop", it["stereo"])
            if ok:
                m = meta_of(it)
                m["backdrop"] = True
                m.setdefault("v", VERSION)
                db.run("UPDATE items SET meta_json=? WHERE id=?", (json.dumps(m), iid))


# ---------- IMDb ratings (the public rating files)
def ratings(force=False):
    last = float(db.get_meta("imdb_ratings_at") or 0)
    if not force and time.time() - last < RATINGS_EVERY:
        return
    items = db.rows("SELECT id, kind, meta_json FROM items WHERE meta_json LIKE '%\"imdb\": \"tt%'")
    want = {meta_of(i)["imdb"]: i["id"] for i in items}
    shows = {meta_of(i)["imdb"]: i["id"] for i in items if i["kind"] == "show"}
    if not want:
        return
    # episodes: the show's IMDb id + season + number -> the episode's IMDb id
    if shows:
        eps = {(e["parent_id"], e["season"], e["episode"]): e["id"] for e in
               db.rows("SELECT id, parent_id, season, episode FROM items WHERE kind='episode'")}
        raw = get("https://datasets.imdbws.com/title.episode.tsv.gz", binary=True)
        for row in csv.reader(io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(raw)), encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE):
            if row[1] in shows and row[2].isdigit() and row[3].isdigit():
                eid = eps.get((shows[row[1]], int(row[2]), int(row[3])))
                if eid:
                    want[row[0]] = eid
    raw = get("https://datasets.imdbws.com/title.ratings.tsv.gz", binary=True)
    n = 0
    for row in csv.reader(io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(raw)), encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE):
        iid = want.get(row[0])
        if iid:
            it = db.row("SELECT meta_json FROM items WHERE id=?", (iid,))
            m = meta_of(it)
            m.update({"imdb": row[0], "imdb_rating": float(row[1]), "imdb_votes": int(row[2])})
            db.run("UPDATE items SET meta_json=? WHERE id=?", (json.dumps(m), iid))
            n += 1
    db.set_meta("imdb_ratings_at", time.time())
    log("IMDb ratings for", n, "titles")


def run(data, force_ids=(), everything=False):
    global DATA
    DATA = data
    db.open_db(os.path.join(data, "catfin.db"))
    req = os.path.join(data, "requests", "meta")
    if os.path.exists(req):
        os.remove(req)
    force_ids = set(force_ids)
    # (also what is gone but was started: it keeps its place on Home, so it gets its picture too)
    for it in db.rows("""SELECT * FROM items WHERE kind IN ('show','film','book') AND (missing=0 OR id IN
                         (SELECT COALESCE(i.parent_id, i.id) FROM state s JOIN items i ON i.id=s.item_id)) ORDER BY added_at"""):
        if not (everything or due(it, force_ids)):
            continue
        try:
            if it["kind"] == "show":
                fetch_show(it, force=everything or it["id"] in force_ids)
            elif it["kind"] == "book":
                fetch_book(it)
            else:
                fetch_film(it)
        except Exception as e:  # noqa: BLE001 - one title must not stop the others
            log("failed:", it["title"], e)
    try:
        pictures({i["id"] for i in db.rows("SELECT id FROM items")} if everything else force_ids)
    except Exception as e:  # noqa: BLE001
        log("pictures", "failed:" if not isinstance(e, Resting) else "later:", e)
    frames()
    for what, job in (("frames", server_frames), ("details", film_details), ("descriptions", film_stories), ("episodes", episodes_of_known_shows),
                      ("intro and recap times", lambda: segments.run(DATA, get))):
        try:
            job()
        except Exception as e:  # noqa: BLE001 - one part must not stop the others
            log(what, "failed:" if not isinstance(e, Resting) else "later:", e)
    try:
        ratings(force=everything or bool(force_ids))
    except Exception as e:  # noqa: BLE001
        log("ratings failed:", e)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Catfin's posters, descriptions and ratings")
    ap.add_argument("--config", default="/etc/catfin/config.json")
    ap.add_argument("--data")
    ap.add_argument("--refresh", action="append", default=[], help="an item id to fetch again (repeatable)")
    ap.add_argument("--all", action="store_true", help="fetch everything again")
    a = ap.parse_args(argv)
    conf = {"data": DATA}
    if os.path.isfile(a.config):
        with open(a.config, encoding="utf-8") as f:
            conf.update(json.load(f))
    return run(a.data or conf["data"], a.refresh, a.all)


if __name__ == "__main__":
    sys.exit(main())
