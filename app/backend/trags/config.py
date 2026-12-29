"""Application paths and settings.

Everything the application creates lives under TRAGS_HOME. By default that is
the repository root (the directory containing ``app``, ``fixtures``, etc.).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple


DEFAULT_QA_THRESHOLDS = {
    "length_ratio_max": 2.5,
    "length_ratio_min": 0.15,
    "min_length_chars": 8,
    "inconsistency_min_chars": 3,
    "allow_bidi_controls": False,
    "require_arabic_plural_categories": True,
    "icu_enabled": True,
}

DEFAULT_ARABIC_PROFILE = {
    "variety": "MSA",
    "tone": "formal-neutral",
    "numerals": "arabic-indic",
    "punctuation": "arabic",
    "gender_policy": "flag",
    "default_gender": "neutral",
}

DEFAULT_OFFLINE_ONLY = True
MAX_UPLOAD_BYTES = 64 * 1024 * 1024  # 64 MB
MAX_SEGMENT_CHARS = 200_000
MAX_XML_DEPTH = 200

# ---------------------------------------------------------------------------
# Phase 2/3 local resource limits and defaults

MAX_TM_IMPORT_UNITS = 50_000
MAX_TERM_IMPORT_ROWS = 50_000
MAX_STYLE_DOC_BYTES = 2 * 1024 * 1024  # 2 MB plain text
MAX_TERM_CHARS = 500
MAX_LOCALE_SCOPE_CHARS = 120

# Default BGE-M3 location (never downloaded automatically).  The deterministic
# hashing provider is the offline fallback when no local BGE-M3 runtime/model
# is provisioned.
DEFAULT_EMBEDDING_MODEL_PATH = r"I:\.lmstudio\models\BGE-M3"
HASH_EMBEDDING_MODEL_ID = "trags-hash-v1"
HASH_EMBEDDING_DIM = 256

DEFAULT_RETRIEVAL_SETTINGS = {
    "embedding_provider": "auto",  # auto | hash | bge-m3
    "embedding_model_path": DEFAULT_EMBEDDING_MODEL_PATH,
    "max_examples": 5,
    "relevance_threshold": 0.35,
    "context_budget_chars": 6000,
    "fuzzy_min_score": 0.5,
    "style_whole_max_chars": 1200,
    "max_style_rules": 3,
}

# Local model generation (LM Studio's OpenAI-compatible endpoint).  The server
# is only ever contacted on localhost; nothing is downloaded.
DEFAULT_LLM_BASE_URL = "http://127.0.0.1:1234/v1"
DEFAULT_LLM_MODEL = "qwen3.5-9b"
DEFAULT_LLM_MODEL_PATH = r"I:\.lmstudio\models\Qwen3.5-9B-GGUF\Qwen3.5-9B-Q4_K_M.gguf"
DEFAULT_LLM_TIMEOUT_SECONDS = 120.0
MAX_PROMPT_CHARS_SMALL = 12000


def repository_root() -> Path:
    """Return the directory that contains app/backend/trags."""
    return Path(__file__).resolve().parents[3]


def resolve_home(explicit: Optional[os.PathLike] = None) -> Path:
    if explicit is not None:
        return Path(explicit).resolve()
    env = os.environ.get("TRAGS_HOME")
    if env:
        return Path(env).resolve()
    return repository_root()


@dataclass(frozen=True)
class AppPaths:
    root: Path

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def blobs(self) -> Path:
        return self.data / "blobs"

    @property
    def exports(self) -> Path:
        return self.data / "exports"

    @property
    def reports(self) -> Path:
        return self.data / "reports"

    @property
    def logs(self) -> Path:
        return self.data / "logs"

    @property
    def db_file(self) -> Path:
        return self.data / "trags.db"

    @property
    def frontend_dist(self) -> Path:
        # Built UI assets are code, not data: a custom TRAGS_HOME that has no
        # local build falls back to the repository's built frontend.
        local = self.root / "app" / "frontend" / "dist"
        if local.is_dir():
            return local
        return repository_root() / "app" / "frontend" / "dist"

    @property
    def templates(self) -> Path:
        return Path(__file__).resolve().parent / "templates"

    def ensure(self) -> "AppPaths":
        for directory in (self.data, self.blobs, self.exports, self.reports, self.logs):
            directory.mkdir(parents=True, exist_ok=True)
        return self


ALLOWED_HOSTS: Tuple[str, ...] = ("127.0.0.1", "localhost", "::1", "[::1]")
