import pytest

from backend.app.db import get_conn, init_db, reindex_fts, write_tx
from backend.app.search.hybrid import rrf
from backend.app.search.keyword import keyword_search, matched_characters, to_fts_query


@pytest.fixture(scope="module", autouse=True)
def library():
    init_db()
    books = [
        ("h1", "Pride and Prejudice", "Jane Austen", "Romance", "A witty heroine and a proud gentleman.",
         [("Elizabeth Bennet", 300), ("Mr. Darcy", 250)]),
        ("h2", "Rebecca", "Daphne du Maurier", "Thriller & Suspense", "A young bride haunted by the first wife.",
         [("Maxim de Winter", 120), ("Mrs. Danvers", 90)]),
        ("h3", "Atomic Habits", "James Clear", "Self-help", "Tiny changes, remarkable results.", []),
    ]
    with write_tx() as w:
        for h, title, author, genre, desc, chars in books:
            cur = w.execute(
                "INSERT INTO books(file_hash, path, format, size_bytes, mtime, title, author, genre, description, status)"
                " VALUES (?,?,?,?,?,?,?,?,?, 'indexed')",
                (h, f"/tmp/{h}.epub", "epub", 1, 0, title, author, genre, desc),
            )
            w.executemany("INSERT INTO characters VALUES (?,?,?)", [(cur.lastrowid, n, c) for n, c in chars])
            reindex_fts(w, cur.lastrowid)


def title_of(book_id):
    return get_conn().execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone()["title"]


def test_title_search():
    assert title_of(keyword_search("pride")[0][0]) == "Pride and Prejudice"


def test_prefix_search_while_typing():
    assert title_of(keyword_search("rebe")[0][0]) == "Rebecca"


def test_character_search():
    results = keyword_search("Danvers")
    assert title_of(results[0][0]) == "Rebecca"
    assert matched_characters(results[0][0], "danvers") == ["Mrs. Danvers"]


def test_genre_search():
    assert title_of(keyword_search("self help")[0][0]) == "Atomic Habits"


def test_and_relaxes_to_or():
    # No single book has both words, so strict AND finds nothing and OR kicks in.
    titles = {title_of(b) for b, _ in keyword_search("darcy habits")}
    assert titles == {"Pride and Prejudice", "Atomic Habits"}


def test_fts_syntax_cannot_be_injected():
    assert to_fts_query('title:"x" OR (NEAR') == '"title"* AND "x"* AND "or"* AND "near"*'
    keyword_search('") OR * NEAR(')  # must not raise


def test_rrf_rewards_agreement():
    keyword = [(1, 9.0), (2, 5.0), (3, 1.0)]
    semantic = [(3, 0.9), (1, 0.8), (4, 0.7)]
    fused = [book for book, _ in rrf([keyword, semantic])]
    assert fused[0] == 1          # near the top of both lists
    assert set(fused) == {1, 2, 3, 4}
