"""Audiobooks (books.py and their lookup in catfin_meta.py) with made-up books: no ffmpeg, no internet."""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))

import books  # noqa: E402
import catfin  # noqa: E402
import catfin_meta  # noqa: E402
import db  # noqa: E402
import drive  # noqa: E402
import library  # noqa: E402
import state  # noqa: E402

HOUR = 3600.0


class Names(unittest.TestCase):
    def test_titles_and_numbers(self):
        for raw, want in {"Stone Harbour, Book 2 (Unabridged)": ("Stone Harbour", 2), "Stone Harbour [MP3] - Unabridged": ("Stone Harbour", None),
                          "Stone Harbour (Unabr": ("Stone Harbour", None), "Part 7": ("Part 7", None), "(Untitled)": ("(Untitled)", None)}.items():
            self.assertEqual(books.clean(raw), want, raw)
        self.assertEqual(books.from_name("set/03 - Ann Author - Stone Harbour.m4b"), {"title": "Stone Harbour", "author": "Ann Author", "n": 3})
        self.assertEqual(books.from_name("7305")["title"], "7305")  # a number is a title too

    def test_chapter_names(self):
        for raw, want in {"7: The Lamp": (7, "The Lamp"), "Chapter 7 - The Lamp": (7, "The Lamp"), "007": (7, ""), "": (4, ""), "Credits": (None, "Credits")}.items():
            self.assertEqual(books.chapter_name(raw, 3), want, raw)


class Colour(unittest.TestCase):
    def test_the_strongest_colour_made_dark(self):
        r, g, b = (int(books.shade(bytes([20, 60, 200] * 30 + [128, 128, 128] * 300))[i:i + 2], 16) for i in (1, 3, 5))
        self.assertTrue(b > r and b > g and b < 60, (r, g, b))
        self.assertEqual(books.shade(bytes([90, 90, 90] * 50)), "#17171a")


class Chapters(unittest.TestCase):
    WEB = [{"start": 0, "title": "Opening"}, {"start": 30, "title": "The Lamp"}, {"start": 1030, "title": "The Boat"}, {"start": 2530, "title": "The Storm"}]

    def test_names_laid_over_a_shifted_list(self):
        own = [{"start": s, "title": ""} for s in (0, 1018, 2518)]  # 12 s cut off in front, the opening in chapter one
        self.assertEqual([c["title"] for c in books.match_chapters(own, 3988, self.WEB, 4000)], ["The Lamp", "The Boat", "The Storm"])

    def test_another_recording_gives_nothing(self):
        own = [{"start": s, "title": ""} for s in (0, 400, 1700, 3100)]
        self.assertIsNone(books.match_chapters(own, 3900, self.WEB, 4000))
        self.assertIsNone(books.match_chapters([], 3000, self.WEB, 4000))
        self.assertEqual(len(books.match_chapters([], 3995, self.WEB, 4000)), 4)  # none of its own, but as long


class WithBooks(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        db.open_db(os.path.join(self.d, "catfin.db"))
        self.addCleanup(db.close)
        self.inside = {"duration": 10 * HOUR, "codec": "aac", "channels": 1, "picture": False, "tags": {"title": "Stone Harbour", "artist": "Ann Author", "composer": "Rhea Reader"},
                       "chapters": [{"start": 0.0, "title": "1"}, {"start": 5 * HOUR, "title": "2"}]}
        self.joined = []
        for p in (mock.patch.object(books, "read", lambda path: self.read(path)), mock.patch.object(books, "join", lambda *a: self.joined.append(a[2]))):
            p.start()
            self.addCleanup(p.stop)

    def read(self, path):
        if "broken" in path:
            raise ValueError("no sound in this file")
        return self.inside

    def put(self, *rels):
        for rel in rels:
            path = os.path.join(self.d, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"0123456789" * 100)

    def one(self):
        self.put("books/Stone Harbour.m4b")
        books.scan(self.d)
        return books.all_books("ann")[0]


class Folder(WithBooks):
    def test_what_is_a_book(self):
        self.put("books/set/One.m4b", "books/set/Two.m4b", "books/Long/CD2/01.mp3", "books/Long/CD1/10.mp3", "books/Long/CD1/9.mp3", "books/Long/cover.jpg", "books/Loose.mp3")
        found = {b["rel"]: b["parts"] for b in books.find(os.path.join(self.d, "books"))}
        self.assertEqual(found, {"set/One.m4b": ["set/One.m4b"], "set/Two.m4b": ["set/Two.m4b"], "Loose.mp3": ["Loose.mp3"],
                                 "Long": ["Long/CD1/9.mp3", "Long/CD1/10.mp3", "Long/CD2/01.mp3"]})

    def test_scan_reads_once_and_one_broken_book_stops_nothing(self):
        self.put("books/a broken.m4b", "books/Stone Harbour.m4b", "books/Parts/1.mp3", "books/Parts/2.mp3")
        books.scan(self.d)
        self.assertEqual({b["status"] for b in books.all_books("ann")}, {"ok", "failed"})
        self.assertEqual(len(self.joined), 1)
        self.assertEqual(books._file(db.hid("book:parts"))["duration"], 20 * HOUR)
        with mock.patch.object(books, "read", side_effect=AssertionError("read again")):
            books.scan(self.d)

    def test_videos_and_books_leave_each_other_alone(self):
        book = self.one()
        self.put("library/Quiet Water (2019).mkv")
        with mock.patch.object(library.probe, "ffprobe", return_value={"streams": [], "format": {}}):
            library.scan(self.d)
        books.scan(self.d)
        self.assertEqual({r["kind"]: r["missing"] for r in db.rows("SELECT kind, missing FROM items")}, {"book": 0, "film": 0})
        self.assertEqual([b["id"] for b in books.all_books("ann")], [book["id"]])
        self.assertNotIn(book["id"], json.dumps(state.home("ann")))
        self.assertIsNone(state.item_view("ann", book["id"]))

    def test_a_moved_book_keeps_its_place_and_a_gone_one_leaves(self):
        book = self.one()
        state.save_progress("ann", book["id"], 2 * HOUR, 10 * HOUR, "Phone")
        self.put("books/Ann Author/Stone Harbour.m4b")
        os.remove(os.path.join(self.d, "books", "Stone Harbour.m4b"))
        books.scan(self.d)
        again = books.all_books("ann")
        self.assertEqual([(b["id"], b["position"]) for b in again], [(book["id"], 2 * HOUR)])
        shutil.rmtree(os.path.join(self.d, "books"))
        books.scan(self.d)
        self.assertEqual(books.all_books("ann"), [])


class Place(WithBooks):
    def test_finished_only_at_the_very_end(self):
        iid = self.one()["id"]
        state.save_progress("ann", iid, 9.5 * HOUR, 10 * HOUR, "Phone")  # (95 %: a film would be over)
        b = books.view("ann", iid)
        self.assertEqual((b["watched"], b["started"], b["position"]), (False, True, 9.5 * HOUR))
        self.assertEqual([x["id"] for x in books.listening("ann")], [iid])
        self.assertEqual(books.listening("bob"), [])
        state.save_progress("ann", iid, 10 * HOUR - 60, 10 * HOUR, "Phone")
        self.assertTrue(books.view("ann", iid)["watched"])
        self.assertEqual(books.listening("ann"), [])

    def test_bookmarks(self):
        iid = self.one()["id"]
        mark = {"id": "abcdefgh1", "position": 100, "note": ""}
        books.set_bookmark("ann", iid, mark)
        books.set_bookmark("ann", iid, {**mark, "note": "the boat"})  # sent again: still one
        self.assertEqual([(m["position"], m["note"]) for m in books.bookmarks("ann", iid)], [(100, "the boat")])
        books.set_bookmark("bob", iid, {"id": "abcdefgh1", "delete": True})
        self.assertEqual(len(books.bookmarks("ann", iid)), 1)  # not Bob's to delete
        books.set_bookmark("ann", iid, {"id": "abcdefgh1", "delete": True})
        self.assertEqual(books.bookmarks("ann", iid), [])
        self.assertRaises(ValueError, books.set_bookmark, "ann", iid, {"id": "../x"})
        self.assertRaises(KeyError, books.set_bookmark, "ann", "0" * 16, mark)

    def test_time_listened_adds_up_per_day(self):
        iid = self.one()["id"]
        for seconds, day in ((60, "2031-01-01"), (30, "2031-01-01"), (10, "2031-01-02"), (-5, "2031-01-02"), (50, "yesterday"), (None, "2031-01-02")):
            books.heard("ann", iid, seconds, day)
        self.assertEqual(books.listened("ann"), {"days": {"2031-01-01": 90, "2031-01-02": 10}, "heard": 100})


class OverHttp(WithBooks):
    def ask(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.request(method, path, json.dumps(body) if body is not None else None, {"X-Catfin": "1", "Content-Type": "application/json", **(headers or {})})
        r = c.getresponse()
        return r.status, r.read(), r

    def test_the_routes(self):
        book = self.one()
        os.makedirs(os.path.join(self.d, "meta", book["id"]))
        self.put("meta/%s/cover.jpg" % book["id"])
        with mock.patch.dict(catfin.CONF, {"data": self.d, "dev": True}):
            srv = ThreadingHTTPServer(("127.0.0.1", 0), catfin.Handler)
            self.port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            status, part, r = self.ask("GET", "/media/" + book["file_id"], headers={"Range": "bytes=5-9"})
            self.assertEqual((status, part, r.getheader("Content-Type")), (206, b"56789", "audio/mp4"))
            self.assertEqual(self.ask("GET", "/art/%s/cover.jpg" % book["id"])[0], 200)
            status, body, _ = self.ask("POST", "/api/progress", {"item": book["id"], "position": 2 * HOUR, "duration": 10 * HOUR, "device": "Phone", "heard": 15, "day": "2031-01-01"})
            self.assertEqual(status, 200, body)
            self.assertEqual(self.ask("POST", "/api/bookmark", {"item": book["id"], "id": "abcdefgh1", "position": 5})[0], 200)
            view = json.loads(self.ask("GET", "/api/item/" + book["id"])[1])
            self.assertEqual((view["kind"], view["position"], len(view["bookmarks"]), len(view["chapters"])), ("book", 2 * HOUR, 1, 2))
            self.assertEqual(json.loads(self.ask("GET", "/api/books")[1])["heard"], 15)
            self.assertEqual([b["id"] for b in json.loads(self.ask("GET", "/api/home")[1])["listening"]], [book["id"]])


class Lookup(WithBooks):
    def product(self, **more):
        return {"asin": "B000000001", "title": "Stone Harbour, Book 2", "runtime_length_min": 602, "narrators": [{"name": "Rhea Reader"}], "authors": [{"name": "Ann Author"}],
                "series": [{"title": "All Harbours", "sequence": "9"}, {"title": "Stone Harbour", "sequence": "2"}], "publisher_summary": "<p>A harbour.</p>", **more}

    def look(self, products):
        book = self.one()

        def get(url, binary=False):
            if "/metadata" in url:
                return {"content_metadata": {"chapter_info": {"runtime_length_ms": 36000000, "chapters": [{"start_offset_ms": 0, "title": "The Lamp"}, {"start_offset_ms": 18000000, "title": "The Boat"}]}}}
            return {"products": products}
        with mock.patch.object(catfin_meta, "get", get), mock.patch.object(catfin_meta, "overrides", lambda: {}), mock.patch.object(catfin_meta, "log", lambda *a: None):
            catfin_meta.fetch_book(db.row("SELECT * FROM items WHERE id=?", (book["id"],)))
        return books.view("ann", book["id"])

    def test_series_summary_and_chapter_names(self):
        b = self.look([self.product()])
        self.assertEqual((b["series"], b["title"], b["summary"]), ({"name": "Stone Harbour", "n": 2.0}, "Stone Harbour", "A harbour."))
        self.assertEqual([c["title"] for c in b["chapters"]], ["The Lamp", "The Boat"])

    def test_another_reading_of_the_same_book_is_not_it(self):
        b = self.look([self.product(narrators=[{"name": "Someone Else"}], runtime_length_min=500)])
        self.assertEqual((b["series"], [c["n"] for c in b["chapters"]]), (None, [1, 2]))


if __name__ == "__main__":
    unittest.main()
