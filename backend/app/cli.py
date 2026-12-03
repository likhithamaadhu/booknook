"""Command line helpers.

    python -m backend.app.cli ingest          # scan folders and process every new/changed book now
    python -m backend.app.cli reclassify      # redo titles, authors and genres of indexed books (fast)
    python -m backend.app.cli set-genre 135 "Nonfiction"   # pick a book's genre by hand (kept for good)
    python -m backend.app.cli search "darcy"  # try hybrid search from the terminal
    python -m backend.app.cli plot "a governess falls for her brooding employer"
"""
from __future__ import annotations

import json
import logging
import sys

from .config import settings
from .db import get_conn, init_db


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    init_db()
    cmd, args = (argv[0] if argv else "help"), " ".join(argv[1:])

    if cmd == "ingest":
        from .ingest.pipeline import process_book
        from .ingest.scanner import scan

        ids = scan(settings.library_dirs)
        print(f"{len(ids)} book(s) to process in {[str(d) for d in settings.library_dirs]}")
        for n, book_id in enumerate(ids, 1):
            print(f"[{n}/{len(ids)}]", end=" ", flush=True)
            process_book(book_id)
        print("Done.")
    elif cmd == "reclassify":
        from .ingest.pipeline import reclassify_book

        ids = [r["id"] for r in get_conn().execute("SELECT id FROM books WHERE status='indexed' ORDER BY id")]
        for n, book_id in enumerate(ids, 1):
            print(f"[{n}/{len(ids)}]", end=" ", flush=True)
            try:
                reclassify_book(book_id)
            except Exception as e:  # one bad file shouldn't stop the rest
                print(f"failed #{book_id}: {e}")
        print("Done.")
    elif cmd == "set-genre":
        from .main import edit_book, BookEdit

        book_id, _, genre = args.partition(" ")
        book = edit_book(int(book_id), BookEdit(genre=genre.strip().strip('"') or None))
        print(f"#{book['id']} {book['title']} -> {book['genre']}")
    elif cmd == "search":
        from .search.hybrid import hybrid_search

        for book_id, score in hybrid_search(args, limit=10):
            row = get_conn().execute("SELECT title, author FROM books WHERE id=?", (book_id,)).fetchone()
            print(f"{score:.4f}  {row['title']} — {row['author']}")
    elif cmd == "plot":
        from .search.plot import plot_search

        print(json.dumps(plot_search(args), indent=2, default=str))
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
