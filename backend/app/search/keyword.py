"""Keyword search with SQLite FTS5 (an inverted index ranked by BM25).

- Column weights: a hit in the title counts more than a hit in the description.
- Prefix matching ("eliz" finds "Elizabeth") so search works while typing.
- User input is reduced to plain word tokens, so FTS5 query syntax can't be injected
  and odd characters can't cause syntax errors.
"""
from __future__ import annotations

import re

from ..db import get_conn

# bm25() weights in column order: title, author, genre, characters, description
WEIGHTS = (10.0, 6.0, 3.0, 5.0, 1.0)


def to_fts_query(text: str, mode: str = "AND") -> str | None:
    tokens = re.findall(r"\w+", text.lower())
    if not tokens:
        return None
    return f" {mode} ".join(f'"{t}"*' for t in tokens)


def keyword_search(text: str, limit: int = 50) -> list[tuple[int, float]]:
    """Return [(book_id, score)], best first. Tries strict AND first, then relaxes to OR."""
    conn = get_conn()
    for mode in ("AND", "OR"):
        q = to_fts_query(text, mode)
        if q is None:
            return []
        rows = conn.execute(
            f"SELECT rowid, bm25(books_fts, {', '.join(map(str, WEIGHTS))}) AS rank "
            "FROM books_fts WHERE books_fts MATCH ? ORDER BY rank LIMIT ?",
            (q, limit),
        ).fetchall()
        if rows:
            # SQLite's bm25() is "lower is better"; flip the sign so higher = better.
            return [(r["rowid"], -r["rank"]) for r in rows]
    return []


def matched_characters(book_id: int, text: str) -> list[str]:
    """Which character names matched, to show 'matched: Elizabeth Bennet' in results."""
    tokens = [t for t in re.findall(r"\w+", text.lower()) if len(t) > 2]
    if not tokens:
        return []
    names = get_conn().execute("SELECT name FROM characters WHERE book_id = ?", (book_id,)).fetchall()
    return [r["name"] for r in names if any(w.startswith(t) for t in tokens for w in r["name"].lower().split())]
