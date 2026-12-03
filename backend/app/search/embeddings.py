"""Local text embeddings with BAAI/bge-small-en-v1.5 (384 dims), run through fastembed.

Why fastembed instead of sentence-transformers?
  sentence-transformers needs PyTorch: a ~2 GB install and roughly 1 GB of RAM at
  runtime, just to run a 33M-parameter model. fastembed runs the same model exported to
  ONNX on ONNX Runtime: a small install and a few hundred MB of RAM, with the same
  vectors (quality is unchanged). Good trade-off to mention in interviews: pick the
  runtime to fit the deployment, not the other way round.

- Lazy loading: the model loads on first use, so the API starts instantly.
- Vectors are L2-normalised, so cosine similarity is just a dot product.
- bge models expect an instruction prefix on *queries* (not on documents) for retrieval.
"""
from __future__ import annotations

import threading

import numpy as np

from ..config import settings

QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
DIM = 384

_model = None
_lock = threading.Lock()


def _get_model():
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from fastembed import TextEmbedding

                _model = TextEmbedding(
                    model_name=settings.embedding_model,
                    cache_dir=str(settings.data_dir / "models"),
                    threads=settings.ingest_threads,  # don't grab every core
                )
    return _model


def _normalise(vecs: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return (vecs / np.clip(norms, 1e-12, None)).astype(np.float32)


def embed_documents(texts: list[str]) -> np.ndarray:
    if not texts:
        return np.zeros((0, DIM), dtype=np.float32)
    vecs = np.array(list(_get_model().embed(texts, batch_size=8)), dtype=np.float32)
    return _normalise(vecs)


def embed_query(text: str) -> np.ndarray:
    vec = np.array(list(_get_model().embed([QUERY_PREFIX + text])), dtype=np.float32)
    return _normalise(vec)[0]


def to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)
