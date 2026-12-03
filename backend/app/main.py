"""FastAPI app: REST API + the static frontend.

Run:  uvicorn backend.app.main:app --reload
Docs: http://127.0.0.1:8000/docs (auto-generated from the code below)
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import ROOT, settings
from .db import get_conn, init_db, reindex_fts, row_to_book, write_tx

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

LIST_COLUMNS = "id, title, author, genre, year, format, page_count, has_cover, status"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    from .worker import worker

    worker.scan_and_enqueue()  # pick up new books on every start
    yield


app = FastAPI(title="BookNook", version="0.1.0", lifespan=lifespan)


# ------------------------------------------------------------------ schemas

class BookEdit(BaseModel):
    genre: str | None = Field(None, max_length=60)  # null = go back to the automatic genre


class HighlightIn(BaseModel):
    locator: str = Field(..., max_length=4000, description="EPUB CFI range, or JSON {page, rects} for PDF")
    text: str = Field(..., max_length=5000)
    color: Literal["yellow", "green", "blue", "pink"] = "yellow"
    note: str | None = Field(None, max_length=2000)


class BookmarkIn(BaseModel):
    locator: str = Field(..., max_length=1000)
    label: str | None = Field(None, max_length=200)


class ProgressIn(BaseModel):
    locator: str = Field(..., max_length=1000)
    percent: float = Field(..., ge=0, le=100)


class PlotQuery(BaseModel):
    description: str = Field(..., min_length=10, max_length=2000)


# ------------------------------------------------------------------ helpers

def _book_or_404(book_id: int) -> dict:
    row = get_conn().execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Book not found")
    return row_to_book(row)


def _books_by_ids(ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    rows = get_conn().execute(
        f"SELECT {LIST_COLUMNS} FROM books WHERE id IN ({','.join('?' * len(ids))})", ids
    ).fetchall()
    return {r["id"]: row_to_book(r) for r in rows}


def _inside_library(path: Path) -> bool:
    """Defence in depth: only ever serve files that live under a configured library folder."""
    path = path.resolve()
    return any(path.is_relative_to(d) for d in settings.library_dirs)


# ------------------------------------------------------------------ library

@app.get("/api/status")
def status():
    from .worker import worker

    counts = get_conn().execute("SELECT status, COUNT(*) AS n FROM books GROUP BY status").fetchall()
    return {
        "library_dirs": [str(d) for d in settings.library_dirs],
        "books": {r["status"]: r["n"] for r in counts},
        "worker": worker.status(),
        "llm_enabled": settings.llm_enabled,
    }


@app.post("/api/library/scan", status_code=202)
def rescan():
    from .worker import worker

    worker.scan_and_enqueue()
    return {"accepted": True}


MISC_AUTHOR = "Miscellaneous"  # books whose author we couldn't find
NO_GENRE = "Uncategorized"


@app.get("/api/folders")
def folders(by: Literal["genre", "author"] = "genre"):
    """Virtual folders: grouping is done in the database, your files are never moved.

    Books without a known author are grouped under "Miscellaneous", listed last."""
    fallback = MISC_AUTHOR if by == "author" else NO_GENRE
    rows = get_conn().execute(
        f"SELECT COALESCE({by}, ?) AS name, COUNT(*) AS count FROM books "
        "WHERE status != 'missing' GROUP BY name ORDER BY name = ?, name COLLATE NOCASE",
        (fallback, fallback),
    ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/books")
def list_books(
    genre: str | None = None,
    author: str | None = None,
    sort: Literal["title", "author", "recent"] = "title",
    limit: int = Query(60, le=200),
    offset: int = Query(0, ge=0),
):
    where, args = ["status != 'missing'"], []
    for col, val in (("genre", genre), ("author", author)):
        if val is not None:
            if val in ("Unknown", MISC_AUTHOR if col == "author" else NO_GENRE):
                where.append(f"({col} IS NULL OR {col} = ?)")
                args.append(val)
            else:
                where.append(f"{col} = ?")
                args.append(val)
    order = {"title": "title COLLATE NOCASE", "author": "author COLLATE NOCASE, title", "recent": "added_at DESC"}[sort]
    sql = f"SELECT {LIST_COLUMNS} FROM books WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?"
    rows = get_conn().execute(sql, [*args, limit, offset]).fetchall()
    total = get_conn().execute(f"SELECT COUNT(*) FROM books WHERE {' AND '.join(where)}", args).fetchone()[0]
    return {"total": total, "items": [row_to_book(r) for r in rows]}


@app.get("/api/books/{book_id}")
def get_book(book_id: int):
    book = _book_or_404(book_id)
    book["characters"] = [
        dict(r) for r in get_conn().execute(
            "SELECT name, mentions FROM characters WHERE book_id=? ORDER BY mentions DESC", (book_id,)
        )
    ]
    prog = get_conn().execute("SELECT locator, percent FROM progress WHERE book_id=?", (book_id,)).fetchone()
    book["progress"] = dict(prog) if prog else None
    book.pop("path", None)  # don't leak local file paths to the browser
    book.pop("file_hash", None)
    return book


@app.patch("/api/books/{book_id}")
def edit_book(book_id: int, body: BookEdit):
    """Set a book's genre by hand. Reclassifying never overrides a hand-picked genre."""
    _book_or_404(book_id)
    genre = (body.genre or "").strip() or None
    with write_tx() as w:
        if genre:
            w.execute("UPDATE books SET genre=?, genre_manual=1 WHERE id=?", (genre, book_id))
        else:
            w.execute("UPDATE books SET genre_manual=0 WHERE id=?", (book_id,))
        reindex_fts(w, book_id)
    if not genre:
        from .ingest.pipeline import reclassify_book
        reclassify_book(book_id)
    return get_book(book_id)


@app.get("/api/books/{book_id}/file")
def book_file(book_id: int):
    """Streams the book. FileResponse supports HTTP Range, so pdf.js loads big PDFs page by page."""
    book = _book_or_404(book_id)
    path = Path(book["path"])
    if not path.exists() or not _inside_library(path):
        raise HTTPException(404, "File not available")
    media = "application/epub+zip" if book["format"] == "epub" else "application/pdf"
    return FileResponse(path, media_type=media, headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/books/{book_id}/cover")
def book_cover(book_id: int):
    covers = sorted(settings.covers_dir.glob(f"{book_id}.*"))
    if not covers:
        return RedirectResponse("/img/no-cover.svg")
    return FileResponse(covers[0], headers={"Cache-Control": "public, max-age=604800"})


# ------------------------------------------------------------------ search

@app.get("/api/search")
def search(q: str = Query(..., min_length=1, max_length=200), semantic: bool = True, limit: int = Query(30, le=100)):
    """Hybrid search over title, author, genre, character names and descriptions."""
    from .search.hybrid import hybrid_search
    from .search.keyword import matched_characters

    ranked = hybrid_search(q, limit=limit, use_semantic=semantic)
    books = _books_by_ids([b for b, _ in ranked])
    items = []
    for book_id, score in ranked:
        if book_id in books:
            item = books[book_id] | {"score": round(score, 5)}
            if names := matched_characters(book_id, q):
                item["matched_characters"] = names
            items.append(item)
    return {"query": q, "items": items}


@app.post("/api/search/plot")
def search_by_plot(body: PlotQuery):
    from .search.plot import plot_search

    result = plot_search(body.description)
    books = _books_by_ids([x["book_id"] for x in result["in_library"]])
    result["in_library"] = [books[x["book_id"]] | x for x in result["in_library"] if x["book_id"] in books]
    return result


# ------------------------------------------------------------------ reading data

@app.get("/api/books/{book_id}/highlights")
def list_highlights(book_id: int):
    rows = get_conn().execute("SELECT * FROM highlights WHERE book_id=? ORDER BY id", (book_id,)).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/books/{book_id}/highlights", status_code=201)
def add_highlight(book_id: int, body: HighlightIn):
    _book_or_404(book_id)
    with write_tx() as w:
        cur = w.execute(
            "INSERT INTO highlights(book_id, locator, text, color, note) VALUES (?,?,?,?,?)",
            (book_id, body.locator, body.text, body.color, body.note),
        )
    return {"id": cur.lastrowid, **body.model_dump()}


@app.delete("/api/highlights/{highlight_id}", status_code=204)
def delete_highlight(highlight_id: int):
    with write_tx() as w:
        w.execute("DELETE FROM highlights WHERE id=?", (highlight_id,))


@app.get("/api/books/{book_id}/bookmarks")
def list_bookmarks(book_id: int):
    rows = get_conn().execute("SELECT * FROM bookmarks WHERE book_id=? ORDER BY id", (book_id,)).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/books/{book_id}/bookmarks", status_code=201)
def add_bookmark(book_id: int, body: BookmarkIn):
    _book_or_404(book_id)
    with write_tx() as w:  # UNIQUE(book_id, locator): bookmarking the same page twice is a no-op
        w.execute(
            "INSERT INTO bookmarks(book_id, locator, label) VALUES (?,?,?) "
            "ON CONFLICT(book_id, locator) DO UPDATE SET label=excluded.label",
            (book_id, body.locator, body.label),
        )
        row = w.execute("SELECT * FROM bookmarks WHERE book_id=? AND locator=?", (book_id, body.locator)).fetchone()
    return dict(row)


@app.delete("/api/bookmarks/{bookmark_id}", status_code=204)
def delete_bookmark(bookmark_id: int):
    with write_tx() as w:
        w.execute("DELETE FROM bookmarks WHERE id=?", (bookmark_id,))


@app.put("/api/books/{book_id}/progress")
def save_progress(book_id: int, body: ProgressIn):
    with write_tx() as w:
        w.execute(
            "INSERT INTO progress(book_id, locator, percent) VALUES (?,?,?) "
            "ON CONFLICT(book_id) DO UPDATE SET locator=excluded.locator, percent=excluded.percent, "
            "updated_at=datetime('now')",
            (book_id, body.locator, body.percent),
        )
    return {"ok": True}


# ------------------------------------------------------------------ frontend (mounted last)

app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True), name="frontend")
