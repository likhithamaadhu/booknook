"""The ingestion pipeline: scan -> parse -> enrich -> classify -> characters -> embed -> index.

Each book moves through a small state machine stored in `books.status`:

    discovered -> parsed -> enriched -> indexed
            \\________ any failure ________/-> error (message saved, retried on next scan)

Because every step is keyed by book id and overwrites its own outputs, running the
pipeline twice on the same book is safe (idempotent), and a crash mid-way just means
the book is picked up again on the next scan.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from ..config import settings
from ..db import get_conn, reindex_fts, write_tx
from ..search.embeddings import embed_documents, to_blob
from . import enrich, genres
from .characters import extract_characters
from .metadata import clean_author, clean_title, is_junk_title, looks_like_name, same_person, title_similarity
from .parsers import parse, pdf_is_handwritten, read_metadata

log = logging.getLogger(__name__)


def process_book(book_id: int) -> None:
    conn = get_conn()
    row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        return
    path = Path(row["path"])
    try:
        parsed = parse(path, row["format"])
        title, author = resolve_title_author(path, parsed.title, parsed.author)

        cover_saved = _save_cover(book_id, parsed.cover)
        with write_tx() as w:
            w.execute(
                "UPDATE books SET title=?, author=?, description=?, year=?, page_count=?, toc=?, "
                "has_cover=?, status='parsed', error=NULL, updated_at=datetime('now') WHERE id=?",
                (title, author, parsed.description, parsed.year, parsed.page_count,
                 json.dumps(parsed.toc), int(cover_saved), book_id),
            )

        info = enrich.lookup(title, author) or {}
        author = canonical_author(author, info.get("author"))
        description = parsed.description or info.get("description")
        subjects = info.get("subjects") or []
        if not cover_saved and info.get("cover_id"):
            if data := enrich.fetch_cover(info["cover_id"]):
                cover_saved = _save_cover(book_id, (data, "jpg"))
        genre = pick_genre(row, path, subjects, description, title, text_sample(parsed.text))
        with write_tx() as w:
            w.execute(
                "UPDATE books SET author=?, description=?, subjects=?, genre=?, "
                "year=COALESCE(year, ?), has_cover=?, status='enriched', updated_at=datetime('now') WHERE id=?",
                (author, description, json.dumps(subjects), genre,
                 info.get("year"), int(cover_saved), book_id),
            )

        characters = extract_characters(parsed.text)
        chunks = build_chunks(title, author, description, parsed.text)
        vectors = embed_documents([text for _, text in chunks])

        with write_tx() as w:
            w.execute("DELETE FROM characters WHERE book_id = ?", (book_id,))
            w.executemany(
                "INSERT INTO characters(book_id, name, mentions) VALUES (?,?,?)",
                [(book_id, name, n) for name, n in characters],
            )
            w.execute("DELETE FROM chunks WHERE book_id = ?", (book_id,))
            w.executemany(
                "INSERT INTO chunks(book_id, kind, text, embedding) VALUES (?,?,?,?)",
                [(book_id, kind, text, to_blob(v)) for (kind, text), v in zip(chunks, vectors)],
            )
            reindex_fts(w, book_id)
            w.execute("UPDATE books SET status='indexed', updated_at=datetime('now') WHERE id=?", (book_id,))
        log.info("Indexed #%d %s (%d characters, %d chunks)", book_id, title, len(characters), len(chunks))

    except Exception as e:  # keep the pipeline alive; record the error on the book
        log.exception("Failed to process %s", path)
        with write_tx() as w:
            w.execute("UPDATE books SET status='error', error=? WHERE id=?", (str(e)[:500], book_id))


def resolve_title_author(path: Path, file_title: str | None, file_author: str | None) -> tuple[str, str | None]:
    """Pick a trustworthy title and author from the file's metadata and its filename.

    A filename like 'Title - Author.pdf' is usually named by the reader, so its author wins
    over embedded metadata (which is often "user", a publisher or a website). Anything that
    isn't a real person's name becomes None, shown as "Miscellaneous" in the Authors view.
    """
    guess_title, guess_author = enrich.guess_from_filename(path)
    guess_author = clean_author(guess_author)
    if guess_author and file_title and title_similarity(guess_author, file_title) > 0.8:
        guess_author = None                       # 'Forbidden Knowledge - 101 Things...': both halves are title
    title = clean_title(file_title) if file_title and not is_junk_title(file_title) else None
    if title and looks_like_name(title) and not looks_like_name(file_author):  # fields swapped
        title = None
    if not title or (guess_author and title_similarity(title, guess_title) < 0.6):
        title = clean_title(guess_title)
    file_author = clean_author(file_author)
    if guess_author and file_author and same_person(guess_author, file_author):
        return title, max(guess_author, file_author, key=len)  # "D Epstein" vs "David Epstein"
    return title, guess_author or file_author


def canonical_author(author: str | None, online_author: str | None) -> str | None:
    """Prefer Open Library's spelling of a confirmed match ('Patterson, James' -> 'James Patterson')."""
    online = clean_author(online_author)
    if online and (author is None or same_person(author, online)):
        return online
    return author


def pick_genre(row, path: Path, subjects: list[str], description: str | None, title: str,
               sample: str | None) -> str:
    """A genre the reader chose by hand always wins; then handwritten notes; then the classifier."""
    if row["genre_manual"] and row["genre"]:
        return row["genre"]
    if row["format"] == "pdf" and pdf_is_handwritten(path):
        return genres.HANDWRITTEN
    return genres.classify(subjects, description, title, sample)


def text_sample(text: str, words: int = 300) -> str:
    """A passage from just past the front matter, for zero-shot genre when there's no description."""
    w = text.split()
    start = int(len(w) * 0.05)
    return " ".join(w[start:start + words])


def reclassify_book(book_id: int) -> None:
    """Redo title, author, online match and genre for an already indexed book, without
    re-reading the whole text or re-embedding every chunk (only the summary chunk)."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None or row["status"] != "indexed":
        return
    path = Path(row["path"])
    meta = read_metadata(path, row["format"])
    title, author = resolve_title_author(path, meta.title, meta.author)
    info = enrich.lookup(title, author) or {}
    author = canonical_author(author, info.get("author"))
    description = meta.description or info.get("description")
    subjects = info.get("subjects") or []

    has_cover = bool(row["has_cover"])
    if row["format"] == "epub" and not meta.cover:
        # An EPUB without its own cover got one online; drop it unless the match is confirmed.
        data = enrich.fetch_cover(info["cover_id"]) if info.get("cover_id") else None
        has_cover = _save_cover(book_id, (data, "jpg")) if data else False
        if not has_cover:
            for old in settings.covers_dir.glob(f"{book_id}.*"):
                old.unlink()

    first_text = conn.execute(
        "SELECT text FROM chunks WHERE book_id=? AND kind='text' ORDER BY id LIMIT 1", (book_id,)
    ).fetchone()
    genre = pick_genre(row, path, subjects, description, title, first_text["text"] if first_text else None)

    kind, summary = build_chunks(title, author, description, "")[0]
    vector = embed_documents([summary])[0]
    with write_tx() as w:
        w.execute(
            "UPDATE books SET title=?, author=?, description=?, subjects=?, genre=?, has_cover=?, "
            "updated_at=datetime('now') WHERE id=?",
            (title, author, description, json.dumps(subjects), genre, int(has_cover), book_id),
        )
        w.execute("DELETE FROM chunks WHERE book_id=? AND kind='summary'", (book_id,))
        w.execute("INSERT INTO chunks(book_id, kind, text, embedding) VALUES (?,?,?,?)",
                  (book_id, kind, summary, to_blob(vector)))
        reindex_fts(w, book_id)
    log.info("Reclassified #%d %s | %s | %s", book_id, title, author or "-", genre)


def build_chunks(title: str, author: str | None, description: str | None, text: str) -> list[tuple[str, str]]:
    """What we embed for each book.

    - one 'summary' chunk: title + author + description (best match for "describe the plot")
    - up to N 'text' chunks sampled evenly across the book, skipping front matter,
      so a remembered scene can still match even when there's no description.
    """
    chunks: list[tuple[str, str]] = []
    header = f"{title} by {author}" if author else title
    chunks.append(("summary", f"{header}. {description or ''}".strip()))

    words = text.split()
    size = settings.chunk_words
    if len(words) < size:
        return chunks
    start = int(len(words) * 0.03)  # skip copyright pages, dedications, contents
    windows = list(range(start, len(words) - size + 1, size))
    n = settings.max_chunks_per_book
    if len(windows) > n:
        step = len(windows) / n
        windows = [windows[int(i * step)] for i in range(n)]
    chunks += [("text", " ".join(words[i:i + size])) for i in windows]
    return chunks


def _save_cover(book_id: int, cover: tuple[bytes, str] | None) -> bool:
    if not cover:
        return False
    data, ext = cover
    for old in settings.covers_dir.glob(f"{book_id}.*"):
        old.unlink()
    (settings.covers_dir / f"{book_id}.{ext}").write_bytes(data)
    return True
