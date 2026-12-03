"""Step 3 of ingestion: fill gaps in metadata from Open Library (free, no API key).

Reliability patterns used here (all common interview topics):
- Rate limiting: a minimum interval between calls (client-side throttle), because
  Open Library allows ~1 req/s anonymous, ~3 req/s with a contact User-Agent.
- Retries with exponential backoff + jitter on 429 and 5xx responses.
- Caching: every response is stored in `api_cache`, so re-runs cost zero requests.
- Graceful degradation: any failure returns None and the book keeps its local metadata.
"""
from __future__ import annotations

import logging
import random
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import settings
from ..db import cache_get, cache_put
from .metadata import looks_like_name, normalize_title, same_person, title_similarity

log = logging.getLogger(__name__)

OL = "https://openlibrary.org"


class RateLimiter:
    """Allow at most one call every `interval` seconds, across threads."""

    def __init__(self, per_second: float):
        self.interval = 1.0 / per_second
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                time.sleep(self._next - now)
            self._next = max(now, self._next) + self.interval


_limiter = RateLimiter(3.0 if settings.contact_email else 1.0)
_client = httpx.Client(timeout=15, headers={"User-Agent": settings.user_agent}, follow_redirects=True)


def get_json(url: str, params: dict[str, Any] | None = None, retries: int = 3) -> Any | None:
    key = url + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    if (cached := cache_get(key)) is not None:
        return cached
    for attempt in range(retries + 1):
        _limiter.wait()
        try:
            r = _client.get(url, params=params)
            if r.status_code == 200:
                data = r.json()
                cache_put(key, data)
                return data
            if r.status_code == 404:
                cache_put(key, {})  # negative cache: don't ask again
                return {}
            if r.status_code not in (429, 500, 502, 503, 504):
                return None
        except httpx.HTTPError as e:
            log.debug("Open Library error %s (attempt %d)", e, attempt)
        time.sleep(min(30, 2 ** attempt) + random.random())  # backoff + jitter
    return None


def guess_from_filename(path: Path) -> tuple[str, str | None]:
    """'Jane Austen - Pride and Prejudice (1813).epub' -> ('Pride and Prejudice', 'Jane Austen').

    Works either way round ('Title - Author' too): whichever side looks like a person's name
    is the author. If neither does, the whole name is the title and the author is unknown.
    """
    stem = re.sub(r"[\(\[].*?[\)\]]", "", path.stem)        # drop (1813), [retail]
    stem = re.sub(r"[_\.]+", " ", stem).strip()
    stem = re.sub(r"\s+", " ", stem)
    if " - " in stem:
        left, right = [s.strip() for s in stem.split(" - ", 1)]
        if looks_like_name(left) and not looks_like_name(right):
            return right, left
        right_name = re.sub(r"-[^\s-]+$", "", right)  # "Chetan Bhagat-Redicals" (site tag)
        if looks_like_name(right_name):
            return left, right_name
        return stem, None
    if " by " in stem.lower():
        i = stem.lower().index(" by ")
        title, author = stem[:i].strip(), stem[i + 4:].strip()
        return title, author  # cleaned by metadata.clean_author
    return stem, None


def is_confident_match(title: str, author: str | None, doc: dict) -> bool:
    """Only trust an Open Library result that really is this book.

    Short titles like "MCP", "AWS" or "Data Science" match random books, so they'd pick up a
    stranger's author, subjects and genre. Without a known author we need a long, near-exact title.
    """
    ol_title = doc.get("title") or ""
    sim = title_similarity(title, ol_title)
    ol_authors = doc.get("author_name") or []
    if author:
        return sim >= 0.85 and any(same_person(author, a) for a in ol_authors)
    from .genres import from_title
    if from_title(title) == "Education":  # "Python", "Deep Learning": notes, not that famous book
        return False
    return sim >= 0.95 and len(normalize_title(title).split()) >= 2


def lookup(title: str, author: str | None) -> dict[str, Any] | None:
    """Best Open Library match for a book: subjects, year, description, cover id.

    Returns None unless the match is confident (see is_confident_match).
    """
    if not settings.enrich_online or not title:
        return None
    query_title = re.split(r"[:(\[]", title)[0].strip() or title   # drop subtitle and "(Series 3)"
    params = {
        "title": query_title,
        "limit": 3,
        "fields": "key,title,author_name,first_publish_year,subject,cover_i",
    }
    if author:
        params["author"] = author
    data = get_json(f"{OL}/search.json", params)
    docs = (data or {}).get("docs") or []
    doc = next((d for d in docs if is_confident_match(title, author, d)), None)
    if doc is None:
        return None
    result = {
        "ol_key": doc.get("key"),
        "title": doc.get("title"),
        "author": (doc.get("author_name") or [None])[0],
        "year": doc.get("first_publish_year"),
        "subjects": (doc.get("subject") or [])[:40],
        "cover_id": doc.get("cover_i"),
        "description": None,
    }
    if result["ol_key"]:
        work = get_json(f"{OL}{result['ol_key']}.json") or {}
        desc = work.get("description")
        result["description"] = desc.get("value") if isinstance(desc, dict) else desc
    return result


def fetch_cover(cover_id: int) -> bytes | None:
    _limiter.wait()
    try:
        r = _client.get(f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg?default=false")
        return r.content if r.status_code == 200 and len(r.content) > 1000 else None
    except httpx.HTTPError:
        return None


def search_open_library(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Free-text search, used to verify LLM guesses in plot search."""
    data = get_json(
        f"{OL}/search.json",
        {"q": query, "limit": limit, "fields": "key,title,author_name,first_publish_year,cover_i"},
    )
    return (data or {}).get("docs") or []
