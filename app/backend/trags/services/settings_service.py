"""Retrieval and local-model settings (stored locally, never logged)."""

from __future__ import annotations

import os
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from ..config import (
    DEFAULT_EMBEDDING_MODEL_PATH,
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    DEFAULT_LLM_MODEL_PATH,
    DEFAULT_LLM_TIMEOUT_SECONDS,
    DEFAULT_RETRIEVAL_SETTINGS,
)
from ..db import AppSetting, IndexState, dumps_json, loads_json, utcnow
from .audit import add_audit
from .errors import ValidationError

RETRIEVAL_KEY = "retrieval"
LLM_KEY = "llm"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _get_stored(session: Session, key: str) -> Dict[str, Any]:
    row = session.get(AppSetting, key)
    if row is None:
        return {}
    value = loads_json(row.value_json, {})
    return value if isinstance(value, dict) else {}


def _store(session: Session, key: str, value: Dict[str, Any]) -> None:
    row = session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value_json=dumps_json(value), updated_at=utcnow()))
    else:
        row.value_json = dumps_json(value)
        row.updated_at = utcnow()


# ---------------------------------------------------------------------------
# Retrieval settings


def validate_retrieval_settings(raw: Any, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValidationError("Retrieval settings must be an object.")
    unknown = [key for key in raw if key not in DEFAULT_RETRIEVAL_SETTINGS]
    if unknown:
        raise ValidationError("Unknown retrieval setting.")
    merged = dict(DEFAULT_RETRIEVAL_SETTINGS)
    if base:
        merged.update(base)
    if "embedding_provider" in raw:
        provider = raw["embedding_provider"]
        if provider not in ("auto", "hash", "bge-m3"):
            raise ValidationError("embedding_provider must be 'auto', 'hash' or 'bge-m3'.")
        merged["embedding_provider"] = provider
    if "embedding_model_path" in raw:
        path = raw["embedding_model_path"]
        if not isinstance(path, str) or len(path.strip()) > 500:
            raise ValidationError("embedding_model_path must be a path string (max 500 characters).")
        merged["embedding_model_path"] = path.strip() or DEFAULT_EMBEDDING_MODEL_PATH

    def number(key: str, low: float, high: float, integer: bool = False, exclusive_low: bool = False) -> None:
        if key not in raw:
            return
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError("Setting '%s' must be a number." % key)
        if value != value:  # NaN
            raise ValidationError("Setting '%s' must be a number." % key)
        if integer and int(value) != value:
            raise ValidationError("Setting '%s' must be a whole number." % key)
        too_low = value <= low if exclusive_low else value < low
        if too_low or value > high:
            raise ValidationError("Setting '%s' is outside the allowed range." % key)
        merged[key] = int(value) if integer else float(value)

    number("max_examples", 1, 20, integer=True)
    number("relevance_threshold", 0.0, 1.0)
    number("context_budget_chars", 500, 100_000, integer=True)
    number("fuzzy_min_score", 0.0, 1.0)
    number("style_whole_max_chars", 200, 20_000, integer=True)
    number("max_style_rules", 0, 10, integer=True)
    return merged


def get_retrieval_settings(session: Session) -> Dict[str, Any]:
    stored = _get_stored(session, RETRIEVAL_KEY)
    merged = dict(DEFAULT_RETRIEVAL_SETTINGS)
    merged.update(stored)
    return merged


def update_retrieval_settings(session: Session, payload: Any) -> Dict[str, Any]:
    current = get_retrieval_settings(session)
    merged = validate_retrieval_settings(payload if payload is not None else {}, base=current)
    _store(session, RETRIEVAL_KEY, merged)
    add_audit(
        session,
        "settings.retrieval",
        details={
            "embedding_provider": merged["embedding_provider"],
            "max_examples": merged["max_examples"],
            "relevance_threshold": merged["relevance_threshold"],
            "context_budget_chars": merged["context_budget_chars"],
            "provider_changed": merged["embedding_provider"] != current.get("embedding_provider")
            or merged["embedding_model_path"] != current.get("embedding_model_path"),
        },
    )
    session.commit()
    return merged


def apply_retrieval_settings(session: Session, payload: Any) -> Dict[str, Any]:
    """Validate, store and apply retrieval settings; rebuild on model change."""
    from ..rag import index as rag_index
    from ..rag.embeddings import EmbeddingUnavailable, bge_availability, resolve_provider

    current = get_retrieval_settings(session)
    merged = validate_retrieval_settings(payload if payload is not None else {}, base=current)
    if merged["embedding_provider"] == "bge-m3":
        availability = bge_availability(merged["embedding_model_path"])
        if not availability["available"]:
            raise ValidationError(
                "BGE-M3 cannot be used: %s. Nothing was downloaded; the deterministic local "
                "provider is available." % availability["reason"],
                code="embedding_unavailable",
            )
    try:
        provider = resolve_provider(merged)
    except EmbeddingUnavailable as exc:
        raise ValidationError(str(exc), code="embedding_unavailable")
    state = session.get(IndexState, 1)
    old_model = state.embedding_model if state is not None else ""
    old_dim = int(state.dim or 0) if state is not None else 0
    _store(session, RETRIEVAL_KEY, merged)
    add_audit(
        session,
        "settings.retrieval",
        details={
            "embedding_provider": merged["embedding_provider"],
            "active_model": provider.model_id,
            "max_examples": merged["max_examples"],
            "relevance_threshold": merged["relevance_threshold"],
            "context_budget_chars": merged["context_budget_chars"],
            "provider_changed": merged["embedding_provider"] != current.get("embedding_provider")
            or merged["embedding_model_path"] != current.get("embedding_model_path"),
        },
    )
    session.commit()
    result: Dict[str, Any] = {"settings": merged, "rebuilt": False, "active_provider": provider.info()}
    needs_rebuild = bool(old_model) and (old_model != provider.model_id or old_dim != int(provider.dim))
    if needs_rebuild:
        try:
            rag_index.rebuild_index(session, provider=provider, reason="model_changed", settings=merged)
            session.commit()
            result["rebuilt"] = True
        except Exception:
            session.rollback()
            raise
    return result


# ---------------------------------------------------------------------------
# Local LLM settings


def validate_llm_base_url(value: Any) -> str:
    from .llm_service import validate_loopback_base_url

    return validate_loopback_base_url(value)


def get_llm_settings(session: Session) -> Dict[str, Any]:
    """Internal settings including a possibly configured API key (never logged)."""
    stored = _get_stored(session, LLM_KEY)
    base_url = stored.get("base_url") or os.environ.get("TRAGS_LLM_BASE_URL") or DEFAULT_LLM_BASE_URL
    model = stored.get("model") or os.environ.get("TRAGS_LLM_MODEL") or DEFAULT_LLM_MODEL
    model_path = (
        stored.get("model_path") or os.environ.get("TRAGS_LLM_MODEL_PATH") or DEFAULT_LLM_MODEL_PATH
    )
    api_key = stored.get("api_key") or os.environ.get("TRAGS_LLM_API_KEY") or ""
    timeout: Any = stored.get("timeout_seconds")
    if timeout is None:
        env_timeout = os.environ.get("TRAGS_LLM_TIMEOUT")
        try:
            timeout = float(env_timeout) if env_timeout else DEFAULT_LLM_TIMEOUT_SECONDS
        except ValueError:
            timeout = DEFAULT_LLM_TIMEOUT_SECONDS
    return {
        "base_url": str(base_url).rstrip("/"),
        "model": str(model),
        "model_path": str(model_path),
        "api_key": str(api_key),
        "timeout_seconds": float(timeout),
    }


def public_llm_settings(session: Session) -> Dict[str, Any]:
    internal = get_llm_settings(session)
    parsed = urlparse(internal["base_url"])
    return {
        "base_url": internal["base_url"],
        "model": internal["model"],
        "model_path": internal["model_path"],
        "timeout_seconds": internal["timeout_seconds"],
        "api_key_set": bool(internal["api_key"]),
        "loopback_only": (parsed.hostname or "").lower() in _LOOPBACK_HOSTS,
    }


def update_llm_settings(session: Session, payload: Any) -> Dict[str, Any]:
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValidationError("LLM settings must be an object.")
    allowed = {"base_url", "model", "model_path", "timeout_seconds", "api_key"}
    if any(key not in allowed for key in payload):
        raise ValidationError("Unknown LLM setting.")
    current = _get_stored(session, LLM_KEY)
    merged = dict(current)
    if "base_url" in payload:
        merged["base_url"] = validate_llm_base_url(payload["base_url"])
    if "model" in payload:
        model = payload["model"]
        if not isinstance(model, str) or not model.strip() or len(model.strip()) > 120:
            raise ValidationError("model must be a non-empty string (max 120 characters).")
        merged["model"] = model.strip()
    if "model_path" in payload:
        model_path = payload["model_path"]
        if not isinstance(model_path, str) or not model_path.strip() or len(model_path.strip()) > 500:
            raise ValidationError("model_path must be a non-empty path string.")
        merged["model_path"] = model_path.strip()
    if "timeout_seconds" in payload:
        timeout = payload["timeout_seconds"]
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not (1 <= timeout <= 600):
            raise ValidationError("timeout_seconds must be between 1 and 600.")
        merged["timeout_seconds"] = float(timeout)
    if "api_key" in payload:
        api_key = payload["api_key"]
        if api_key is None or api_key == "":
            merged.pop("api_key", None)
        elif isinstance(api_key, str) and len(api_key) <= 500:
            merged["api_key"] = api_key
        else:
            raise ValidationError("api_key must be a string (max 500 characters).")
    _store(session, LLM_KEY, merged)
    add_audit(
        session,
        "settings.llm",
        details={
            "base_url": merged.get("base_url", DEFAULT_LLM_BASE_URL),
            "model": merged.get("model", DEFAULT_LLM_MODEL),
            "api_key_changed": "api_key" in payload,
        },
    )
    session.commit()
    return public_llm_settings(session)
