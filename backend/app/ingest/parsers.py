"""Step 2 of ingestion: read metadata, chapters, text and cover out of EPUB/PDF files.

Both parsers return the same `ParsedBook` shape (an adapter pattern), so the rest of
the pipeline never cares which format a book came from. Adding MOBI or CBZ later
means writing one more parser, nothing else.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

MAX_TEXT_WORDS = 120_000  # enough for character extraction; caps time on huge books


@dataclass
class ParsedBook:
    title: str | None = None
    author: str | None = None
    description: str | None = None
    year: int | None = None
    page_count: int | None = None
    toc: list[dict] = field(default_factory=list)  # [{title, href|page, level}]
    text: str = ""                                    # plain text, capped
    cover: tuple[bytes, str] | None = None            # (image bytes, extension)


def parse(path: Path, fmt: str) -> ParsedBook:
    return _parse_epub(path) if fmt == "epub" else _parse_pdf(path)


def read_metadata(path: Path, fmt: str) -> ParsedBook:
    """Only the embedded title/author/description (and EPUB cover): fast, no full-text read."""
    if fmt == "pdf":
        import fitz

        with fitz.open(str(path)) as doc:
            meta = doc.metadata or {}
            return ParsedBook(title=(meta.get("title") or "").strip() or None,
                              author=(meta.get("author") or "").strip() or None)
    from bs4 import BeautifulSoup
    from ebooklib import epub

    book = epub.read_epub(str(path), options={"ignore_ncx": True})

    def meta(name: str) -> str | None:
        values = book.get_metadata("DC", name)
        return values[0][0].strip() if values and values[0][0] else None

    desc = meta("description")
    return ParsedBook(
        title=meta("title"), author=meta("creator"),
        description=BeautifulSoup(desc, "html.parser").get_text(" ", strip=True) if desc else None,
        cover=_epub_cover(book),
    )


HANDWRITTEN_MAX_PAGES = 60


def pdf_is_handwritten(path: Path) -> bool:
    """Short PDFs that are only page images (no text layer): photographed or handwritten notes.

    Long image-only PDFs are scanned printed books, so they keep their normal genre.
    """
    import fitz

    with fitz.open(str(path)) as doc:
        n = doc.page_count
        if not n or n > HANDWRITTEN_MAX_PAGES:
            return False
        sample = sorted({min(n - 1, int(n * f)) for f in (0.0, 0.25, 0.5, 0.75, 0.99)})
        no_text = all(len(doc[i].get_text().strip()) < 20 for i in sample)
        has_images = all(doc[i].get_images() for i in sample)
        return no_text and has_images


def _year(value: str | None) -> int | None:
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", value or "")
    return int(m.group(1)) if m else None


def _cap_words(text: str) -> str:
    words = text.split()
    return " ".join(words[:MAX_TEXT_WORDS])


# ---------------------------------------------------------------- EPUB

def _parse_epub(path: Path) -> ParsedBook:
    import ebooklib
    from bs4 import BeautifulSoup
    from ebooklib import epub

    book = epub.read_epub(str(path), options={"ignore_ncx": False})

    def meta(name: str) -> str | None:
        values = book.get_metadata("DC", name)
        return values[0][0].strip() if values and values[0][0] else None

    out = ParsedBook(
        title=meta("title"),
        author=meta("creator"),
        description=None,
        year=_year(meta("date")),
    )
    if desc := meta("description"):
        out.description = BeautifulSoup(desc, "html.parser").get_text(" ", strip=True)

    # Table of contents: nested Links / (Section, children) tuples.
    def walk(items, level=0):
        for item in items:
            if isinstance(item, tuple):
                section, children = item
                href = getattr(section, "href", None)
                if getattr(section, "title", None):
                    out.toc.append({"title": section.title, "href": href, "level": level})
                walk(children, level + 1)
            elif getattr(item, "title", None):
                out.toc.append({"title": item.title, "href": item.href, "level": level})

    walk(book.toc)

    # Text in reading order (the spine).
    parts: list[str] = []
    words = 0
    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
            continue
        text = BeautifulSoup(item.get_content(), "html.parser").get_text(" ", strip=True)
        parts.append(text)
        words += len(text.split())
        if words >= MAX_TEXT_WORDS:
            break
    out.text = _cap_words("\n".join(parts))
    out.page_count = max(1, words // 275) if words else None  # rough print-page estimate

    out.cover = _epub_cover(book)
    return out


def _epub_cover(book) -> tuple[bytes, str] | None:
    import ebooklib

    candidates = list(book.get_items_of_type(ebooklib.ITEM_COVER))
    # EPUB2 style: <meta name="cover" content="image-id"/>
    for value, attrs in book.get_metadata("OPF", "cover"):
        item = book.get_item_with_id(attrs.get("content", "")) if attrs else None
        if item:
            candidates.append(item)
    candidates += [
        i for i in book.get_items_of_type(ebooklib.ITEM_IMAGE) if "cover" in i.get_name().lower()
    ]
    for item in candidates:
        data = item.get_content()
        if data and len(data) > 1000:
            ext = Path(item.get_name()).suffix.lstrip(".").lower() or "jpg"
            return data, "jpg" if ext == "jpeg" else ext
    return None


# ---------------------------------------------------------------- PDF

def _parse_pdf(path: Path) -> ParsedBook:
    import fitz  # PyMuPDF

    doc = fitz.open(str(path))
    try:
        meta = doc.metadata or {}
        out = ParsedBook(
            title=(meta.get("title") or "").strip() or None,
            author=(meta.get("author") or "").strip() or None,
            year=_year(meta.get("creationDate")),
            page_count=doc.page_count,
        )
        # get_toc() -> [[level, title, page], ...], pages are 1-based
        out.toc = [
            {"title": title, "page": page, "level": level - 1}
            for level, title, page in doc.get_toc(simple=True)
            if page > 0
        ]
        parts, words = [], 0
        for page in doc:
            text = page.get_text("text")
            parts.append(text)
            words += len(text.split())
            if words >= MAX_TEXT_WORDS:
                break
        out.text = _cap_words("\n".join(parts))

        if doc.page_count:
            pix = doc[0].get_pixmap(matrix=fitz.Matrix(0.6, 0.6))  # small thumbnail
            out.cover = (pix.tobytes("png"), "png")
        return out
    finally:
        doc.close()
