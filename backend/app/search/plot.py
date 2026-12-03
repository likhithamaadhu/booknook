""""I only remember the plot": find a book from a description of its story.

Retrieval-augmented, with a verification step:

1. Retrieve: semantic search over your library's summaries and text samples (local).
2. Generate: give the LLM the list of your story books (title + author) and ask it to check
   those first, using what it knows about their plots, then suggest other published books.
   Many files carry no text or description (scanned PDFs, bare EPUBs), so the model's own
   knowledge of the title is often the only way to match them.
3. Verify (hallucination guard): library matches must be a title that's really in your
   library; outside suggestions are checked against Open Library, and invented books are dropped.
4. Degrade gracefully: no LLM key or rate-limited -> local semantic results only.
"""
from __future__ import annotations

import logging
import re

from ..db import get_conn
from ..ingest.enrich import search_open_library
from ..llm import LLMUnavailable, chat_json
from .keyword import keyword_search
from .semantic import semantic_search

log = logging.getLogger(__name__)

# Cosine (plus summary boost) above which a library book counts as a likely match on its own.
# Generic descriptions ("a detective looks for a girl") score ~0.65 against many thrillers,
# so when the LLM is available we only add local hits that are clearly stronger than that.
LOCAL_MATCH = 0.60
LOCAL_MATCH_WITH_LLM = 0.75
LLM_MIN_CONFIDENCE = 0.5
MAX_LIBRARY_TITLES = 400   # keeps the prompt small; story books only
NON_STORY_GENRES = ("Education", "Handwritten Notes")

SYSTEM = (
    "You identify books from a reader's description of the plot. "
    "FIRST go through the reader's own books and use what you know about each one's story: "
    "list every one whose plot fits the description. THEN suggest other real, published books. "
    "Only name books you are confident exist; never invent plot details. "
    'Reply as JSON: {"library_matches": [{"title": exact title from the list, "confidence": number 0-1, '
    '"why": short reason}], "other_books": [{"title": str, "author": str, "confidence": number 0-1, '
    '"why": short reason}]} with at most 5 of each, best first.'
)


def plot_search(description: str) -> dict:
    conn = get_conn()
    local = semantic_search(description, limit=8)

    in_library: list[dict] = []
    elsewhere: list[dict] = []
    used_llm, note = False, None

    try:
        answer = chat_json(SYSTEM, f"Reader's own books:\n{_library_list(conn)}\n\nDescription: {description}")
        used_llm = True
        for cand in (answer.get("library_matches") or [])[:5]:
            title = str(cand.get("title", "")).strip()
            owned = _find_in_library(title, "") if title else None
            if owned and _confidence(cand) >= LLM_MIN_CONFIDENCE and all(x["book_id"] != owned for x in in_library):
                in_library.append({"book_id": owned, "score": _confidence(cand), "source": "llm", "why": cand.get("why")})
        for cand in (answer.get("other_books") or answer.get("candidates") or [])[:5]:
            title, author = str(cand.get("title", "")).strip(), str(cand.get("author", "")).strip()
            if not title:
                continue
            if owned := _find_in_library(title, author):  # it suggested a book you already have
                if all(x["book_id"] != owned for x in in_library):
                    in_library.append({"book_id": owned, "score": _confidence(cand), "source": "llm", "why": cand.get("why")})
                continue
            if verified := _verify_online(title, author):
                verified.update(confidence=cand.get("confidence"), why=cand.get("why"))
                elsewhere.append(verified)
        threshold = LOCAL_MATCH_WITH_LLM
    except LLMUnavailable as e:
        note = f"LLM unavailable, showing local matches only ({e})"
        threshold = LOCAL_MATCH

    seen = {x["book_id"] for x in in_library}
    in_library += [
        {"book_id": b, "score": round(s, 3), "source": "semantic"}
        for b, s in local if s >= threshold and b not in seen
    ]
    if not in_library and not used_llm:  # be generous when we can't double-check
        in_library = [{"book_id": b, "score": round(s, 3), "source": "semantic"} for b, s in local[:5]]

    return {"in_library": in_library, "elsewhere": elsewhere, "used_llm": used_llm, "note": note}


def _library_list(conn) -> str:
    placeholders = ",".join("?" * len(NON_STORY_GENRES))
    rows = conn.execute(
        f"SELECT title, author FROM books WHERE status='indexed' AND COALESCE(genre, '') NOT IN ({placeholders}) "
        "ORDER BY added_at DESC LIMIT ?",
        (*NON_STORY_GENRES, MAX_LIBRARY_TITLES),
    ).fetchall()
    return "\n".join(f"- {r['title']} by {r['author'] or 'unknown'}" for r in rows) or "(none)"


def _confidence(cand: dict) -> float:
    try:
        return float(cand.get("confidence") or 0)
    except (TypeError, ValueError):
        return 0.0


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()


def _find_in_library(title: str, author: str) -> int | None:
    conn = get_conn()
    for book_id, _ in keyword_search(f"{title} {author}".strip(), limit=5) or keyword_search(title, limit=5):
        row = conn.execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone()
        if row and (_norm(title) in _norm(row["title"]) or _norm(row["title"]) in _norm(title)):
            return book_id
    return None


def _verify_online(title: str, author: str) -> dict | None:
    for doc in search_open_library(f"{title} {author}".strip(), limit=3):
        if _norm(title) in _norm(doc.get("title", "")) or _norm(doc.get("title", "")) in _norm(title):
            cover = doc.get("cover_i")
            return {
                "title": doc.get("title"),
                "author": (doc.get("author_name") or [author])[0],
                "year": doc.get("first_publish_year"),
                "cover_url": f"https://covers.openlibrary.org/b/id/{cover}-M.jpg" if cover else None,
                "url": f"https://openlibrary.org{doc.get('key')}" if doc.get("key") else None,
            }
    return None
