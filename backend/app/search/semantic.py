"""Semantic (meaning-based) search over book chunks using exact cosine similarity.

Why exact search instead of an ANN index (HNSW/IVF)?
  2,000 books x 31 chunks = ~62k vectors x 384 floats = ~95 MB, and one matrix-vector
  product over that takes a few milliseconds with NumPy. ANN indexes trade a little
  recall for speed, which only pays off around a million vectors. Swapping in FAISS,
  sqlite-vec or pgvector later only changes this file.

The matrix is cached in memory and rebuilt when the chunks table changes
(a cheap "version" check: row count + max id).
"""
from __future__ import annotations

import threading

import numpy as np

from ..db import get_conn
from .embeddings import DIM, embed_query

_lock = threading.Lock()
_cache: dict = {"version": None, "matrix": None, "book_ids": None, "kinds": None}


def _version() -> tuple:
    r = get_conn().execute("SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS m FROM chunks").fetchone()
    return (r["n"], r["m"])


def _load() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    with _lock:
        v = _version()
        if _cache["version"] != v:
            rows = get_conn().execute(
                "SELECT book_id, kind, embedding FROM chunks WHERE embedding IS NOT NULL"
            ).fetchall()
            if rows:
                matrix = np.frombuffer(b"".join(r["embedding"] for r in rows), dtype=np.float32).reshape(-1, DIM)
            else:
                matrix = np.zeros((0, DIM), dtype=np.float32)
            _cache.update(
                version=v,
                matrix=matrix,
                book_ids=np.array([r["book_id"] for r in rows], dtype=np.int64),
                kinds=np.array([r["kind"] for r in rows]),
            )
        return _cache["matrix"], _cache["book_ids"], _cache["kinds"]


def semantic_search(text: str, limit: int = 50, summary_boost: float = 0.05) -> list[tuple[int, float]]:
    """Return [(book_id, cosine)], one entry per book (its best-matching chunk)."""
    matrix, book_ids, kinds = _load()
    if len(matrix) == 0:
        return []
    scores = matrix @ embed_query(text)
    scores = scores + np.where(kinds == "summary", summary_boost, 0.0)  # descriptions are the best plot signal

    best: dict[int, float] = {}
    for idx in np.argsort(-scores)[: limit * 40]:
        b = int(book_ids[idx])
        if b not in best:
            best[b] = float(scores[idx])
            if len(best) >= limit:
                break
    return sorted(best.items(), key=lambda kv: -kv[1])
