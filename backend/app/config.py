"""App settings, read from environment variables (or a .env file).

Everything has a sensible default so the app runs with zero configuration.
Only the LLM settings are needed for "describe the plot" search.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Tiny .env loader so we don't need python-dotenv as a dependency."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


ROOT = Path(__file__).resolve().parents[2]
_load_dotenv(ROOT / ".env")

# Cap the CPU threads that PyTorch / NumPy may use, so indexing doesn't freeze the laptop.
# Must be set before torch or numpy is imported, which is why it lives here.
_threads = os.getenv("INGEST_THREADS", "2")
for _var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_var, _threads)
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def _paths(raw: str) -> list[Path]:
    return [Path(p).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip()]


@dataclass(frozen=True)
class Settings:
    # Folders to scan for books. Several folders: separate with ":" (macOS/Linux) or ";" (Windows).
    library_dirs: list[Path] = field(
        default_factory=lambda: _paths(os.getenv("LIBRARY_DIRS", str(Path.home() / "Books")))
    )
    data_dir: Path = Path(os.getenv("DATA_DIR", str(ROOT / "data"))).expanduser().resolve()

    # Local models
    embedding_model: str = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
    spacy_model: str = os.getenv("SPACY_MODEL", "en_core_web_sm")

    # Any OpenAI-compatible endpoint: Groq (default), Ollama, OpenRouter...
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")

    # Open Library asks identified clients to send a contact in the User-Agent (3 req/s instead of 1).
    contact_email: str = os.getenv("CONTACT_EMAIL", "")
    enrich_online: bool = os.getenv("ENRICH_ONLINE", "1") == "1"

    # Ingestion tuning: these keep the laptop usable while it indexes
    ingest_threads: int = int(os.getenv("INGEST_THREADS", "2"))           # CPU cores the models may use
    ingest_pause_seconds: float = float(os.getenv("INGEST_PAUSE_SECONDS", "1"))  # rest between books
    ner_max_words: int = int(os.getenv("NER_MAX_WORDS", "40000"))         # text sampled for character names
    chunk_words: int = int(os.getenv("CHUNK_WORDS", "220"))
    max_chunks_per_book: int = int(os.getenv("MAX_CHUNKS_PER_BOOK", "30"))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "library.db"

    @property
    def covers_dir(self) -> Path:
        return self.data_dir / "covers"

    @property
    def user_agent(self) -> str:
        contact = f" ({self.contact_email})" if self.contact_email else ""
        return f"BookNook/0.1{contact}"

    @property
    def llm_enabled(self) -> bool:
        # Ollama needs no key, so a localhost URL counts as configured.
        return bool(self.llm_api_key) or "localhost" in self.llm_base_url or "127.0.0.1" in self.llm_base_url


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.covers_dir.mkdir(parents=True, exist_ok=True)
