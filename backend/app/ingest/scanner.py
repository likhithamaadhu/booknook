"""Step 1 of ingestion: find book files and decide which ones need work.

Change detection is two-level, the same idea rsync and git use:
1. Cheap check: (path, size, mtime) unchanged since last scan -> skip, no file read.
2. Expensive check: SHA-256 of the content. Same hash at a new path = the file was
   moved or renamed, so we update the path and keep highlights, bookmarks and progress.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from ..db import get_conn, write_tx

log = logging.getLogger(__name__)

SUPPORTED = {".epub": "epub", ".pdf": "pdf"}


@dataclass
class FoundFile:
    path: Path
    format: str
    size: int
    mtime: float


def iter_book_files(dirs: Iterable[Path]) -> Iterator[FoundFile]:
    for root in dirs:
        if not root.exists():
            log.warning("Library folder does not exist: %s", root)
            continue
        for p in root.rglob("*"):
            fmt = SUPPORTED.get(p.suffix.lower())
            if fmt and p.is_file() and not p.name.startswith("."):
                st = p.stat()
                yield FoundFile(p.resolve(), fmt, st.st_size, st.st_mtime)


def sha256_file(path: Path, block: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(block):
            h.update(chunk)
    return h.hexdigest()


def scan(dirs: Iterable[Path]) -> list[int]:
    """Register new/changed files. Returns ids of books that need (re)processing."""
    conn = get_conn()
    todo: list[int] = []
    seen_paths: set[str] = set()

    for f in iter_book_files(dirs):
        seen_paths.add(str(f.path))
        existing = conn.execute(
            "SELECT id, size_bytes, mtime, status FROM books WHERE path = ?", (str(f.path),)
        ).fetchone()
        if existing and existing["size_bytes"] == f.size and existing["mtime"] == f.mtime:
            if existing["status"] != "indexed":
                todo.append(existing["id"])  # resume a book whose pipeline didn't finish
            continue

        digest = sha256_file(f.path)
        by_hash = conn.execute("SELECT id, path FROM books WHERE file_hash = ?", (digest,)).fetchone()
        with write_tx() as w:
            if by_hash:
                # Same content: moved/renamed or touched. Update location only.
                w.execute(
                    "UPDATE books SET path=?, size_bytes=?, mtime=?, updated_at=datetime('now') WHERE id=?",
                    (str(f.path), f.size, f.mtime, by_hash["id"]),
                )
                if by_hash["path"] != str(f.path):
                    log.info("Moved: %s -> %s", by_hash["path"], f.path)
                continue
            if existing:
                # Same path, new content (e.g. a fixed edition): reprocess from scratch.
                w.execute(
                    "UPDATE books SET file_hash=?, size_bytes=?, mtime=?, status='discovered', "
                    "error=NULL, updated_at=datetime('now') WHERE id=?",
                    (digest, f.size, f.mtime, existing["id"]),
                )
                todo.append(existing["id"])
                continue
            cur = w.execute(
                "INSERT INTO books(file_hash, path, format, size_bytes, mtime, title) VALUES (?,?,?,?,?,?)",
                (digest, str(f.path), f.format, f.size, f.mtime, f.path.stem),
            )
            todo.append(cur.lastrowid)

    _mark_missing(seen_paths)
    return todo


def _mark_missing(seen_paths: set[str]) -> None:
    """Files deleted from disk: flag them instead of deleting rows, so notes survive a re-add."""
    conn = get_conn()
    rows = conn.execute("SELECT id, path FROM books WHERE status != 'missing'").fetchall()
    gone = [r["id"] for r in rows if r["path"] not in seen_paths and not Path(r["path"]).exists()]
    if gone:
        with write_tx() as w:
            w.executemany("UPDATE books SET status='missing' WHERE id=?", [(i,) for i in gone])
        log.info("%d book(s) no longer on disk, marked missing", len(gone))
