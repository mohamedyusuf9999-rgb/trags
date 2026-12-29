"""QA reports in HTML, XLSX and CSV, generated locally."""

from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy.orm import Session

from ..config import AppPaths
from ..db import Document, Project, ReportRecord, Segment, dumps_json
from .audit import add_audit
from .documents import serialize_report
from .errors import ServiceError, ValidationError
from .projects import iso_utc
from .qa_service import compute_document_qa, decode_tokens, serialize_issue
from .storage import resolve_under, safe_storage_name, timestamp_slug

REPORT_KINDS = ("html", "xlsx", "csv")


def _build_rows(session: Session, document: Document, project: Project) -> Dict[str, Any]:
    result = compute_document_qa(session, document, project)
    rows = (
        session.query(Segment)
        .filter(Segment.document_id == document.id)
        .order_by(Segment.ordinal.asc())
        .all()
    )
    by_id = {row.id: row for row in rows}
    issues: List[Dict[str, Any]] = []
    for issue in result.issues:
        seg = by_id.get(issue.segment_db_id)
        data = issue.to_dict()
        issues.append(
            {
                "ordinal": issue.ordinal,
                "unit_id": issue.unit_id,
                "segment_id": issue.segment_id,
                "segment_status": seg.status if seg else "",
                "rule_id": issue.rule_id,
                "rule_title": data["rule_title"],
                "category": data["category"],
                "severity": issue.severity,
                "message": issue.message,
                "details": json.dumps(issue.details, ensure_ascii=False, sort_keys=True) if issue.details else "",
                "dismissed": issue.dismissed,
                "dismiss_reason": issue.dismiss_reason or "",
                "dismissed_at": issue.dismissed_at or "",
                "source_text": seg.source_text if seg else "",
                "target_text": seg.target_text if seg else "",
            }
        )
    summary = dict(result.summary)
    open_issue_segments = {
        issue.segment_db_id for issue in result.issues if not issue.dismissed
    }
    dismissed_segments = {
        issue.segment_db_id for issue in result.issues if issue.dismissed
    }
    summary["segments_with_open_issues"] = len(open_issue_segments)
    summary["clean_segments"] = max(
        0, int(summary.get("checked_segments", 0)) - len(open_issue_segments)
    )
    summary["segments_with_dismissed_issues"] = len(dismissed_segments)
    return {
        "document": document,
        "project": project,
        "summary": summary,
        "issues": issues,
        "generated_at": iso_utc(datetime.utcnow()),
    }


def _template_dir():
    from pathlib import Path

    return Path(__file__).resolve().parents[1] / "templates"


def _render_html(context: Dict[str, Any]) -> bytes:
    env = Environment(
        loader=FileSystemLoader(str(_template_dir())),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("report.html")
    summary = context["summary"]
    by_rule = [
        {
            "id": rule_id,
            "title": meta["title"],
            "category": meta["category"],
            "severity": meta["severity"],
            "open": meta["open"],
            "dismissed": meta["dismissed"],
        }
        for rule_id, meta in summary.get("by_rule", {}).items()
    ]
    html = template.render(
        document=context["document"],
        project=context["project"],
        summary=summary,
        by_rule=by_rule,
        issues=context["issues"],
        generated_at=context["generated_at"],
    )
    return html.encode("utf-8")


def _xlsx_safe(value: Any, max_length: int = 32767) -> str:
    text = "" if value is None else str(value)
    text = "".join(
        ch
        for ch in text
        if ch in ("\t", "\n", "\r") or 0x20 <= ord(ch) <= 0xD7FF or 0xE000 <= ord(ch) <= 0xFFFD or ord(ch) >= 0x10000
    )
    return text[: max_length - 1] + "…" if len(text) > max_length else text


def _set_cell(ws, row: int, col: int, value: Any) -> None:
    cell = ws.cell(row=row, column=col)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        cell.value = value
    else:
        text = _xlsx_safe(value)
        cell.value = text
        # openpyxl treats leading '=' as a formula; force string storage.
        cell.data_type = "s"


def _render_xlsx(context: Dict[str, Any]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    header_fill = PatternFill("solid", fgColor="12304A")
    header_font = Font(bold=True, color="FFFFFF")
    wrap = Alignment(wrap_text=True, vertical="top", readingOrder=2)

    doc = context["document"]
    summary = context["summary"]
    ws["A1"] = "T.R.A.G.S — Deterministic QA Report"
    ws["A1"].font = Font(bold=True, size=14)
    meta_rows = [
        ("Document", doc.filename),
        ("Format", doc.format_label),
        ("Project", context["project"].name),
        ("Languages", "%s -> %s" % (doc.source_locale or "", doc.target_locale or "")),
        ("Imported at (UTC)", iso_utc(doc.imported_at) or ""),
        ("Generated at (UTC)", context["generated_at"]),
        ("Checked editable segments", summary["checked_segments"]),
        ("Locked segments skipped", summary["skipped_locked_segments"]),
        ("Open issues", summary["open_issues"]),
        ("Open errors", summary["open_errors"]),
        ("Open warnings", summary["open_warnings"]),
        ("Dismissed issues", summary["dismissed_issues"]),
    ]
    row = 3
    for label, value in meta_rows:
        _set_cell(ws, row, 1, label)
        _set_cell(ws, row, 2, value)
        ws.cell(row=row, column=1).font = Font(bold=True)
        ws.cell(row=row, column=2).alignment = wrap
        row += 1
    row += 1
    _set_cell(ws, row, 1, "Rule breakdown")
    ws.cell(row=row, column=1).font = Font(bold=True, size=12)
    row += 1
    headers = ["Rule ID", "Rule", "Category", "Default severity", "Open", "Dismissed"]
    for col, header in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=col)
        cell.value = header
        cell.data_type = "s"
        cell.fill = header_fill
        cell.font = header_font
    row += 1
    for rule_id, meta in summary.get("by_rule", {}).items():
        values = [rule_id, meta["title"], meta["category"], meta["severity"], meta["open"], meta["dismissed"]]
        for col, value in enumerate(values, start=1):
            _set_cell(ws, row, col, value)
        row += 1
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 80
    ws.freeze_panes = "A4"

    ws2 = wb.create_sheet("Issues")
    headers = [
        "Ordinal",
        "Unit ID",
        "Segment ID",
        "Segment status",
        "Severity",
        "Rule ID",
        "Rule",
        "Category",
        "Message",
        "Details",
        "Dismissed",
        "Dismiss reason",
        "Dismissed at",
        "Source",
        "Target",
    ]
    for col, header in enumerate(headers, start=1):
        cell = ws2.cell(row=1, column=col)
        cell.value = header
        cell.data_type = "s"
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for r_index, issue in enumerate(context["issues"], start=2):
        values = [
            issue["ordinal"],
            issue["unit_id"],
            issue["segment_id"],
            issue["segment_status"],
            issue["severity"],
            issue["rule_id"],
            issue["rule_title"],
            issue["category"],
            issue["message"],
            issue["details"],
            "yes" if issue["dismissed"] else "no",
            issue["dismiss_reason"],
            issue["dismissed_at"],
            issue["source_text"],
            issue["target_text"],
        ]
        for col, value in enumerate(values, start=1):
            _set_cell(ws2, r_index, col, value)
            ws2.cell(row=r_index, column=col).alignment = wrap
    widths = [8, 24, 10, 15, 10, 24, 30, 16, 44, 38, 10, 32, 22, 50, 50]
    for idx, width in enumerate(widths, start=1):
        ws2.column_dimensions[get_column_letter(idx)].width = width
    ws2.freeze_panes = "A2"
    ws2.auto_filter.ref = "A1:O%d" % (max(1, len(context["issues"]) + 1))
    stream = io.BytesIO()
    wb.save(stream)
    return stream.getvalue()


def _csv_safe_cell(value: Any) -> Any:
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _render_csv(context: Dict[str, Any]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n")
    headers = [
        "Ordinal",
        "Unit ID",
        "Segment ID",
        "Segment status",
        "Severity",
        "Rule ID",
        "Rule",
        "Category",
        "Message",
        "Details",
        "Dismissed",
        "Dismiss reason",
        "Dismissed at",
        "Source",
        "Target",
    ]
    writer.writerow(headers)
    for issue in context["issues"]:
        values = [
            issue["ordinal"],
            issue["unit_id"],
            issue["segment_id"],
            issue["segment_status"],
            issue["severity"],
            issue["rule_id"],
            issue["rule_title"],
            issue["category"],
            issue["message"],
            issue["details"],
            "yes" if issue["dismissed"] else "no",
            issue["dismiss_reason"],
            issue["dismissed_at"],
            issue["source_text"],
            issue["target_text"],
        ]
        writer.writerow([_csv_safe_cell(v) for v in values])
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def generate_report(
    session: Session,
    paths: AppPaths,
    document: Document,
    project: Optional[Project],
    kind: str,
) -> Dict[str, Any]:
    if kind not in REPORT_KINDS:
        raise ValidationError("Report kind must be html, xlsx or csv.")
    if project is None:
        project = session.get(Project, document.project_id)
    context = _build_rows(session, document, project)
    if kind == "html":
        payload = _render_html(context)
        media_ext = "html"
    elif kind == "xlsx":
        payload = _render_xlsx(context)
        media_ext = "xlsx"
    else:
        payload = _render_csv(context)
        media_ext = "csv"
    report_dir = paths.reports / str(document.id)
    report_dir.mkdir(parents=True, exist_ok=True)
    display_name = "qa-report-%s-%s.%s" % (
        safe_storage_name(document.filename, "document")[:80],
        timestamp_slug(),
        media_ext,
    )
    record = ReportRecord(
        document_id=document.id,
        kind=kind,
        filename=display_name,
        relpath="",
        issue_count=len(context["issues"]),
        created_by="local-user",
    )
    try:
        session.add(record)
        session.flush()
        stored_name = "report_%d_%s" % (record.id, safe_storage_name(display_name, "report." + media_ext))
        target_path = report_dir / stored_name
        tmp_path = report_dir / (".%s.%s.part" % (stored_name, os.getpid()))
        with open(tmp_path, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
        record.relpath = os.path.relpath(target_path, paths.data).replace("\\", "/")
        add_audit(
            session,
            "report.create",
            project_id=document.project_id,
            document_id=document.id,
            details={
                "report_id": record.id,
                "kind": kind,
                "issue_count": record.issue_count,
                "byte_size": len(payload),
            },
        )
        session.commit()
        session.refresh(record)
    except Exception:
        session.rollback()
        raise
    return serialize_report(record)


def report_path(paths: AppPaths, record: ReportRecord):
    try:
        path = resolve_under(paths.data, record.relpath)
    except ValueError:
        raise ServiceError("Report file reference is invalid.", 404, "not_found")
    if not path.is_file():
        raise ServiceError("Report file is no longer on disk.", 404, "not_found")
    return path


def get_report(session: Session, report_id: int) -> ReportRecord:
    from .errors import is_valid_db_id

    if not is_valid_db_id(report_id):
        raise ServiceError("Report not found", 404, "not_found")
    record = session.get(ReportRecord, report_id)
    if record is None:
        raise ServiceError("Report not found", 404, "not_found")
    return record


def get_export(session: Session, export_id: int):
    from ..db import ExportRecord
    from .errors import is_valid_db_id

    if not is_valid_db_id(export_id):
        raise ServiceError("Export not found", 404, "not_found")
    record = session.get(ExportRecord, export_id)
    if record is None:
        raise ServiceError("Export not found", 404, "not_found")
    return record
