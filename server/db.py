"""The database: the library, the drive's remembered list and the queue of picks, per-person state, ratings, and the
shows kept ready (keep.py); for the audiobooks (books.py) also bookmarks and the time listened.
SQLite, one connection per thread, WAL."""
import hashlib
import os
import sqlite3
import threading
import time

SCHEMA_VERSION = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, parent_id TEXT, key TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
  sort_title TEXT NOT NULL, season INTEGER, episode INTEGER, episode_title TEXT, year INTEGER, stereo TEXT,
  added_at REAL NOT NULL, missing INTEGER NOT NULL DEFAULT 0, meta_json TEXT);
CREATE INDEX IF NOT EXISTS items_parent ON items(parent_id, season, episode);
CREATE TABLE IF NOT EXISTS files (
  id TEXT PRIMARY KEY, item_id TEXT NOT NULL, rel_path TEXT NOT NULL UNIQUE, role TEXT NOT NULL, size INTEGER,
  mtime REAL, container TEXT, vcodec TEXT, acodec TEXT, width INTEGER, height INTEGER, duration REAL,
  probe_json TEXT, status TEXT NOT NULL DEFAULT 'new', progress REAL, play_path TEXT, mime TEXT, error TEXT,
  probed_at REAL);
CREATE INDEX IF NOT EXISTS files_item ON files(item_id);
CREATE TABLE IF NOT EXISTS state (
  user TEXT NOT NULL, item_id TEXT NOT NULL, position REAL NOT NULL DEFAULT 0, duration REAL,
  watched INTEGER NOT NULL DEFAULT 0, watched_at REAL, updated_at REAL NOT NULL, device TEXT,
  PRIMARY KEY (user, item_id));
CREATE TABLE IF NOT EXISTS ratings (
  user TEXT NOT NULL, item_id TEXT NOT NULL, rating INTEGER NOT NULL, updated_at REAL NOT NULL,
  PRIMARY KEY (user, item_id));
CREATE TABLE IF NOT EXISTS drive_files (
  rel_path TEXT PRIMARY KEY, item_id TEXT, role TEXT NOT NULL, size INTEGER, mtime REAL, present INTEGER NOT NULL DEFAULT 1,
  seen_at REAL, duration REAL, vcodec TEXT, acodec TEXT, container TEXT, probed_at REAL, error TEXT);
CREATE INDEX IF NOT EXISTS drive_files_item ON drive_files(item_id);
CREATE TABLE IF NOT EXISTS wanted (
  rel_path TEXT PRIMARY KEY, item_id TEXT, size INTEGER, status TEXT NOT NULL, bytes_done INTEGER NOT NULL DEFAULT 0,
  message TEXT, requested_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS track_prefs (
  group_id TEXT PRIMARY KEY, audio TEXT, subs TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS segments (
  item_id TEXT PRIMARY KEY, local TEXT, local_tried TEXT, local_at REAL, online TEXT, online_at REAL, result TEXT);
CREATE TABLE IF NOT EXISTS pictures (item_id TEXT PRIMARY KEY, web INTEGER, web_at REAL, frames INTEGER, frames_at REAL);
CREATE TABLE IF NOT EXISTS keep_ready (show_id TEXT PRIMARY KEY, on_at REAL);
CREATE TABLE IF NOT EXISTS keep_picks (item_id TEXT PRIMARY KEY, show_id TEXT, at REAL);
CREATE TABLE IF NOT EXISTS bookmarks (
  id TEXT PRIMARY KEY, user TEXT NOT NULL, item_id TEXT NOT NULL, position REAL NOT NULL, note TEXT, made_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS heard (
  user TEXT NOT NULL, day TEXT NOT NULL, item_id TEXT NOT NULL, seconds REAL NOT NULL, PRIMARY KEY (user, day, item_id));
DROP TABLE IF EXISTS import_files;
DROP TABLE IF EXISTS import_jobs;
DROP TABLE IF EXISTS copied;
"""

_local = threading.local()
PATH = None


def hid(text):
    """A stable 16-hex id for a key or a path."""
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def open_db(path):
    """Sets the database file for this process and makes sure the schema is there."""
    global PATH
    PATH = path
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    c = conn()
    c.executescript(SCHEMA)
    c.execute("INSERT INTO meta VALUES ('schema_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (str(SCHEMA_VERSION),))
    c.commit()
    return c


def conn():
    c = getattr(_local, "c", None)
    if c is None or getattr(_local, "path", None) != PATH:
        c = sqlite3.connect(PATH, timeout=30, isolation_level=None, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        c.execute("PRAGMA synchronous=NORMAL")
        _local.c, _local.path = c, PATH
    return c


def close():
    """Closes this thread's connection. A thread that ends must call it: Python 3.14 frees a finished thread's
    connection only at the garbage collector's rare full pass, and the open files piled up until the server could
    open nothing."""
    c = getattr(_local, "c", None)
    _local.c = None
    if c is not None:
        try:
            c.close()
        except sqlite3.Error:
            pass


# Several processes share the database (the server with its converter, the drive agent, the pictures job). SQLite
# lets one write at a time; a statement that still finds it busy after the busy timeout, or that SQLite refuses at
# once (a stale read snapshot), is tried again here for up to a minute instead of failing (otherwise the converter
# can give up with "database is locked" while the drive agent is copying, and mark a good episode as broken).
LOCK_WAIT = 60


def _retry(fn):
    t0 = time.monotonic()
    while True:
        try:
            return fn()
        except sqlite3.OperationalError as e:
            if not any(w in str(e).lower() for w in ("locked", "busy")) or time.monotonic() - t0 > LOCK_WAIT:
                raise
            time.sleep(0.2)


def _query(sql, args, one):
    cur = conn().execute(sql, args)
    try:
        return cur.fetchone() if one else cur.fetchall()
    finally:
        cur.close()  # never leave a read open on this connection


def rows(sql, args=()):
    return [dict(r) for r in _retry(lambda: _query(sql, args, False))]


def row(sql, args=()):
    r = _retry(lambda: _query(sql, args, True))
    return dict(r) if r else None


def run(sql, args=()):
    return _retry(lambda: conn().execute(sql, args))


def get_meta(key, default=None):
    r = row("SELECT value FROM meta WHERE key=?", (key,))
    return r["value"] if r else default


def set_meta(key, value):
    run("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def now():
    return time.time()
