"""SQLite storage: schema, connection handling and small query helpers.

Design notes (interview talking points):
- One file database in WAL mode: readers never block the single writer, so the API
  stays responsive while the ingestion worker writes.
- `books.file_hash` (SHA-256 of the file) is UNIQUE: re-scanning is idempotent, and a
  renamed or moved file is recognised as the same book instead of a duplicate.
- `books_fts` is an FTS5 inverted index (BM25 ranking) over the searchable text.
  We keep it in sync from code (delete + insert per book) because it mixes
  columns from two tables (books + characters).
- Embeddings are stored as float32 BLOBs in `chunks`; search loads them into a
  NumPy matrix. Exact search is fine at personal-library scale.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from .config import settings

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS books (
    id           INTEGER PRIMARY KEY,
    file_hash    TEXT NOT NULL UNIQUE,
    path         TEXT NOT NULL,
    format       TEXT NOT NULL CHECK (format IN ('epub', 'pdf')),
    size_bytes   INTEGER NOT NULL,
    mtime        REAL NOT NULL,
    title        TEXT NOT NULL,
    author       TEXT,
    description  TEXT,
    genre        TEXT,
    subjects     TEXT,              -- JSON list from Open Library
    year         INTEGER,
    page_count   INTEGER,
    toc          TEXT,              -- JSON list of {title, href|page, level}
    has_cover    INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'discovered',  -- discovered > parsed > enriched > indexed | error
    error        TEXT,
    added_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_books_author ON books(author);
CREATE INDEX IF NOT EXISTS idx_books_genre  ON books(genre);
CREATE INDEX IF NOT EXISTS idx_books_path   ON books(path);

CREATE TABLE IF NOT EXISTS characters (
    book_id  INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    name     TEXT NOT NULL,
    mentions INTEGER NOT NULL,
    PRIMARY KEY (book_id, name)
);

CREATE TABLE IF NOT EXISTS chunks (
    id        INTEGER PRIMARY KEY,
    book_id   INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    kind      TEXT NOT NULL CHECK (kind IN ('summary', 'text')),
    text      TEXT NOT NULL,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS idx_chunks_book ON chunks(book_id);

CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
    title, author, genre, characters, description,
    tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS highlights (
    id         INTEGER PRIMARY KEY,
    book_id    INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    locator    TEXT NOT NULL,   -- EPUB: CFI range. PDF: JSON {page, rects}
    text       TEXT NOT NULL,
    color      TEXT NOT NULL DEFAULT 'yellow',
    note       TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_highlights_book ON highlights(book_id);

CREATE TABLE IF NOT EXISTS bookmarks (
    id         INTEGER PRIMARY KEY,
    book_id    INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    locator    TEXT NOT NULL,   -- EPUB: CFI. PDF: page number
    label      TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (book_id, locator)
);

CREATE TABLE IF NOT EXISTS progress (
    book_id    INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
    locator    TEXT NOT NULL,
    percent    REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Cache for external API responses (Open Library). Saves quota and makes re-runs instant.
CREATE TABLE IF NOT EXISTS api_cache (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_local = threading.local()
_write_lock = threading.Lock()  # SQLite allows one writer at a time; serialise in-process writers.


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_conn(path: str | None = None) -> sqlite3.Connection:
    """One connection per thread (sqlite3 connections should not be shared across threads)."""
    path = path or str(settings.db_path)
    conns = getattr(_local, "conns", None)
    if conns is None:
        conns = _local.conns = {}
    if path not in conns:
        conns[path] = _connect(path)
    return conns[path]


# Columns added after the first release: (table, column, definition). Added if missing.
MIGRATIONS = [
    ("books", "genre_manual", "INTEGER NOT NULL DEFAULT 0"),  # 1 = genre set by the reader; keep it
]


def init_db(path: str | None = None) -> None:
    conn = get_conn(path)
    conn.executescript(SCHEMA)
    for table, column, definition in MIGRATIONS:
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


@contextmanager
def write_tx(path: str | None = None) -> Iterator[sqlite3.Connection]:
    """A short write transaction, serialised with a lock."""
    conn = get_conn(path)
    with _write_lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def row_to_book(row: sqlite3.Row) -> dict[str, Any]:
    book = dict(row)
    for key in ("subjects", "toc"):
        if book.get(key):
            book[key] = json.loads(book[key])
    book["has_cover"] = bool(book.get("has_cover"))
    return book


def reindex_fts(conn: sqlite3.Connection, book_id: int) -> None:
    """Rebuild the full-text row for one book (call inside a write transaction)."""
    book = conn.execute(
        "SELECT title, author, genre, description FROM books WHERE id = ?", (book_id,)
    ).fetchone()
    names = conn.execute(
        "SELECT name FROM characters WHERE book_id = ? ORDER BY mentions DESC", (book_id,)
    ).fetchall()
    conn.execute("DELETE FROM books_fts WHERE rowid = ?", (book_id,))
    if book is None:
        return
    conn.execute(
        "INSERT INTO books_fts(rowid, title, author, genre, characters, description) VALUES (?,?,?,?,?,?)",
        (
            book_id,
            book["title"] or "",
            book["author"] or "",
            book["genre"] or "",
            " ".join(r["name"] for r in names),
            book["description"] or "",
        ),
    )


def cache_get(key: str) -> Any | None:
    row = get_conn().execute("SELECT value FROM api_cache WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else None


def cache_put(key: str, value: Any) -> None:
    with write_tx() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO api_cache(key, value) VALUES (?, ?)", (key, json.dumps(value))
        )
