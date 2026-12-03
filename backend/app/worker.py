"""Background ingestion worker: a producer/consumer queue on one thread.

The API thread only *enqueues* work (fast, returns immediately). One worker thread
processes books in order. One worker is deliberate: SQLite has a single writer, and
CPU-bound steps (NER, embeddings) wouldn't get faster with more threads under the GIL.
Scaling out would mean a real queue (Redis + RQ/Celery) and worker processes.
"""
from __future__ import annotations

import logging
import queue
import threading
import time

from .config import settings
from .ingest.pipeline import process_book
from .ingest.scanner import scan

log = logging.getLogger(__name__)


class IngestWorker:
    def __init__(self) -> None:
        self._q: queue.Queue[int] = queue.Queue()
        self._queued: set[int] = set()
        self._lock = threading.Lock()
        self.current: int | None = None
        self.scanning = False
        threading.Thread(target=self._run, daemon=True, name="ingest").start()

    def enqueue(self, book_ids: list[int]) -> int:
        added = 0
        with self._lock:
            for i in book_ids:
                if i not in self._queued:  # de-duplicate: a book is queued at most once
                    self._queued.add(i)
                    self._q.put(i)
                    added += 1
        return added

    def scan_and_enqueue(self) -> None:
        def job():
            self.scanning = True
            try:
                ids = scan(settings.library_dirs)
                log.info("Scan found %d book(s) to process", len(ids))
                self.enqueue(ids)
            finally:
                self.scanning = False

        threading.Thread(target=job, daemon=True, name="scan").start()

    def status(self) -> dict:
        return {"scanning": self.scanning, "queued": self._q.qsize(), "current_book_id": self.current}

    def _run(self) -> None:
        while True:
            book_id = self._q.get()
            self.current = book_id
            try:
                process_book(book_id)
                time.sleep(settings.ingest_pause_seconds)  # let the laptop breathe between books
            finally:
                with self._lock:
                    self._queued.discard(book_id)
                self.current = None
                self._q.task_done()


worker = IngestWorker()
