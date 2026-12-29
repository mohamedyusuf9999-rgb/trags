"""Style guides and reference documents, split into retrievable sections."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from ..config import MAX_STYLE_DOC_BYTES
from ..db import StyleDocument, StyleSection, utcnow
from ..rag import index as rag_index
from ..rag.embeddings import EmbeddingUnavailable
from ..rag.splitter import split_sections
from .audit import add_audit
from .errors import NotFoundError, ValidationError, is_valid_db_id
from .projects import iso_utc
from .scope import (
    clean_scope_value,
    decode_utf8_text,
    require_text,
    validate_locale,
    validate_project_scope,
)
from .settings_service import get_retrieval_settings
from .storage import clean_display_filename

logger = logging.getLogger("trags.style")

STYLE_KINDS = ("style", "reference")
MAX_SECTIONS = 2000


def serialize_section(section: StyleSection) -> Dict[str, Any]:
    return {
        "id": section.id,
        "document_id": section.document_id,
        "ordinal": section.ordinal,
        "heading": section.heading,
        "content": section.content,
        "char_count": section.char_count,
        "content_hash": section.content_hash,
    }


def serialize_document(doc: StyleDocument, include_sections: bool = False) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "id": doc.id,
        "project_id": doc.project_id,
        "client": doc.client or "",
        "domain": doc.domain or "",
        "kind": doc.kind,
        "title": doc.title,
        "filename": doc.filename or "",
        "source_locale": doc.source_locale,
        "target_locale": doc.target_locale,
        "char_count": doc.char_count,
        "section_count": doc.section_count,
        "created_at": iso_utc(doc.created_at),
        "updated_at": iso_utc(doc.updated_at),
    }
    if include_sections:
        data["sections"] = [serialize_section(section) for section in doc.sections]
    return data


def get_document(session: Session, document_id: int) -> StyleDocument:
    if not is_valid_db_id(document_id):
        raise NotFoundError("Style document not found")
    doc = session.get(StyleDocument, document_id)
    if doc is None:
        raise NotFoundError("Style document not found")
    return doc


def _in_scope(
    doc: StyleDocument,
    *,
    project_id: Optional[int],
    client: Optional[str],
    domain: Optional[str],
) -> bool:
    if project_id is not None and doc.project_id not in (None, project_id):
        return False
    if client and (doc.client or "") not in ("", client):
        return False
    if domain and (doc.domain or "") not in ("", domain):
        return False
    return True


def list_documents(
    session: Session,
    *,
    kind: Optional[str] = None,
    project_id: Optional[int] = None,
    client: Optional[str] = None,
    domain: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if kind is not None and kind not in STYLE_KINDS:
        raise ValidationError("kind must be 'style' or 'reference'.")
    query = session.query(StyleDocument)
    if kind:
        query = query.filter(StyleDocument.kind == kind)
    rows = query.order_by(StyleDocument.updated_at.desc(), StyleDocument.id.desc()).all()
    rows = [
        doc
        for doc in rows
        if _in_scope(doc, project_id=project_id, client=client, domain=domain)
    ]
    return [serialize_document(doc) for doc in rows]


def _safe_style_index(session: Session, **kwargs: Any) -> None:
    try:
        rag_index.style_changed(session, **kwargs)
    except EmbeddingUnavailable:
        rag_index.bump_style_revision(session)
        logger.warning("style index update deferred: configured embedding provider is unavailable")


def create_document(session: Session, payload: Dict[str, Any]) -> StyleDocument:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    kind = payload.get("kind") or "style"
    if kind not in STYLE_KINDS:
        raise ValidationError("kind must be 'style' or 'reference'.")
    content = payload.get("content")
    if not isinstance(content, str):
        raise ValidationError("content is required.")
    if "\x00" in content:
        raise ValidationError("The uploaded file is not valid UTF-8 text.", code="unsupported_encoding")
    content = content.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content:
        raise ValidationError("The document content is empty.", code="empty_file")
    if len(content.encode("utf-8")) > MAX_STYLE_DOC_BYTES:
        raise ValidationError(
            "Style/reference documents are limited to %d KB." % (MAX_STYLE_DOC_BYTES // 1024),
            code="file_too_large",
        )
    filename = clean_display_filename(str(payload.get("filename") or ""), "") if payload.get("filename") else ""
    filename = filename[:400]
    title_raw = payload.get("title")
    if title_raw is None or title_raw == "":
        if filename:
            base = filename.rsplit(".", 1)[0]
            title = base[:300] or "Document"
        else:
            title = "Style guide" if kind == "style" else "Reference document"
    else:
        title = require_text(title_raw, "title", max_len=300, single_line=True)
    project_id = validate_project_scope(session, payload.get("project_id"))
    client = clean_scope_value(payload.get("client"), "client")
    domain = clean_scope_value(payload.get("domain"), "domain")
    source_locale = payload.get("source_locale") or None
    target_locale = payload.get("target_locale") or None
    if source_locale:
        source_locale = validate_locale(source_locale, "source_locale")
    if target_locale:
        target_locale = validate_locale(target_locale, "target_locale")
    settings = get_retrieval_settings(session)
    sections = split_sections(
        content,
        title=title,
        whole_max_chars=int(settings.get("style_whole_max_chars", 1200)),
    )
    if not sections:
        raise ValidationError("The document content is empty.", code="empty_file")
    if len(sections) > MAX_SECTIONS:
        raise ValidationError(
            "The document has too many sections (limit %d)." % MAX_SECTIONS, code="too_many_sections"
        )
    doc = StyleDocument(
        project_id=project_id,
        client=client,
        domain=domain,
        kind=kind,
        title=title,
        filename=filename,
        source_locale=source_locale,
        target_locale=target_locale,
        content_text=content,
        char_count=len(content),
        section_count=len(sections),
    )
    try:
        session.add(doc)
        session.flush()
        section_rows: List[StyleSection] = []
        for ordinal, item in enumerate(sections, start=1):
            body = item["content"]
            row = StyleSection(
                document_id=doc.id,
                ordinal=ordinal,
                heading=item["heading"][:400],
                content=body,
                char_count=len(body),
                content_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
            )
            session.add(row)
            section_rows.append(row)
        session.flush()
        _safe_style_index(session, created_sections=section_rows)
        add_audit(
            session,
            "style.create",
            project_id=project_id,
            details={
                "document_id": doc.id,
                "kind": kind,
                "section_count": len(section_rows),
                "char_count": doc.char_count,
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(doc)
    return doc


def create_document_from_bytes(
    session: Session,
    filename: str,
    data: bytes,
    payload: Optional[Dict[str, Any]] = None,
) -> StyleDocument:
    if len(data) > MAX_STYLE_DOC_BYTES + 3:
        raise ValidationError(
            "Style/reference documents are limited to %d KB." % (MAX_STYLE_DOC_BYTES // 1024),
            code="file_too_large",
        )
    text = decode_utf8_text(data, "style/reference document")
    merged = dict(payload or {})
    merged["content"] = text
    merged["filename"] = clean_display_filename(filename or "document.txt", "document.txt")[:400]
    return create_document(session, merged)


def _safe_delete_vectors(session: Session, section_ids: List[int]) -> None:
    if not section_ids:
        return
    try:
        rag_index.style_changed(session, deleted_section_ids=section_ids)
    except EmbeddingUnavailable:
        rag_index.bump_style_revision(session)


def delete_document(session: Session, doc: StyleDocument) -> None:
    doc_id = doc.id
    project_id = doc.project_id
    section_ids = [section.id for section in doc.sections]
    try:
        session.delete(doc)
        session.flush()
        _safe_delete_vectors(session, section_ids)
        add_audit(
            session,
            "style.delete",
            project_id=project_id,
            details={"document_id": doc_id, "section_count": len(section_ids)},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
