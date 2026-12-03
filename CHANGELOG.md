# BookNook — Changelog

Every change to BookNook is recorded here, grouped by version, newest first.

**How entries are written**
- Each version has a date, a one-line goal, and sections: **Added**, **Changed**, **Fixed**, **Removed**, **Notes**.
- Each entry says *what* changed, *where* (files), and *why* (the reason or problem it solves).
- Work in progress goes under the newest version marked *(in progress)*. When that version is finished, it gets its date and a new version starts.

---

## Version 2 *(in progress)*

**Goal:** an evaluation set to measure search quality. It is a fixed list of test queries (plot descriptions, character names, titles), each with its known correct book, scored with recall@5 and MRR (mean reciprocal rank). Every later change to search, including the desktop and mobile apps, is measured against it.

---

## Version 1 — 2026-11-20 (baseline)

**Goal:** a private, AI-searchable library for the EPUB and PDF books on your laptop, running locally with free models and services.

This version is everything built before change tracking started. It is recorded as one release.

### Added — Ingestion (background indexing)
- **Folder scanning** (`backend/app/ingest/scanner.py`): recursive scan of `LIBRARY_DIRS` for `.epub` / `.pdf`. Uses a two-level change check: first (path, size, mtime), then SHA-256 of the file content. Moved or renamed files keep their highlights and progress. Deleted files are marked `missing`, not removed, so notes survive if the file comes back.
- **Parsers** (`backend/app/ingest/parsers.py`): EPUB is read with EbookLib + BeautifulSoup; PDF with PyMuPDF. Both return the same `ParsedBook` shape (adapter pattern), with title, author, description, year, page count, table of contents, text capped at 120k words, and cover. Short image-only PDFs are detected as **Handwritten Notes**.
- **Title/author cleanup** (`backend/app/ingest/metadata.py`): rejects junk metadata ("Microsoft Word - …", "user", publishers, websites), reorders "Last, First", fixes capitalisation, and guesses title and author from the filename ("Author - Title", "Title by Author").
- **Open Library enrichment** (`backend/app/ingest/enrich.py`): fills in description, subjects, year, cover and canonical author spelling. Includes a client-side rate limiter (1 req/s, or 3 req/s with `CONTACT_EMAIL`), retries with exponential backoff and jitter, a response cache (`api_cache` table, including negative caching of 404s), and a confident-match guard so short titles don't pick up a stranger's metadata.
- **Genre classifier** (`backend/app/ingest/genres.py`): one genre per book from a fixed list of 12. Stages, cheapest first: title regex, then Open Library subject rules, then zero-shot embedding similarity on the description, then the same on a sample of the book's text. Genres set by hand always win.
- **Character extraction** (`backend/app/ingest/characters.py`): spaCy `en_core_web_sm` NER (PERSON entities) on four evenly spaced windows totalling 40k words. Short forms are merged into full names ("Darcy" → "Mr. Darcy"); names with fewer than 5 mentions are dropped; at most 25 per book.
- **Chunking + embeddings** (`backend/app/ingest/pipeline.py`, `backend/app/search/embeddings.py`): per book, 1 summary chunk (title + author + description) plus up to 30 text chunks of 220 words, sampled evenly after skipping the front matter. Embedded with **BAAI/bge-small-en-v1.5** (384 dimensions, ONNX via fastembed, no PyTorch) and stored as float32 BLOBs.
- **Pipeline state machine**: `discovered → parsed → enriched → indexed`, or `error` on failure. Idempotent, so a crashed book is retried on the next scan.
- **Background worker** (`backend/app/worker.py`): a single-thread producer/consumer queue with de-duplication. Starts a scan on every app start. Limits CPU threads to 2 and pauses 1 s between books so the laptop stays usable.
- **Reclassify** (`reclassify_book`): redoes title, author and genre from metadata only, without re-embedding the full text.

### Added — Search
- **Keyword search** (`backend/app/search/keyword.py`): SQLite FTS5 with BM25 ranking. Column weights: title 10, author 6, characters 5, genre 3, description 1. Prefix matching works while typing. Tries AND first, then relaxes to OR. User input is reduced to safe tokens so FTS5 syntax can't be injected.
- **Semantic search** (`backend/app/search/semantic.py`): exact cosine similarity over an in-memory NumPy matrix. The matrix is rebuilt only when the `chunks` table changes. Summary chunks get a +0.05 boost; results are one entry per book.
- **Hybrid search** (`backend/app/search/hybrid.py`): Reciprocal Rank Fusion (k = 60), with keyword results weighted 1.2 and semantic 1.0. Falls back to keyword-only if the embedding model isn't available.
- **Plot search** (`backend/app/search/plot.py`): finds a book from a description of its story. Local semantic retrieval, then an LLM (`backend/app/llm.py`, any OpenAI-compatible API; default Groq `openai/gpt-oss-120b`, or Ollama for offline). The LLM checks the reader's own books first, then suggests other titles. Its answers are verified against the library and Open Library to drop invented books. Falls back to local results only when no LLM is available.

### Added — API (`backend/app/main.py`, FastAPI)
- Library: status, rescan, virtual folders by genre or author, book list with filters, sort and paging, book details, manual genre edit (`PATCH`).
- Files: book streaming with HTTP Range support (only files inside a library folder are served), covers with a fallback image.
- Search: `GET /api/search`, `POST /api/search/plot`.
- Reading data: highlights, bookmarks and progress endpoints.
- Local file paths and hashes are never sent to the browser.

### Added — Storage (`backend/app/db.py`)
- A single SQLite file in WAL mode, one connection per thread, writes serialised by a lock (`write_tx`).
- Tables: `books`, `characters`, `chunks`, `books_fts` (FTS5), `highlights`, `bookmarks`, `progress`, `api_cache`.
- A simple add-column migration system (first migration: `books.genre_manual`).

### Added — Frontend (`frontend/`, no build step)
- **Library page**: genre and author tabs, cover grid, search box with matched-character hints, a "Describe the plot" panel with "Not in your library" results, indexing status with live polling, rescan button.
- **Reader** (`frontend/js/reader.js`): one interface with two engines (strategy pattern).
  - EPUB: epub.js, with CFI locations and page counts cached in localStorage.
  - PDF: pdf.js, with a canvas plus text layer and highlights stored as fractions of the page.
  - Features: chapters panel, page numbers (e.g. 19 / 253), page slider and number input, four highlight colours (recolour or remove instead of duplicating), bookmarks, progress saved with a debounce and resumed on reopen, keyboard navigation, dark mode.

### Added — Tooling
- **CLI** (`backend/app/cli.py`): `ingest`, `reclassify`, `set-genre`, `search`, `plot`.
- **Tests** (`tests/`): search (title, prefix, character, genre, AND→OR, injection safety, RRF) and ingestion (name merging, genre rules, filename guessing, chunk sampling, NER sampling, junk authors, confident matching).
- **Configuration**: `.env` / `.env.example` settings, with defaults in `backend/app/config.py`.

### Notes
- Library at the time of this baseline: 185 books (129 PDF, 56 EPUB), 182 indexed, 1,604 characters, 4,059 embedded chunks.
- Known limitations:
  - No login: do not expose the app outside a trusted network.
  - PyMuPDF is AGPL-licensed.
  - The reader loads epub.js and pdf.js from a CDN, so it needs internet the first time.
  - Plot search sends book titles to the LLM provider.
- Roadmap carried forward:
  - an evaluation set with recall@5 and MRR
  - LLM re-ranking of plot candidates
  - a watchdog file watcher
  - a PWA with an offline cache
  - highlight notes and Markdown export
  - a public Gutenberg demo
  - an installable desktop app, then a mobile app
