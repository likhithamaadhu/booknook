# BookNook — a private, AI-searchable library for the books on your laptop

Point it at a folder of EPUB and PDF files. It builds a library with covers, groups books
into genre and author folders, searches by title, author, genre or **character name**, finds
a book from a **description of its plot**, and opens everything in a built-in reader with
chapters, page numbers (19 / 253), highlights and bookmarks.

Everything is free: local models for embeddings and character extraction, Open Library for
metadata and covers, and (optionally) Groq's free tier or a local Ollama model for plot search.
Your files are never moved or modified.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install torch --index-url https://download.pytorch.org/whl/cpu   # optional: small CPU-only torch
pip install -r requirements.txt
python -m spacy download en_core_web_sm

cp .env.example .env        # then set LIBRARY_DIRS (and LLM_API_KEY for plot search)
uvicorn backend.app.main:app --reload
```

Open http://127.0.0.1:8000. Indexing starts automatically; books appear as they finish.
API docs: http://127.0.0.1:8000/docs. Tests: `pytest -q`.

Read on your phone too: run `uvicorn backend.app.main:app --host 0.0.0.0` and open
`http://<laptop-ip>:8000` on the same Wi-Fi. (Only do this on a network you trust: there's no login yet.)

## How it works

```
 Books folder ─► scan (hash, detect changes) ─► parse (EPUB/PDF: metadata, chapters, text, cover)
              ─► enrich (Open Library: description, subjects, cover) ─► classify genre
              ─► characters (spaCy NER) ─► chunk + embed (bge-small) ─► SQLite + FTS5 index

 Browser ─► FastAPI ─► hybrid search (BM25 + vectors, fused with RRF)
                    ─► plot search (vector retrieval + LLM + Open Library verification)
                    ─► file streaming (HTTP Range) ─► epub.js / pdf.js reader
```

| Folder | What's inside |
| --- | --- |
| `backend/app/ingest/` | scanner, parsers, Open Library enrichment, genre classifier, character extraction, pipeline |
| `backend/app/search/` | embeddings, keyword (FTS5), semantic (cosine), hybrid (RRF), plot search |
| `backend/app/main.py` | REST API |
| `backend/app/worker.py` | background ingestion queue |
| `frontend/` | library page and reader (no build step) |
| `tests/` | search, ranking and ingestion tests |

## CLI

```bash
python -m backend.app.cli ingest                       # index everything now, in the foreground
python -m backend.app.cli reclassify                   # redo titles, authors and genres (fast, no re-indexing)
python -m backend.app.cli set-genre 173 "Thriller & Suspense"   # fix a genre by hand; reclassify keeps it
python -m backend.app.cli search "mrs danvers"
python -m backend.app.cli plot "a new bride lives in the shadow of her husband's dead first wife"
```

## Roadmap

- [ ] Evaluation set: 30 plot descriptions with known answers, track recall@5 and MRR
- [ ] LLM re-ranking of the top 10 plot candidates
- [ ] File watcher (watchdog) instead of rescan button
- [ ] PWA: installable on phone, offline cache for the current book
- [ ] Notes on highlights, export highlights to Markdown
- [ ] Public demo with Project Gutenberg books (never host your purchased books)
