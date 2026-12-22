"""The picture and description lookup (catfin_meta.py) with made-up sites: it asks little, stops when a site says so, and
keeps what it already has."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))

import catfin_meta as meta  # noqa: E402
import db  # noqa: E402
import drive  # noqa: E402
import gallery  # noqa: E402
import segments  # noqa: E402

FILMS = {"Quiet Water": "tt0000001", "Glass Orchard": "tt0000002", "Paper Boats": "tt0000003"}


class Answer:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Sites:
    """Stands in for urlopen: IMDb's suggestions, its pictures, Wikidata and Wikipedia."""

    def __init__(self):
        self.asked, self.refuse = [], {}

    def __call__(self, req, timeout=None):
        url = req.full_url
        host = urllib.parse.urlsplit(url).hostname
        self.asked.append(host)
        if host in self.refuse:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": self.refuse[host]}, None)
        if host == "query.wikidata.org":
            q = urllib.parse.unquote(url)
            return Answer(json.dumps({"results": {"bindings": [
                {"imdb": {"value": i}, "rt": {"value": "9%d%%" % n}, "genreLabel": {"value": "drama film"},
                 "article": {"value": "https://en.wikipedia.org/wiki/" + t.replace(" ", "_")}}
                for n, (t, i) in enumerate(FILMS.items()) if i in q]}}).encode())
        if host == "en.wikipedia.org":
            return Answer(json.dumps({"extract": "A film about water."}).encode())
        if "imdb" in host:
            return Answer(json.dumps({"d": [{"id": i, "l": t, "y": 2019, "q": "feature", "i": {"imageUrl": "https://pictures.example/a._V1_.jpg"}}
                                            for t, i in FILMS.items()]}).encode())
        return Answer(b"picture")


class Lookup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.data)
        db.open_db(os.path.join(self.data, "catfin.db"))
        shelf = os.path.join(self.tmp, "shelf")
        for t in FILMS:
            os.makedirs(os.path.join(shelf, t))
            open(os.path.join(shelf, t, t + " (2019).mkv"), "wb").close()
        drive.catalogue(shelf)
        self.sites = Sites()
        for p in (mock.patch.object(meta.urllib.request, "urlopen", self.sites), mock.patch.object(meta, "time", mock.Mock(wraps=time, sleep=lambda s: None)),
                  mock.patch.object(meta, "save_picture", lambda *a, **k: True), mock.patch.object(meta, "ratings", lambda **k: None),
                  mock.patch.object(meta, "log", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def films(self):
        return [json.loads(r["meta_json"] or "{}") for r in db.rows("SELECT meta_json FROM items WHERE kind='film'")]

    def test_one_question_for_all_films(self):
        meta.run(self.data)
        self.assertEqual(self.sites.asked.count("query.wikidata.org"), 1)
        for m in self.films():
            self.assertTrue(m["poster"])
            self.assertEqual(m["genres"], ["Drama"])
            self.assertEqual(m["summary"], "A film about water.")
        before = len(self.sites.asked)
        meta.run(self.data)  # everything is known: nothing more is asked
        self.assertEqual(len(self.sites.asked), before)

    def test_a_refusal_is_kept_to_and_the_posters_stay(self):
        self.sites.refuse["query.wikidata.org"] = "60"
        meta.run(self.data)
        self.assertEqual(self.sites.asked.count("query.wikidata.org"), 1)  # no second try
        self.assertTrue(all(m["poster"] for m in self.films()))
        for _ in range(5):
            meta.run(self.data)
        self.assertEqual(self.sites.asked.count("query.wikidata.org"), 1)  # left alone, over runs
        until = float(db.get_meta("rest_until:query.wikidata.org"))
        self.assertGreater(until - time.time(), 29 * 60)
        # half an hour later: refused again, so twice as long; then it answers and all is well
        db.set_meta("rest_until:query.wikidata.org", 0)
        db.set_meta("asked_at:query.wikidata.org", 0)
        meta.run(self.data)
        self.assertGreater(float(db.get_meta("rest_until:query.wikidata.org")) - time.time(), 59 * 60)
        self.sites.refuse.clear()
        db.set_meta("rest_until:query.wikidata.org", 0)
        db.set_meta("asked_at:query.wikidata.org", 0)
        meta.run(self.data)
        self.assertTrue(all(m["genres"] for m in self.films()))
        self.assertEqual(db.get_meta("rest_count:query.wikidata.org"), "0")

    def test_a_film_gets_its_background_without_its_file(self):
        meta.run(self.data)
        self.assertEqual(self.sites.asked.count("images.metahub.space"), len(FILMS))
        self.assertTrue(all(m["backdrop"] is True for m in self.films()))

    def test_a_background_that_failed_comes_with_the_next_run(self):
        self.sites.refuse["images.metahub.space"] = "60"
        meta.run(self.data)
        self.assertEqual(self.sites.asked.count("images.metahub.space"), 1)
        self.assertTrue(all(m["poster"] and m["genres"] for m in self.films()))  # the rest went on
        self.sites.refuse.clear()
        db.set_meta("rest_until:images.metahub.space", 0)
        meta.run(self.data)
        self.assertTrue(all(m["backdrop"] is True for m in self.films()))

    def test_a_show_gets_its_other_backgrounds(self):
        def bg(n, width, main=False, kind="background"):
            return {"type": kind, "main": main, "resolutions": {"original": {"url": "https://pictures.example/%d.jpg" % n, "width": width}}}
        images = [bg(1, 800), bg(2, 1920), bg(3, 1280, main=True), bg(4, 900, kind="poster")] + [bg(n, 1000) for n in range(5, 20)]
        self.assertEqual([b["resolutions"]["original"]["url"][-5] for b in meta.backgrounds(images)[:2]], ["3", "2"])
        db.run("""INSERT INTO items (id, kind, key, title, sort_title, added_at, meta_json) VALUES ('00000000000000aa','show','k','Tin Harbour','tin harbour',1,?)""",
               (json.dumps({"v": 1, "tvmaze": 7}),))
        asked = []

        def get(url, **k):
            asked.append(url)
            return b"picture" if k.get("binary") else images
        meta.DATA = self.data
        with mock.patch.object(meta, "get", get):
            meta.pictures()
            n = len(asked)
            meta.pictures()
        self.assertEqual(len(asked), n)
        self.assertNotIn("https://pictures.example/3.jpg", asked)  # (it is the page's big picture already)
        self.assertEqual(gallery.addresses("00000000000000aa"), ["/art/00000000000000aa/web-%d.jpg" % i for i in range(1, gallery.MOST + 1)])

    def test_frames_come_from_the_drive(self):
        made, root = [], os.path.join(self.tmp, "shelf")

        def shot(path, at, out, width, stereo=None):
            made.append((path, at))
            with open(out, "wb") as f:
                f.write(b"x" * (10 + len(made) % 5))
            return True
        db.run("UPDATE drive_files SET duration=1000")
        with mock.patch.object(gallery, "shot", shot):
            self.assertFalse(gallery.frames_one(self.data, root, True, stop=lambda: True))  # a copy comes first
            self.assertEqual(made, [])
            while gallery.frames_one(self.data, root, True):
                pass
        self.assertEqual(len(made), gallery.TRIES * len(FILMS))
        self.assertTrue(all(os.path.isfile(p) and 80 <= at < 600 for p, at in made))
        for f in db.rows("SELECT id FROM items WHERE kind='film'"):
            self.assertEqual(len(gallery.addresses(f["id"])), gallery.MOST)
            self.assertEqual(len(os.listdir(os.path.join(self.data, "meta", f["id"]))), gallery.MOST)

    def test_a_series_shows_only_its_first_season(self):
        files = [{"season": s, "path": "%d-%d" % (s, e), "duration": 1000, "stereo": None} for s in (1, 2) for e in range(1, 11)]
        self.assertEqual({f["path"] for f, _ in gallery.spots(files)}, {"1-%d" % e for e in range(1, 11)})
        self.assertTrue(all(80 <= at < 600 for _, at in gallery.spots(files)))

    def test_intro_times_stop_at_the_first_refusal(self):
        calls = []

        def get(url, **k):
            calls.append(url)
            raise meta.Resting("not now")
        eps = [{"id": "e%d" % i, "imdb": "tt9", "season": 1, "episode": i, "duration": 100, "rel_path": None} for i in range(1, 9)]
        with mock.patch.object(segments, "log", lambda *a: None):
            segments.fetch_online(get, eps)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
