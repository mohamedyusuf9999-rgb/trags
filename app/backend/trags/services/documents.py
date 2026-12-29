"""Document and segment lookup plus document summaries."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..db import AuditLog, Document, ExportRecord, Project, ReportRecord, Segment, loads_json
from .errors import NotFoundError, ValidationError, is_valid_db_id
from .projects import iso_utc
from .qa_service import STATUSES, compute_document_qa


def get_document(session: Session, document_id: int) -> Document:
    if not is_valid_db_id(document_id):
        raise NotFoundError("Document not found")
    document = session.get(Document, document_id)
    if document is None:
        raise NotFoundError("Document not found")
    return document


def get_segment(session: Session, segment_id: int) -> Segment:
    if not is_valid_db_id(segment_id):
        raise NotFoundError("Segment not found")
    segment = session.get(Segment, segment_id)
    if segment is None:
        raise NotFoundError("Segment not found")
    return segment


def status_counts(session: Session, document_id: int, editable: Optional[bool] = None) -> Dict[str, int]:
    query = session.query(Segment.status, func.count(Segment.id)).filter(
        Segment.document_id == document_id
    )
    if editable is not None:
        query = query.filter(Segment.editable.is_(editable))
    counts = {status: 0 for status in STATUSES}
    for status, count in query.group_by(Segment.status).all():
        counts[status] = int(count)
    return counts


def serialize_document(
    session: Session,
    document: Document,
    project: Optional[Project] = None,
    include_qa: bool = True,
) -> Dict[str, Any]:
    if project is None:
        project = session.get(Project, document.project_id)
    data: Dict[str, Any] = {
        "id": document.id,
        "project_id": document.project_id,
        "filename": document.filename,
        "format_label": document.format_label,
        "vendor": document.vendor,
        "xliff_version": document.xliff_version,
        "root_version": document.root_version,
        "source_locale": document.source_locale,
        "target_locale": document.target_locale,
        "datatype": document.datatype,
        "original": document.original_attr,
        "sha256": document.sha256,
        "byte_size": document.byte_size,
        "unit_count": document.unit_count,
        "locked_unit_count": document.locked_unit_count,
        "segment_count": document.segment_count,
        "editable_segment_count": document.editable_segment_count,
        "imported_at": iso_utc(document.imported_at),
        "imported_by": document.imported_by,
        "status_counts": status_counts(session, document.id),
        "editable_status_counts": status_counts(session, document.id, editable=True),
    }
    if include_qa:
        result = compute_document_qa(session, document, project)
        data["qa_summary"] = result.summary
    return data


def list_documents(session: Session, project: Project) -> List[Dict[str, Any]]:
    docs = (
        session.query(Document)
        .filter(Document.project_id == project.id)
        .order_by(Document.imported_at.desc(), Document.id.desc())
        .all()
    )
    return [serialize_document(session, doc, project=project, include_qa=False) for doc in docs]


def serialize_export(record: ExportRecord) -> Dict[str, Any]:
    return {
        "id": record.id,
        "document_id": record.document_id,
        "filename": record.filename,
        "sha256": record.sha256,
        "byte_size": record.byte_size,
        "edited_segment_count": record.edited_segment_count,
        "validation": __import__("json").loads(record.validation_json or "{}"),
        "created_by": record.created_by,
        "created_at": iso_utc(record.created_at),
        "download_url": "/api/exports/%d/download" % record.id,
    }


def list_exports(session: Session, document_id: int) -> List[Dict[str, Any]]:
    rows = (
        session.query(ExportRecord)
        .filter(ExportRecord.document_id == document_id)
        .order_by(ExportRecord.id.desc())
        .all()
    )
    return [serialize_export(row) for row in rows]


def serialize_report(record: ReportRecord) -> Dict[str, Any]:
    return {
        "id": record.id,
        "document_id": record.document_id,
        "kind": record.kind,
        "filename": record.filename,
        "issue_count": record.issue_count,
        "created_by": record.created_by,
        "created_at": iso_utc(record.created_at),
        "download_url": "/api/reports/%d/download" % record.id,
    }


def list_audit(
    session: Session, document_id: int, *, page: int = 1, page_size: int = 50
) -> Dict[str, Any]:
    if page < 1 or page_size < 1 or page_size > 200:
        raise ValidationError("Invalid pagination.")
    query = (
        session.query(AuditLog)
        .filter(AuditLog.document_id == document_id)
        .order_by(AuditLog.id.desc())
    )
    total = query.count()
    rows = query.offset((page - 1) * page_size).limit(page_size).all()
    return {
        "items": [
            {
                "id": row.id,
                "action": row.action,
                "project_id": row.project_id,
                "document_id": row.document_id,
                "segment_id": row.segment_id,
                "actor": row.actor,
                "details": loads_json(row.details_json, {}),
                "created_at": iso_utc(row.created_at),
            }
            for row in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
    }


def list_reports(session: Session, document_id: int) -> List[Dict[str, Any]]:
    rows = (
        session.query(ReportRecord)
        .filter(ReportRecord.document_id == document_id)
        .order_by(ReportRecord.id.desc())
        .all()
    )
    return [serialize_report(row) for row in rows]
