"""Validated lossless XLIFF export."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from ..config import AppPaths
from ..db import Document, ExportRecord, Project, Segment, dumps_json, loads_json
from ..xliff.errors import ExportError, XliffError
from ..xliff.patch import ExportSpec, build_patched_document
from ..xliff.parser import parse_xliff
from ..xliff.tokens import Token, tokens_content_equal
from .audit import add_audit
from .documents import serialize_export
from .errors import ServiceError
from .qa_service import compute_document_qa, decode_tokens
from .storage import (
    clean_display_filename,
    read_verified_blob,
    safe_storage_name,
    sha256_bytes,
    timestamp_slug,
)


def _path_tuple(value_json: Optional[str]) -> Optional[Tuple[int, ...]]:
    value = loads_json(value_json, None)
    if value is None:
        return None
    if not isinstance(value, list):
        raise ExportError("Stored target path metadata is invalid")
    return tuple(int(v) for v in value)


def _export_display_name(filename: str) -> str:
    stem, ext = os.path.splitext(filename)
    if ext and len(ext) <= 12:
        name = "%s.trags-export%s" % (stem, ext)
    else:
        name = "%s.trags-export.xliff" % filename
    return clean_display_filename(name, "export.xliff")


def _verify_roundtrip(
    original_segments,
    exported_segments,
    rows: List[Segment],
) -> Dict[str, Any]:
    if len(original_segments) != len(rows) or len(exported_segments) != len(rows):
        raise ExportError("Exported segment count does not match the imported document")
    sources_ok = True
    locked_ok = True
    targets_ok = True
    for old, new, row in zip(original_segments, exported_segments, rows):
        if old.ordinal != new.ordinal:
            raise ExportError("Exported segment order changed unexpectedly")
        if not tokens_content_equal(old.source_tokens, new.source_tokens):
            sources_ok = False
        if not tokens_content_equal(old.target_tokens, new.target_tokens):
            if not row.editable:
                locked_ok = False
        current = decode_tokens(row.target_tokens_json)
        if not tokens_content_equal(current, new.target_tokens):
            targets_ok = False
    if not sources_ok:
        raise ExportError("Source content changed during export")
    if not locked_ok:
        raise ExportError("Locked segment content changed during export")
    if not targets_ok:
        raise ExportError("Exported target content did not round-trip")
    return {
        "well_formed": True,
        "segments_verified": len(rows),
        "sources_unchanged": True,
        "locked_segments_unchanged": True,
        "targets_verified": True,
    }


def export_document(
    session: Session,
    paths: AppPaths,
    document: Document,
    project: Optional[Project],
) -> ExportRecord:
    if project is None:
        project = session.get(Project, document.project_id)
    try:
        original = read_verified_blob(paths, document.sha256)
        tree, parsed_original = parse_xliff(original)
    except XliffError as exc:
        raise ServiceError("Stored document could not be read: %s" % exc, 500, "export_failed")
    except Exception:
        raise ServiceError("Stored document failed its integrity check.", 500, "export_failed")

    rows = (
        session.query(Segment)
        .filter(Segment.document_id == document.id)
        .order_by(Segment.ordinal.asc())
        .all()
    )
    specs: List[ExportSpec] = []
    edited_segments = 0
    for row in rows:
        imported = decode_tokens(row.imported_target_tokens_json)
        current = decode_tokens(row.target_tokens_json)
        if not tokens_content_equal(imported, current):
            edited_segments += 1
        specs.append(
            ExportSpec(
                segment_key=row.segment_key,
                imported_tokens=imported,
                current_tokens=current,
                target_container_path=_path_tuple(row.target_container_path_json),
                target_self_closing=bool(row.target_self_closing),
                create_target_after_path=_path_tuple(row.create_target_after_path_json),
                create_target_qualname=row.create_target_qualname or "target",
            )
        )
    try:
        output = build_patched_document(original, tree, specs)
    except ExportError as exc:
        raise ServiceError(str(exc), 422, "export_failed")
    except XliffError as exc:
        raise ServiceError(str(exc), 422, "export_failed")

    byte_identical = output == original
    validation: Dict[str, Any] = {
        "byte_identical": byte_identical,
        "edited_segment_count": edited_segments,
        "output_byte_size": len(output),
        "input_sha256": document.sha256,
        "output_sha256": sha256_bytes(output),
    }
    if not byte_identical:
        try:
            _tree, parsed_exported = parse_xliff(output)
        except XliffError as exc:
            raise ServiceError("Exported XLIFF failed validation: %s" % exc, 422, "export_validation_failed")
        try:
            validation.update(_verify_roundtrip(parsed_original.segments, parsed_exported.segments, rows))
        except ExportError as exc:
            raise ServiceError(str(exc), 422, "export_validation_failed")
    else:
        validation.update(
            {
                "well_formed": True,
                "segments_verified": len(rows),
                "sources_unchanged": True,
                "locked_segments_unchanged": True,
                "targets_verified": True,
            }
        )
    qa_result = compute_document_qa(session, document, project)
    validation["qa_open_errors"] = qa_result.summary["open_errors"]
    validation["qa_open_warnings"] = qa_result.summary["open_warnings"]
    validation["qa_dismissed"] = qa_result.summary["dismissed_issues"]

    export_dir = paths.exports / str(document.id)
    export_dir.mkdir(parents=True, exist_ok=True)
    display_name = _export_display_name(document.filename)
    storage_name = safe_storage_name(display_name, "export.xliff")
    record = ExportRecord(
        document_id=document.id,
        filename=display_name,
        relpath="",
        sha256=sha256_bytes(output),
        byte_size=len(output),
        edited_segment_count=edited_segments,
        validation_json=dumps_json(validation),
        created_by="local-user",
    )
    try:
        session.add(record)
        session.flush()
        stored_filename = "export_%d_%s" % (record.id, storage_name)
        target_path = export_dir / stored_filename
        tmp_path = export_dir / (".%s.%s.part" % (stored_filename, os.getpid()))
        with open(tmp_path, "wb") as handle:
            handle.write(output)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
        record.relpath = os.path.relpath(target_path, paths.data).replace("\\", "/")
        add_audit(
            session,
            "document.export",
            project_id=document.project_id,
            document_id=document.id,
            details={
                "export_id": record.id,
                "byte_size": record.byte_size,
                "sha256_prefix": record.sha256[:16],
                "edited_segment_count": edited_segments,
                "byte_identical": byte_identical,
            },
        )
        session.commit()
        session.refresh(record)
    except Exception:
        session.rollback()
        raise
    return record


def export_path(paths: AppPaths, record: ExportRecord):
    from .storage import resolve_under

    try:
        path = resolve_under(paths.data, record.relpath)
    except ValueError:
        raise ServiceError("Export file reference is invalid.", 404, "not_found")
    if not path.is_file():
        raise ServiceError("Export file is no longer on disk.", 404, "not_found")
    return path
