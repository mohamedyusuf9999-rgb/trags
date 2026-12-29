"""Hybrid retrieval for translation proposals and the side panel.

Retrieval is deterministic and fully local.  It filters translation memory,
term base, style/reference material and neighbor segments by project, client,
domain and language pair, then combines fuzzy matching, full-text overlap and
vector similarity.  Approved, same-scope and recent units are preferred when
ranking.  The retrieved items for a segment version are persisted so the UI
can show exactly what was sent to the model.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from ..config import HASH_EMBEDDING_MODEL_ID
from ..db import (
    Document,
    IndexState,
    Project,
    RetrievalRecord,
    Segment,
    StyleDocument,
    StyleSection,
    TmUnit,
    dumps_json,
    loads_json,
)
from ..rag import index as rag_index
from ..rag.embeddings import EmbeddingProvider, EmbeddingUnavailable
from ..textmatch import (
    cosine_similarity,
    fuzzy_similarity,
    lexical_overlap,
    normalize_match_text,
)
from . import term_service
from .errors import ValidationError
from .projects import iso_utc
from .settings_service import get_retrieval_settings

logger = logging.getLogger("trags.retrieval")

MAX_REFERENCE_SECTIONS = 2
NEIGHBOR_TEXT_LIMIT = 1000

# Weights for the combined relevance score (sum = 1.0).
W_FUZZY = 0.45
W_FULLTEXT = 0.25
W_VECTOR = 0.30

# Ranking boosts (never change the raw relevance used for the threshold).
BOOST_APPROVED = 0.05
BOOST_SAME_DOMAIN = 0.03
BOOST_SAME_CLIENT = 0.02
BOOST_SAME_PROJECT = 0.01


def segment_locales(document: Document, segment: Segment, project: Project) -> Tuple[str, str]:
    src = segment.source_locale or document.source_locale or project.source_locale or "en"
    tgt = segment.target_locale or document.target_locale or project.target_locale or "ar"
    return src, tgt


def _settings_digest(settings: Dict[str, Any]) -> str:
    relevant = {
        "max_examples": settings.get("max_examples"),
        "relevance_threshold": settings.get("relevance_threshold"),
        "fuzzy_min_score": settings.get("fuzzy_min_score"),
        "style_whole_max_chars": settings.get("style_whole_max_chars"),
        "max_style_rules": settings.get("max_style_rules"),
        "context_budget_chars": settings.get("context_budget_chars"),
    }
    return hashlib.sha256(dumps_json(relevant).encode("utf-8")).hexdigest()[:16]


def _trim_text(text: str, limit: int = NEIGHBOR_TEXT_LIMIT) -> Tuple[str, bool]:
    value = text or ""
    if len(value) <= limit:
        return value, False
    return value[:limit], True


def _tm_scope(unit: TmUnit, project_id: int, client: str, domain: str) -> Optional[Dict[str, bool]]:
    if unit.project_id is not None and unit.project_id != project_id:
        return None
    if unit.client and unit.client != client:
        return None
    if unit.domain and unit.domain != domain:
        return None
    return {
        "project": unit.project_id == project_id and unit.project_id is not None,
        "client": bool(unit.client) and unit.client == client,
        "domain": bool(unit.domain) and unit.domain == domain,
    }


def _scope_rank(scope: Dict[str, bool]) -> int:
    return (
        (4 if scope.get("project") else 0)
        + (2 if scope.get("client") else 0)
        + (1 if scope.get("domain") else 0)
    )


def _doc_scope(doc: StyleDocument, project_id: int, client: str, domain: str) -> Optional[Dict[str, bool]]:
    if doc.project_id is not None and doc.project_id != project_id:
        return None
    if doc.client and doc.client != client:
        return None
    if doc.domain and doc.domain != domain:
        return None
    return {
        "project": doc.project_id == project_id and doc.project_id is not None,
        "client": bool(doc.client) and doc.client == client,
        "domain": bool(doc.domain) and doc.domain == domain,
    }


def _timestamp(value: Optional[datetime]) -> float:
    return value.timestamp() if value is not None else 0.0


def _score_tm_units(
    units: List[TmUnit],
    *,
    query_text: str,
    query_norm: str,
    query_vec: List[float],
    tm_vectors: Dict[int, List[float]],
    threshold: float,
    project_id: int,
    client: str,
    domain: str,
) -> List[Dict[str, Any]]:
    scored: List[Dict[str, Any]] = []
    for unit in units:
        scope = _tm_scope(unit, project_id, client, domain)
        if scope is None:
            continue
        unit_norm = unit.source_norm or normalize_match_text(unit.source_text)
        exact = bool(query_norm) and unit_norm == query_norm
        fuzzy = 1.0 if exact else fuzzy_similarity(query_norm, unit_norm)
        fulltext = 1.0 if exact else lexical_overlap(query_text, unit.source_text)
        vec_raw = tm_vectors.get(unit.id)
        vec = max(0.0, cosine_similarity(query_vec, vec_raw)) if vec_raw else 0.0
        if exact:
            relevance = 1.0
        else:
            relevance = round(W_FUZZY * fuzzy + W_FULLTEXT * fulltext + W_VECTOR * vec, 4)
        if not exact and relevance < threshold:
            continue
        matched_by: List[str] = []
        if exact:
            matched_by.append("exact")
        else:
            if W_FUZZY * fuzzy >= 0.05:
                matched_by.append("fuzzy")
            if W_FULLTEXT * fulltext >= 0.05:
                matched_by.append("fulltext")
            if W_VECTOR * vec >= 0.05:
                matched_by.append("vector")
        boost = 0.0
        if unit.approved:
            boost += BOOST_APPROVED
        if scope.get("project"):
            boost += BOOST_SAME_PROJECT
        if scope.get("client"):
            boost += BOOST_SAME_CLIENT
        if scope.get("domain"):
            boost += BOOST_SAME_DOMAIN
        rank_score = round(min(1.0, relevance + boost), 4)
        scored.append(
            {
                "unit_id": unit.id,
                "project_id": unit.project_id,
                "client": unit.client or "",
                "domain": unit.domain or "",
                "source_text": unit.source_text,
                "target_text": unit.target_text,
                "approved": bool(unit.approved),
                "origin": unit.origin,
                "updated_at": iso_utc(unit.updated_at),
                "scope": scope,
                "exact": exact,
                "score": relevance,
                "rank_score": rank_score,
                "fuzzy_score": round(fuzzy, 4),
                "fulltext_score": round(fulltext, 4),
                "vector_score": round(vec, 4),
                "matched_by": matched_by,
                "_sort": (
                    1 if exact else 0,
                    rank_score,
                    relevance,
                    1 if unit.approved else 0,
                    _scope_rank(scope),
                    _timestamp(unit.updated_at),
                    unit.id,
                ),
            }
        )
    scored.sort(key=lambda item: item["_sort"], reverse=True)
    return scored


def _score_style_sections(
    session: Session,
    *,
    query_text: str,
    query_vec: List[float],
    style_vectors: Dict[int, List[float]],
    threshold: float,
    max_style_rules: int,
    whole_max_chars: int,
    project_id: int,
    client: str,
    domain: str,
):
    docs = session.query(StyleDocument).order_by(StyleDocument.id.asc()).all()
    style_eligible: List[Dict[str, Any]] = []
    reference_eligible: List[Dict[str, Any]] = []
    style_min = min(threshold, 0.2)
    if style_min <= 0:
        style_min = 0.0
    for doc in docs:
        doc_scope = _doc_scope(doc, project_id, client, domain)
        if doc_scope is None:
            continue
        sections = list(doc.sections)
        # A short style guide (kept whole as one section) is a standing rule
        # and always included; long guides and reference docs must earn their
        # place through relevance.
        standing_doc = (
            doc.kind == "style"
            and len(sections) == 1
            and int(doc.char_count or 0) <= int(whole_max_chars)
        )
        for section in sections:
            vec_raw = style_vectors.get(section.id)
            vec = max(0.0, cosine_similarity(query_vec, vec_raw)) if vec_raw else 0.0
            lex = lexical_overlap(query_text, section.content)
            score = round(0.5 * vec + 0.5 * lex, 4)
            standing = standing_doc and section is sections[0]
            qualifies = standing or score >= style_min
            if not qualifies:
                continue
            item = {
                "section_id": section.id,
                "document_id": doc.id,
                "document_title": doc.title,
                "kind": doc.kind,
                "heading": section.heading,
                "content": section.content,
                "char_count": section.char_count,
                "score": score,
                "vector_score": round(vec, 4),
                "lexical_score": round(lex, 4),
                "standing": standing,
                "scope": doc_scope,
                "ordinal": section.ordinal,
            }
            if doc.kind == "style":
                style_eligible.append(item)
            else:
                reference_eligible.append(item)
    style_eligible.sort(
        key=lambda it: (
            1 if it["standing"] else 0,
            it["score"],
            -_scope_rank(it["scope"]),
            it["document_id"],
            it["ordinal"],
        ),
        reverse=True,
    )
    reference_eligible.sort(
        key=lambda it: (it["score"], _scope_rank(it["scope"]), it["document_id"], it["ordinal"]),
        reverse=True,
    )
    style_rules = style_eligible[: max(0, max_style_rules)]
    reference_sections = reference_eligible[:MAX_REFERENCE_SECTIONS]
    return style_rules, reference_sections, len(style_eligible), len(reference_eligible)


def _neighbors(session: Session, document: Document, segment: Segment) -> List[Dict[str, Any]]:
    rows = (
        session.query(Segment)
        .filter(
            Segment.document_id == document.id,
            Segment.ordinal.in_([segment.ordinal - 1, segment.ordinal + 1]),
        )
        .order_by(Segment.ordinal.asc())
        .all()
    )
    out: List[Dict[str, Any]] = []
    for row in rows:
        source_text, src_truncated = _trim_text(row.source_text or "")
        target_text, tgt_truncated = _trim_text(row.target_text or "")
        out.append(
            {
                "segment_id": row.id,
                "ordinal": row.ordinal,
                "relation": "prev" if row.ordinal < segment.ordinal else "next",
                "source_text": source_text,
                "target_text": target_text,
                "status": row.status,
                "truncated": bool(src_truncated or tgt_truncated),
            }
        )
    return out


def _terms_payload(
    session: Session,
    project: Project,
    segment: Segment,
    src_locale: str,
    tgt_locale: str,
) -> Dict[str, Any]:
    checklist = term_service.check_terms(
        session,
        {
            "source_text": segment.source_text or "",
            "target_text": segment.target_text or "",
            "source_locale": src_locale,
            "target_locale": tgt_locale,
            "project_id": project.id,
        },
    )
    required = checklist["required"][:50]
    forbidden = checklist["forbidden"][:100]
    other = [t for t in checklist["terms"] if not t["required"]][:30]
    return {
        "required": required,
        "forbidden": forbidden,
        "other": other,
        "summary": checklist["summary"],
    }


def compute_retrieval(
    session: Session,
    document: Document,
    segment: Segment,
    project: Project,
    settings: Optional[Dict[str, Any]] = None,
) -> Tuple[EmbeddingProvider, Dict[str, Any]]:
    """Compute the retrieval payload for one segment without persisting it."""
    settings = settings if settings is not None else get_retrieval_settings(session)
    try:
        provider = rag_index.resolve_provider(settings)
    except EmbeddingUnavailable as exc:
        raise ValidationError(str(exc), code="embedding_unavailable")
    try:
        provider, _state = rag_index.ensure_index(session, provider=provider, settings=settings)
    except EmbeddingUnavailable as exc:
        raise ValidationError(str(exc), code="embedding_unavailable")
    vectors = rag_index.load_vectors(session, provider.model_id)
    tm_vectors = vectors.get(rag_index.ITEM_TM, {})
    style_vectors = vectors.get(rag_index.ITEM_STYLE, {})

    src_locale, tgt_locale = segment_locales(document, segment, project)
    client = project.client or ""
    domain = project.domain or ""
    query_text = segment.source_text or ""
    query_norm = normalize_match_text(query_text)
    query_vec = provider.embed(query_text)
    threshold = float(settings.get("relevance_threshold", 0.35))
    max_examples = int(settings.get("max_examples", 5))
    max_style_rules = int(settings.get("max_style_rules", 3))

    locale_key_src = (src_locale or "").strip().lower()
    locale_key_tgt = (tgt_locale or "").strip().lower()
    tm_units = [
        unit
        for unit in session.query(TmUnit).order_by(TmUnit.id.asc()).all()
        if (unit.source_locale or "").strip().lower() == locale_key_src
        and (unit.target_locale or "").strip().lower() == locale_key_tgt
    ]
    scored = _score_tm_units(
        tm_units,
        query_text=query_text,
        query_norm=query_norm,
        query_vec=query_vec,
        tm_vectors=tm_vectors,
        threshold=threshold,
        project_id=project.id,
        client=client,
        domain=domain,
    )
    examples: List[Dict[str, Any]] = []
    for item in scored[:max_examples]:
        cleaned = dict(item)
        cleaned.pop("_sort", None)
        examples.append(cleaned)

    style_rules, reference_sections, style_eligible, reference_eligible = _score_style_sections(
        session,
        query_text=query_text,
        query_vec=query_vec,
        style_vectors=style_vectors,
        threshold=threshold,
        max_style_rules=max_style_rules,
        whole_max_chars=int(settings.get("style_whole_max_chars", 1200)),
        project_id=project.id,
        client=client,
        domain=domain,
    )
    terms = _terms_payload(session, project, segment, src_locale, tgt_locale)
    neighbors = _neighbors(session, document, segment)

    payload: Dict[str, Any] = {
        "format": "trags-retrieval-v1",
        "segment_id": segment.id,
        "segment_version": segment.current_version_no,
        "document_id": document.id,
        "project_id": project.id,
        "source_locale": src_locale,
        "target_locale": tgt_locale,
        "query": {
            "project_id": project.id,
            "client": client,
            "domain": domain,
            "source_locale": src_locale,
            "target_locale": tgt_locale,
        },
        "embedding_model": provider.model_id,
        "provider": provider.name,
        "relevance_threshold": threshold,
        "max_examples": max_examples,
        "max_style_rules": max_style_rules,
        "settings_digest": _settings_digest(settings),
        "examples": examples,
        "style_rules": style_rules,
        "reference_sections": reference_sections,
        "terms": terms,
        "neighbors": neighbors,
        "stats": {
            "tm_candidates_in_scope": len(scored),
            "tm_above_threshold": len(scored),
            "examples": len(examples),
            "style_eligible": style_eligible,
            "style_rules": len(style_rules),
            "reference_eligible": reference_eligible,
            "reference_sections": len(reference_sections),
            "terms_required": len(terms["required"]),
            "terms_forbidden": len(terms["forbidden"]),
            "neighbors": len(neighbors),
        },
    }
    return provider, payload


def _knowledge_revisions(session: Session) -> Tuple[int, int]:
    state = session.get(IndexState, rag_index.STATE_ID)
    if state is None:
        return 0, 0
    return int(state.tm_revision or 0), int(state.style_revision or 0)


def retrieve_segment(
    session: Session,
    document: Document,
    segment: Segment,
    project: Project,
    *,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Return persisted retrieval for the segment's current version.

    Recomputes and stores a new record when none exists for the current
    version/embedding model/settings/knowledge revisions, or when ``refresh``
    is true.
    """
    settings = get_retrieval_settings(session)
    try:
        provider = rag_index.resolve_provider(settings)
    except EmbeddingUnavailable as exc:
        raise ValidationError(str(exc), code="embedding_unavailable")
    active_model = provider.model_id

    if not refresh:
        tm_rev, style_rev = _knowledge_revisions(session)
        record = (
            session.query(RetrievalRecord)
            .filter(
                RetrievalRecord.document_id == document.id,
                RetrievalRecord.segment_id == segment.id,
                RetrievalRecord.segment_version == segment.current_version_no,
                RetrievalRecord.embedding_model == active_model,
            )
            .order_by(RetrievalRecord.id.desc())
            .first()
        )
        if (
            record is not None
            and int(record.tm_revision or 0) == tm_rev
            and int(record.style_revision or 0) == style_rev
        ):
            payload = loads_json(record.payload_json, {})
            if isinstance(payload, dict) and payload.get("settings_digest") == _settings_digest(settings):
                return _serialize_retrieval(record, payload, cached=True)

    provider, payload = compute_retrieval(session, document, segment, project, settings=settings)
    tm_rev, style_rev = _knowledge_revisions(session)
    try:
        record = RetrievalRecord(
            document_id=document.id,
            segment_id=segment.id,
            segment_version=segment.current_version_no,
            embedding_model=provider.model_id,
            tm_revision=tm_rev,
            style_revision=style_rev,
            payload_json=dumps_json(payload),
        )
        session.add(record)
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(record)
    logger.info(
        "retrieval segment_id=%s version=%s model=%s examples=%s style=%s refs=%s",
        segment.id,
        segment.current_version_no,
        provider.model_id,
        payload["stats"]["examples"],
        payload["stats"]["style_rules"],
        payload["stats"]["reference_sections"],
    )
    return _serialize_retrieval(record, payload, cached=False)


def _serialize_retrieval(record: RetrievalRecord, payload: Dict[str, Any], cached: bool) -> Dict[str, Any]:
    return {
        "id": record.id,
        "segment_id": record.segment_id,
        "segment_version": record.segment_version,
        "embedding_model": record.embedding_model,
        "tm_revision": int(record.tm_revision or 0),
        "style_revision": int(record.style_revision or 0),
        "created_at": iso_utc(record.created_at),
        "cached": cached,
        "retrieval": payload,
    }


def rebuild_index_now(session: Session, reason: str = "manual") -> Dict[str, Any]:
    """Rebuild the embedding index with the active provider and audit it."""
    from .audit import add_audit

    settings = get_retrieval_settings(session)
    try:
        provider = rag_index.resolve_provider(settings)
        state = rag_index.rebuild_index(session, provider=provider, reason=reason, settings=settings)
        add_audit(
            session,
            "index.rebuild",
            details={
                "reason": reason,
                "embedding_model": state.embedding_model,
                "provider": state.provider,
                "rebuild_count": state.rebuild_count,
            },
        )
        session.commit()
    except EmbeddingUnavailable as exc:
        session.rollback()
        raise ValidationError(str(exc), code="embedding_unavailable")
    except Exception:
        session.rollback()
        raise
    return rag_index.index_status(session, settings)


def latest_retrieval(session: Session, segment_id: int) -> Optional[Dict[str, Any]]:
    record = (
        session.query(RetrievalRecord)
        .filter(RetrievalRecord.segment_id == segment_id)
        .order_by(RetrievalRecord.id.desc())
        .first()
    )
    if record is None:
        return None
    payload = loads_json(record.payload_json, {})
    return _serialize_retrieval(record, payload, cached=True)
