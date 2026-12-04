"""SQLite storage. One file in the data folder holds everything."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS scrobbles (
    ts INTEGER NOT NULL,
    artist TEXT NOT NULL,
    album TEXT NOT NULL,
    track TEXT NOT NULL,
    PRIMARY KEY (ts, artist, track)
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS album_info (
    artist_n TEXT, album_n TEXT,
    track_count INTEGER,          -- NULL when Last.fm had no tracklist
    tracks_json TEXT,
    fetched_at INTEGER,
    PRIMARY KEY (artist_n, album_n)
);
CREATE TABLE IF NOT EXISTS overrides (
    kind TEXT,                    -- 'album' or 'track'
    artist_n TEXT,
    raw_n TEXT,                   -- folded raw name, release tags NOT stripped
    target TEXT,                  -- key to group under
    PRIMARY KEY (kind, artist_n, raw_n)
);
CREATE TABLE IF NOT EXISTS dismissed (
    artist_n TEXT, album_n TEXT,
    PRIMARY KEY (artist_n, album_n)
);
CREATE TABLE IF NOT EXISTS discogs_match (
    artist_n TEXT, album_n TEXT,
    data_json TEXT,
    chosen_release_id INTEGER,    -- user's pick, overrides the suggestion
    fetched_at INTEGER,
    PRIMARY KEY (artist_n, album_n)
);
CREATE TABLE IF NOT EXISTS discogs_collection (
    release_id INTEGER PRIMARY KEY,
    master_id INTEGER,
    artist TEXT, title TEXT,
    artist_n TEXT, album_n TEXT
);
CREATE TABLE IF NOT EXISTS discogs_wants (
    release_id INTEGER PRIMARY KEY,
    master_id INTEGER,
    artist TEXT, title TEXT, year INTEGER, format TEXT, thumb TEXT,
    date_added TEXT, notes TEXT,
    artist_n TEXT, album_n TEXT
);
CREATE TABLE IF NOT EXISTS priority (
    release_id INTEGER PRIMARY KEY,
    added_at INTEGER,
    note TEXT
);
CREATE TABLE IF NOT EXISTS market (
    release_id INTEGER PRIMARY KEY,
    lowest REAL, currency TEXT, num_for_sale INTEGER,
    fetched_at INTEGER
);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(album_info)")}
        if "names_json" not in cols:  # added in v0.2: ordered display names + where they came from
            self.conn.execute("ALTER TABLE album_info ADD COLUMN names_json TEXT")
            self.conn.execute("ALTER TABLE album_info ADD COLUMN source TEXT")
        self.conn.commit()

    def q(self, sql: str, params=()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params=()):
        rows = self.q(sql, params)
        return rows[0] if rows else None

    def x(self, sql: str, params=()) -> None:
        with self._lock:
            self.conn.execute(sql, params)
            self.conn.commit()

    def many(self, sql: str, rows) -> int:
        with self._lock:
            cur = self.conn.executemany(sql, rows)
            self.conn.commit()
            return cur.rowcount

    def get(self, key: str, default=None):
        row = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value) -> None:
        self.x(
            "INSERT INTO kv(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )
