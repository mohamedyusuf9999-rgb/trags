"""Document import: validate, parse, store immutable blob and version 1."""

from __future__ import annotations

import logging
from typing import Optional, Tuple

from sqlalchemy.orm import Session

from ..config import MAX_UPLOAD_BYTES, AppPaths
from ..db import Document, Project, Segment, SegmentVersion, dumps_json
from ..xliff.errors import InvalidXliffError, UnsupportedXliffError, XliffError
from ..xliff.parser import parse_xliff
from ..xliff.spans import UnsafeXmlError, XmlEncodingError, XmlParseError
from .audit import add_audit
from .errors import ServiceError, ValidationError
from .storage import clean_display_filename, sha256_bytes, write_blob

logger = logging.getLogger("trags.import")


def _import_error(exc: Exception) -> ServiceError:
    if isinstance(exc, UnsupportedXliffError):
        return ServiceError(str(exc) or "Unsupported XLIFF structure", 422, "unsupported_xliff")
    if isinstance(exc, InvalidXliffError):
        return ServiceError(str(exc) or "Invalid XLIFF structure", 400, "invalid_xliff")
    if isinstance(exc, XmlEncodingError):
        return ServiceError(str(exc) or "Unsupported XML encoding", 400, "unsupported_encoding")
    if isinstance(exc, UnsafeXmlError):
        return ServiceError(str(exc) or "Unsafe XML construct rejected", 400, "unsafe_xml")
    if isinstance(exc, XmlParseError):
        return ServiceError(str(exc) or "Malformed XML", 400, "malformed_xml")
    if isinstance(exc, XliffError):
        return ServiceError(str(exc) or "Invalid XLIFF file", 400, "invalid_xliff")
    return ServiceError("Could not import file", 400, "import_failed")


def import_document(
    session: Session,
    paths: AppPaths,
    project: Project,
    filename: str,
    data: bytes,
) -> Tuple[Document, bool]:
    """Import uploaded bytes. Returns (document, created); duplicate content returns existing."""
    if not data:
        raise ValidationError("The uploaded file is empty.", code="empty_file")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValidationError(
            "File exceeds the %d MB upload limit." % (MAX_UPLOAD_BYTES // (1024 * 1024)),
            code="file_too_large",
        )
    display_name = clean_display_filename(filename, "upload.xliff")
    if display_name.lower().endswith(".xlz"):
        raise ServiceError(
            "Compressed .xlz packages are not supported. "
            "Extract and upload an XLIFF 1.2 or 2.x file.",
            422,
            "unsupported_xliff",
        )
    if data.startswith(b"PK\x03\x04") or data.startswith(b"PK\x05\x06") or data.startswith(b"PK\x07\x08"):
        raise ServiceError(
            "Compressed archives such as .xlz are not supported. "
            "Extract and upload an XLIFF 1.2 or 2.x file.",
            422,
            "unsupported_xliff",
        )
    digest = sha256_bytes(data)
    existing = (
        session.query(Document)
        .filter(Document.project_id == project.id, Document.sha256 == digest)
        .first()
    )
    if existing is not None:
        return existing, False

    try:
        tree, parsed = parse_xliff(data)
    except Exception as exc:  # converted to safe service errors, no document text
        raise _import_error(exc)

    blob_digest, _blob_path = write_blob(paths, data)
    if blob_digest != digest:
        raise RuntimeError("Blob digest mismatch")
    # Imported segment metadata is derived from parser output only.
    document = Document(
        project_id=project.id,
        filename=display_name,
        format_label=parsed.format_label,
        vendor=parsed.vendor,
        xliff_version=parsed.xliff_version,
        root_version=parsed.root_version,
        source_locale=parsed.source_locale or project.source_locale,
        target_locale=parsed.target_locale or project.target_locale,
        original_attr=(parsed.original or "")[:1000] or None,
        datatype=(parsed.datatype or "")[:100] or None,
        sha256=digest,
        blob_name=blob_digest,
        byte_size=len(data),
        unit_count=parsed.unit_count,
        locked_unit_count=parsed.locked_unit_count,
        segment_count=len(parsed.segments),
        editable_segment_count=sum(1 for s in parsed.segments if s.editable),
    )
    try:
        session.add(document)
        session.flush()
        for item in parsed.segments:
            source_tokens_json = dumps_json(item.source_tokens)
            target_tokens_json = dumps_json(item.target_tokens)
            unit_id = item.unit_id[:300]
            segment_id = item.segment_id[:300]
            segment_key = ("%d:%s:%s" % (item.ordinal, unit_id, segment_id))[:650]
            segment = Segment(
                document_id=document.id,
                ordinal=item.ordinal,
                unit_ordinal=item.unit_ordinal,
                unit_id=unit_id,
                segment_id=segment_id,
                segment_key=segment_key,
                editable=item.editable,
                locked=item.locked,
                vendor_status=(item.vendor_status or "")[:200] or None,
                source_locale=item.source_locale,
                target_locale=item.target_locale,
                source_tokens_json=source_tokens_json,
                target_tokens_json=target_tokens_json,
                imported_target_tokens_json=target_tokens_json,
                source_text=item.source_text,
                target_text=item.target_text,
                imported_target_text=item.target_text,
                status=item.imported_status,
                current_version_no=1,
                target_container_path_json=(
                    dumps_json(list(item.target_container_path))
                    if item.target_container_path is not None
                    else None
                ),
                target_self_closing=bool(item.target_self_closing),
                create_target_after_path_json=(
                    dumps_json(list(item.create_target_after_path))
                    if item.create_target_after_path is not None
                    else None
                ),
                create_target_qualname=item.create_target_qualname or "target",
            )
            session.add(segment)
            session.flush()
            session.add(
                SegmentVersion(
                    segment_id=segment.id,
                    version_no=1,
                    target_tokens_json=target_tokens_json,
                    target_text=item.target_text,
                    author="import",
                    action="import",
                )
            )
        add_audit(
            session,
            "document.import",
            project_id=project.id,
            document_id=document.id,
            details={
                "document_id": document.id,
                "segment_count": document.segment_count,
                "editable_segment_count": document.editable_segment_count,
                "locked_unit_count": document.locked_unit_count,
                "format_label": document.format_label,
                "byte_size": document.byte_size,
                "sha256_prefix": digest[:16],
            },
        )
        session.commit()
        session.refresh(document)
    except Exception:
        session.rollback()
        raise
    logger.info(
        "imported document_id=%s segments=%s editable=%s format=%s",
        document.id,
        document.segment_count,
        document.editable_segment_count,
        document.format_label,
    )
    return document, True
