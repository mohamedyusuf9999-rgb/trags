"""Local embedding providers.

The default provider is a deterministic hashing/lexical vectorizer implemented
with the Python standard library only.  It needs no model files and never
downloads anything.  An optional BGE-M3 adapter is available *only* when the
user has provisioned a local model directory and an optional runtime; it
never contacts the network and never downloads weights or tokenizers.
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from ..config import (
    DEFAULT_EMBEDDING_MODEL_PATH,
    HASH_EMBEDDING_DIM,
    HASH_EMBEDDING_MODEL_ID,
)
from ..textmatch import tokenize

try:  # Python 3.8 has no builtin generic aliases at runtime; annotations are strings.
    pass
except Exception:  # pragma: no cover
    pass


class EmbeddingUnavailable(RuntimeError):
    """Raised when an explicitly requested embedding provider cannot run."""


class EmbeddingProvider:
    name = "base"
    model_id = "base"
    dim = 0
    detail: Dict[str, Any] = {}

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        raise NotImplementedError

    def embed(self, text: str) -> List[float]:
        return self.embed_texts([text])[0]

    def info(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "model_id": self.model_id,
            "dim": self.dim,
            "detail": dict(self.detail),
        }


class HashingEmbeddingProvider(EmbeddingProvider):
    """Deterministic signed feature-hashing vectorizer (tokens + char trigrams).

    Features are hashed with BLAKE2b (not Python's randomized ``hash``) so the
    vectors are identical across runs and processes.
    """

    name = "hash"

    def __init__(self, dim: int = HASH_EMBEDDING_DIM):
        if dim <= 0 or dim > 4096:
            raise ValueError("Invalid hashing embedding dimension")
        self.dim = int(dim)
        self.model_id = HASH_EMBEDDING_MODEL_ID
        self.detail = {"kind": "deterministic-hash", "offline": True, "downloads": False}

    def _features(self, text: str) -> List[tuple]:
        tokens = tokenize(text)
        features: List[tuple] = []
        for token in tokens:
            weight = 1.0
            if token.startswith("ال") and len(token) > 4:
                # Arabic definite article: keep the token and also index the stem.
                features.append((token[2:], 0.8))
            features.append((token, weight))
            if len(token) >= 3:
                padded = "#" + token + "#"
                for i in range(0, len(padded) - 2):
                    features.append(("~" + padded[i : i + 3], 0.35))
        return features

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        out: List[List[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for feature, weight in self._features(text or ""):
                digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
                index = int.from_bytes(digest[:4], "big") % self.dim
                sign = 1.0 if (digest[4] & 1) else -1.0
                vec[index] += sign * weight
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0.0:
                vec = [round(v / norm, 6) for v in vec]
            out.append(vec)
        return out


class BgeM3EmbeddingProvider(EmbeddingProvider):
    """Optional local BGE-M3 adapter (only if the user provisioned everything).

    Requires (a) a local model directory at ``model_path`` and (b) the optional
    ``sentence_transformers`` package installed in the virtual environment.
    Loading is strictly local: no download, no network call.
    """

    name = "bge-m3"
    model_id = "bge-m3"

    def __init__(self, model_path: str = DEFAULT_EMBEDDING_MODEL_PATH):
        self.model_path = str(model_path or "")
        path = Path(self.model_path) if self.model_path else None
        if path is None or not path.is_dir():
            raise EmbeddingUnavailable(
                "BGE-M3 model directory was not found locally; nothing was downloaded."
            )
        try:
            from sentence_transformers import SentenceTransformer  # type: ignore
        except Exception:
            raise EmbeddingUnavailable(
                "The optional sentence_transformers runtime is not installed; "
                "BGE-M3 cannot be used. The deterministic local provider is available."
            )
        try:
            self._model = SentenceTransformer(
                self.model_path, device="cpu", local_files_only=True
            )
        except TypeError:  # older versions without local_files_only
            self._model = SentenceTransformer(self.model_path, device="cpu")
        except Exception as exc:
            raise EmbeddingUnavailable(
                "BGE-M3 could not be loaded from the local directory (%s)." % type(exc).__name__
            )
        dim = None
        try:
            dim = int(self._model.get_sentence_embedding_dimension())
        except Exception:
            dim = 1024
        self.dim = dim or 1024
        self.detail = {"kind": "local-sentence-transformers", "path": self.model_path}

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        vectors = self._model.encode(list(texts), normalize_embeddings=True)
        return [[round(float(x), 6) for x in vec] for vec in vectors]


_BGE_CACHE: Dict[str, BgeM3EmbeddingProvider] = {}


def bge_availability(model_path: str) -> Dict[str, Any]:
    """Report whether the optional BGE-M3 adapter could run, without loading it."""
    path = Path(str(model_path or ""))
    result: Dict[str, Any] = {
        "model_path": str(model_path or ""),
        "path_exists": path.is_dir(),
        "runtime_installed": False,
        "available": False,
        "reason": "",
    }
    try:
        import importlib.util

        result["runtime_installed"] = importlib.util.find_spec("sentence_transformers") is not None
    except Exception:
        result["runtime_installed"] = False
    if not result["path_exists"]:
        result["reason"] = "model directory not found locally"
    elif not result["runtime_installed"]:
        result["reason"] = "optional sentence_transformers runtime not installed"
    else:
        result["available"] = True
        result["reason"] = "ready"
    return result


def resolve_provider(settings: Optional[Dict[str, Any]] = None) -> EmbeddingProvider:
    """Select the embedding provider according to retrieval settings.

    ``auto`` prefers BGE-M3 only when it is genuinely available locally and
    otherwise uses the deterministic hashing provider.  ``bge-m3`` explicitly
    raises ``EmbeddingUnavailable`` when it cannot run (never downloads).
    """
    settings = dict(settings or {})
    pref = str(settings.get("embedding_provider", "auto") or "auto").lower()
    model_path = str(settings.get("embedding_model_path", DEFAULT_EMBEDDING_MODEL_PATH) or "")
    if pref == "hash":
        return HashingEmbeddingProvider()
    if pref == "bge-m3":
        if model_path not in _BGE_CACHE:
            _BGE_CACHE[model_path] = BgeM3EmbeddingProvider(model_path)
        return _BGE_CACHE[model_path]
    if pref != "auto":
        raise EmbeddingUnavailable("Unknown embedding provider setting")
    availability = bge_availability(model_path)
    if availability["available"]:
        try:
            if model_path not in _BGE_CACHE:
                _BGE_CACHE[model_path] = BgeM3EmbeddingProvider(model_path)
            return _BGE_CACHE[model_path]
        except EmbeddingUnavailable:
            pass
    return HashingEmbeddingProvider()
