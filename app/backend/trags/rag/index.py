"""Embedding index maintenance for TM units and style/reference sections.

Indexing rules (see README "RAG design"):

* Each TM unit is one record (never split or merged); its source text is
  embedded and the target + metadata stay on the unit row.
* Each style/reference section is one record; a short style guide is one
  section (the whole document).
* Any TM/style change updates the affected vectors immediately; when the
  embedding model changes the whole index is rebuilt.
* The singleton ``IndexState`` row records the active model, item counts and
  rebuild history so the UI/API can show index status.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import (
    EmbeddingVector,
    IndexState,
    StyleDocument,
    StyleSection,
    TmUnit,
    dumps_json,
    loads_json,
    utcnow,
)
from .embeddings import (
    EmbeddingProvider,
    EmbeddingUnavailable,
    bge_availability,
    resolve_provider,
)

logger = logging.getLogger("trags.rag.index")

ITEM_TM = "tm"
ITEM_STYLE = "style_section"
STATE_ID = 1


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _load_settings(session: Session) -> Dict[str, Any]:
    from ..services.settings_service import get_retrieval_settings

    return get_retrieval_settings(session)


def get_state(session: Session) -> IndexState:
    state = session.get(IndexState, STATE_ID)
    if state is None:
        state = IndexState(
            id=STATE_ID,
            embedding_model="",
            provider="",
            dim=0,
            tm_revision=0,
            style_revision=0,
            rebuild_count=0,
            last_rebuild_reason="initial",
            item_counts_json="{}",
        )
        session.add(state)
        session.flush()
    return state


def bump_tm_revision(session: Session, amount: int = 1) -> IndexState:
    state = get_state(session)
    state.tm_revision = int(state.tm_revision or 0) + amount
    state.updated_at = utcnow()
    return state


def bump_style_revision(session: Session, amount: int = 1) -> IndexState:
    state = get_state(session)
    state.style_revision = int(state.style_revision or 0) + amount
    state.updated_at = utcnow()
    return state


def _upsert_vector(
    session: Session,
    item_type: str,
    item_id: int,
    model: str,
    dim: int,
    digest: str,
    vector: Sequence[float],
) -> None:
    row = (
        session.query(EmbeddingVector)
        .filter(
            EmbeddingVector.item_type == item_type,
            EmbeddingVector.item_id == item_id,
            EmbeddingVector.model == model,
        )
        .first()
    )
    vector_json = json.dumps([float(x) for x in vector], separators=(",", ":"))
    if row is None:
        session.add(
            EmbeddingVector(
                item_type=item_type,
                item_id=item_id,
                model=model,
                dim=dim,
                content_hash=digest,
                vector_json=vector_json,
            )
        )
    else:
        row.dim = dim
        row.content_hash = digest
        row.vector_json = vector_json
        row.updated_at = utcnow()


def _delete_vectors(
    session: Session,
    item_type: str,
    item_ids: Optional[Iterable[int]] = None,
    model: Optional[str] = None,
) -> int:
    query = session.query(EmbeddingVector).filter(EmbeddingVector.item_type == item_type)
    if item_ids is not None:
        ids = [int(i) for i in item_ids]
        if not ids:
            return 0
        query = query.filter(EmbeddingVector.item_id.in_(ids))
    if model is not None:
        query = query.filter(EmbeddingVector.model == model)
    return query.delete(synchronize_session="fetch")


def _embed_in_batches(
    provider: EmbeddingProvider, texts: Sequence[str]
) -> List[List[float]]:
    out: List[List[float]] = []
    batch_size = 64
    for start in range(0, len(texts), batch_size):
        out.extend(provider.embed_texts(list(texts[start : start + batch_size])))
    return out


def _refresh_counts(session: Session, state: IndexState, model: str) -> None:
    # The session factory disables autoflush, so flush freshly added vectors
    # before counting them.
    session.flush()
    tm_count = (
        session.query(func.count(EmbeddingVector.id))
        .filter(EmbeddingVector.item_type == ITEM_TM, EmbeddingVector.model == model)
        .scalar()
        or 0
    )
    style_count = (
        session.query(func.count(EmbeddingVector.id))
        .filter(EmbeddingVector.item_type == ITEM_STYLE, EmbeddingVector.model == model)
        .scalar()
        or 0
    )
    state.item_counts_json = dumps_json({"tm": int(tm_count), "style_sections": int(style_count)})


def rebuild_index(
    session: Session,
    provider: Optional[EmbeddingProvider] = None,
    reason: str = "manual",
    settings: Optional[Dict[str, Any]] = None,
) -> IndexState:
    """Re-embed every TM unit and style section with ``provider``.

    Deletes every stored vector (including vectors from other models) so an
    embedding-model change never leaves stale vectors behind.
    """
    if provider is None:
        provider = resolve_provider(settings if settings is not None else _load_settings(session))
    state = get_state(session)
    previous_model = state.embedding_model or None
    # "fetch" removes rows that are already loaded in the identity map, so newly
    # inserted rows that reuse ids never collide with stale cached objects.
    session.query(EmbeddingVector).delete(synchronize_session="fetch")
    records: List[Tuple[str, int, str]] = []
    units = session.query(TmUnit).order_by(TmUnit.id.asc()).all()
    for unit in units:
        records.append((ITEM_TM, unit.id, unit.source_text or ""))
    sections = (
        session.query(StyleSection)
        .join(StyleDocument, StyleSection.document_id == StyleDocument.id)
        .order_by(StyleSection.id.asc())
        .all()
    )
    for section in sections:
        records.append((ITEM_STYLE, section.id, section.content or ""))
    if records:
        vectors = _embed_in_batches(provider, [rec[2] for rec in records])
        for (item_type, item_id, text), vector in zip(records, vectors):
            _upsert_vector(
                session,
                item_type,
                item_id,
                provider.model_id,
                provider.dim,
                content_hash(text),
                vector,
            )
    state.embedding_model = provider.model_id
    state.provider = provider.name
    state.dim = int(provider.dim)
    state.previous_model = previous_model if previous_model and previous_model != provider.model_id else None
    state.rebuild_count = int(state.rebuild_count or 0) + 1
    state.last_rebuild_reason = reason[:60]
    state.built_at = utcnow()
    state.updated_at = utcnow()
    state.tm_revision = int(state.tm_revision or 0) + 1
    state.style_revision = int(state.style_revision or 0) + 1
    state.item_counts_json = dumps_json({"tm": len(units), "style_sections": len(sections)})
    session.flush()
    logger.info(
        "index rebuilt reason=%s model=%s tm=%d sections=%d",
        reason,
        provider.model_id,
        len(units),
        len(sections),
    )
    return state


def _task_kind_missing_sets(
    state: IndexState, provider: EmbeddingProvider, session: Session
) -> Tuple[List[int], List[int], List[int], List[int]]:
    """Return (tm_missing, tm_stale, style_missing, style_stale) vector owners."""
    tm_units = session.query(TmUnit.id, TmUnit.source_text).all()
    tm_vectors = {
        row.item_id: row
        for row in session.query(EmbeddingVector)
        .filter(EmbeddingVector.item_type == ITEM_TM, EmbeddingVector.model == provider.model_id)
        .all()
    }
    tm_missing: List[int] = []
    tm_stale: List[int] = []
    for unit_id, source_text in tm_units:
        row = tm_vectors.get(unit_id)
        if row is None:
            tm_missing.append(unit_id)
        elif row.content_hash != content_hash(source_text or ""):
            tm_stale.append(unit_id)
    unit_ids = {u[0] for u in tm_units}
    tm_stale.extend(vid for vid in tm_vectors if vid not in unit_ids)

    sections = session.query(StyleSection.id, StyleSection.content).all()
    style_vectors = {
        row.item_id: row
        for row in session.query(EmbeddingVector)
        .filter(
            EmbeddingVector.item_type == ITEM_STYLE,
            EmbeddingVector.model == provider.model_id,
        )
        .all()
    }
    style_missing: List[int] = []
    style_stale: List[int] = []
    for section_id, content_text in sections:
        row = style_vectors.get(section_id)
        if row is None:
            style_missing.append(section_id)
        elif row.content_hash != content_hash(content_text or ""):
            style_stale.append(section_id)
    section_ids = {s[0] for s in sections}
    style_stale.extend(vid for vid in style_vectors if vid not in section_ids)
    return tm_missing, tm_stale, style_missing, style_stale


def ensure_index(
    session: Session,
    provider: Optional[EmbeddingProvider] = None,
    settings: Optional[Dict[str, Any]] = None,
) -> Tuple[EmbeddingProvider, IndexState]:
    """Make sure the persisted index matches the active model and DB contents.

    Rebuilds when the embedding model/dimension changed or when vector counts
    or content hashes drifted (for example after an external DB change).
    """
    settings = settings if settings is not None else _load_settings(session)
    if provider is None:
        provider = resolve_provider(settings)
    state = get_state(session)
    if state.embedding_model == "":
        state = rebuild_index(session, provider, "initial", settings=settings)
        return provider, state
    if state.embedding_model != provider.model_id or int(state.dim or 0) != int(provider.dim):
        state = rebuild_index(session, provider, "model_changed", settings=settings)
        return provider, state
    tm_missing, tm_stale, style_missing, style_stale = _task_kind_missing_sets(
        state, provider, session
    )
    if tm_missing or tm_stale or style_missing or style_stale:
        state = rebuild_index(session, provider, "revision_mismatch", settings=settings)
        return provider, state
    # Keep the stored item counts truthful.
    new_counts = dumps_json(
        {
            "tm": session.query(func.count(EmbeddingVector.id))
            .filter(EmbeddingVector.item_type == ITEM_TM, EmbeddingVector.model == provider.model_id)
            .scalar()
            or 0,
            "style_sections": session.query(func.count(EmbeddingVector.id))
            .filter(
                EmbeddingVector.item_type == ITEM_STYLE,
                EmbeddingVector.model == provider.model_id,
            )
            .scalar()
            or 0,
        }
    )
    if state.item_counts_json != new_counts:
        state.item_counts_json = new_counts
        state.updated_at = utcnow()
        session.flush()
    return provider, state


def tm_changed(
    session: Session,
    *,
    created: Sequence[TmUnit] = (),
    updated: Sequence[TmUnit] = (),
    deleted_ids: Sequence[int] = (),
    full: bool = False,
    provider: Optional[EmbeddingProvider] = None,
    settings: Optional[Dict[str, Any]] = None,
) -> IndexState:
    """Update vectors after TM rows were added/changed/removed (no commit)."""
    settings = settings if settings is not None else _load_settings(session)
    if provider is None:
        provider = resolve_provider(settings)
    state = get_state(session)
    if full or state.embedding_model in ("", None) or state.embedding_model != provider.model_id or int(state.dim or 0) != int(provider.dim):
        reason = "model_changed" if state.embedding_model and state.embedding_model != provider.model_id else ("full_sync" if full else "initial")
        return rebuild_index(session, provider, reason, settings=settings)
    if deleted_ids:
        _delete_vectors(session, ITEM_TM, item_ids=list(deleted_ids), model=provider.model_id)
    targets: List[TmUnit] = [u for u in list(created) + list(updated) if u.id is not None]
    if targets:
        texts = [unit.source_text or "" for unit in targets]
        vectors = _embed_in_batches(provider, texts)
        for unit, text, vector in zip(targets, texts, vectors):
            _upsert_vector(
                session,
                ITEM_TM,
                unit.id,
                provider.model_id,
                provider.dim,
                content_hash(text),
                vector,
            )
    state.tm_revision = int(state.tm_revision or 0) + 1
    state.built_at = utcnow()
    state.updated_at = utcnow()
    _refresh_counts(session, state, provider.model_id)
    session.flush()
    return state


def style_changed(
    session: Session,
    *,
    created_sections: Sequence[StyleSection] = (),
    deleted_section_ids: Sequence[int] = (),
    full: bool = False,
    provider: Optional[EmbeddingProvider] = None,
    settings: Optional[Dict[str, Any]] = None,
) -> IndexState:
    """Update vectors after style/reference sections were added or removed."""
    settings = settings if settings is not None else _load_settings(session)
    if provider is None:
        provider = resolve_provider(settings)
    state = get_state(session)
    if full or state.embedding_model in ("", None) or state.embedding_model != provider.model_id or int(state.dim or 0) != int(provider.dim):
        reason = "model_changed" if state.embedding_model and state.embedding_model != provider.model_id else ("full_sync" if full else "initial")
        return rebuild_index(session, provider, reason, settings=settings)
    if deleted_section_ids:
        _delete_vectors(session, ITEM_STYLE, item_ids=list(deleted_section_ids), model=provider.model_id)
    sections: List[StyleSection] = [s for s in list(created_sections) if s.id is not None]
    if sections:
        texts = [section.content or "" for section in sections]
        vectors = _embed_in_batches(provider, texts)
        for section, text, vector in zip(sections, texts, vectors):
            _upsert_vector(
                session,
                ITEM_STYLE,
                section.id,
                provider.model_id,
                provider.dim,
                content_hash(text),
                vector,
            )
    state.style_revision = int(state.style_revision or 0) + 1
    state.built_at = utcnow()
    state.updated_at = utcnow()
    _refresh_counts(session, state, provider.model_id)
    session.flush()
    return state


def load_vectors(session: Session, model: str) -> Dict[str, Dict[int, List[float]]]:
    """Return {item_type: {item_id: vector}} for the active model."""
    out: Dict[str, Dict[int, List[float]]] = {ITEM_TM: {}, ITEM_STYLE: {}}
    rows = session.query(EmbeddingVector).filter(EmbeddingVector.model == model).all()
    for row in rows:
        if row.item_type not in out:
            out[row.item_type] = {}
        try:
            vector = loads_json(row.vector_json, [])
        except Exception:
            vector = []
        if isinstance(vector, list):
            out[row.item_type][row.item_id] = [float(x) for x in vector if isinstance(x, (int, float))]
    return out


def index_status(session: Session, settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Describe configured/active providers and index state (no side effects)."""
    settings = settings if settings is not None else _load_settings(session)
    state = session.get(IndexState, STATE_ID)
    pref = str(settings.get("embedding_provider", "auto"))
    model_path = str(settings.get("embedding_model_path", ""))
    bge_info = bge_availability(model_path)
    active: Dict[str, Any]
    try:
        provider = resolve_provider(settings)
        active = provider.info()
    except EmbeddingUnavailable as exc:
        active = {"name": "", "model_id": "", "dim": 0, "error": str(exc)}
    counts = {
        "tm_units": session.query(func.count(TmUnit.id)).scalar() or 0,
        "style_sections": session.query(func.count(StyleSection.id)).scalar() or 0,
    }
    stored = None
    if state is not None:
        stored = {
            "embedding_model": state.embedding_model,
            "provider": state.provider,
            "dim": state.dim,
            "item_counts": loads_json(state.item_counts_json, {}),
            "rebuild_count": state.rebuild_count,
            "last_rebuild_reason": state.last_rebuild_reason,
            "previous_model": state.previous_model,
            "built_at": (
                state.built_at.strftime("%Y-%m-%dT%H:%M:%S") + "Z" if state.built_at else None
            ),
        }
    return {
        "configured_provider": pref,
        "embedding_model_path": model_path,
        "bge_m3": bge_info,
        "active_provider": active,
        "db_counts": counts,
        "index": stored,
        "needs_rebuild": bool(
            stored is None
            or stored["embedding_model"] != active.get("model_id")
            or any(
                (stored["item_counts"] or {}).get(k, -1) != v
                for k, v in (("tm", counts["tm_units"]), ("style_sections", counts["style_sections"]))
            )
        ),
    }
