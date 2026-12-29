"""QA orchestration, segment serialization, editing and workflow actions."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from ..db import (
    Document,
    Project,
    QaDismissal,
    Segment,
    SegmentVersion,
    dumps_json,
    loads_json,
    utcnow,
)
from ..qa.engine import QaIssue, QaResult, QaSegment, run_qa
from ..search import normalize_search
from ..xliff.errors import InvalidXliffError
from ..xliff.tokens import (
    Token,
    tag_multiset_signature,
    token_raw_signature,
    tokens_content_equal,
    tokens_to_text,
    validate_token_nesting,
    validate_token_shape,
)
from .audit import add_audit
from .errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from .projects import iso_utc

STATUSES = ("untranslated", "pre_translated", "reviewed", "approved")
QA_FILTERS = ("all", "issues", "errors", "warnings", "clean", "dismissed")
SCOPES = ("all", "editable", "locked")


def decode_tokens(json_text: str) -> List[Token]:
    value = loads_json(json_text, [])
    return value if isinstance(value, list) else []


def qa_segment_from_row(seg: Segment) -> QaSegment:
    return QaSegment(
        db_id=seg.id,
        ordinal=seg.ordinal,
        unit_id=seg.unit_id,
        segment_id=seg.segment_id,
        segment_key=seg.segment_key,
        editable=bool(seg.editable),
        locked=bool(seg.locked),
        status=seg.status,
        source_locale=seg.source_locale,
        target_locale=seg.target_locale,
        source_tokens=decode_tokens(seg.source_tokens_json),
        target_tokens=decode_tokens(seg.target_tokens_json),
        source_text=seg.source_text or "",
        target_text=seg.target_text or "",
    )


def _document_dismissals(session: Session, document_id: int) -> Dict[Tuple[int, str, str], Dict[str, Any]]:
    rows = (
        session.query(QaDismissal)
        .filter(QaDismissal.document_id == document_id)
        .all()
    )
    out: Dict[Tuple[int, str, str], Dict[str, Any]] = {}
    for row in rows:
        out[(row.segment_id, row.rule_id, row.fingerprint)] = {
            "reason": row.reason,
            "dismissed_at": iso_utc(row.created_at),
        }
    return out


def compute_document_qa(session: Session, document: Document, project: Optional[Project]) -> QaResult:
    if project is None:
        project = session.get(Project, document.project_id)
    rows = (
        session.query(Segment)
        .filter(Segment.document_id == document.id)
        .order_by(Segment.ordinal.asc())
        .all()
    )
    qa_segments = [qa_segment_from_row(row) for row in rows]
    thresholds = loads_json(project.qa_thresholds_json, {}) if project else {}
    profile = loads_json(project.arabic_profile_json, {}) if project else {}
    target_locale = document.target_locale or (project.target_locale if project else "ar")
    source_locale = document.source_locale or (project.source_locale if project else "en")
    dismissals = _document_dismissals(session, document.id)
    from . import term_service

    entries = term_service.applicable_entries(session, project)
    return run_qa(
        qa_segments,
        thresholds=thresholds,
        profile=profile,
        project_target_locale=target_locale,
        dismissals=dismissals,
        term_entries=entries,
        project_source_locale=source_locale,
    )


def issues_by_segment(result: QaResult) -> Dict[int, List[QaIssue]]:
    grouped: Dict[int, List[QaIssue]] = {}
    for issue in result.issues:
        grouped.setdefault(issue.segment_db_id, []).append(issue)
    return grouped


def serialize_issue(issue: QaIssue) -> Dict[str, Any]:
    return issue.to_dict()


def serialize_segment(
    segment: Segment,
    issues: Optional[Sequence[QaIssue]] = None,
    include_tokens: bool = True,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "id": segment.id,
        "document_id": segment.document_id,
        "ordinal": segment.ordinal,
        "unit_ordinal": segment.unit_ordinal,
        "unit_id": segment.unit_id,
        "segment_id": segment.segment_id,
        "segment_key": segment.segment_key,
        "editable": bool(segment.editable),
        "locked": bool(segment.locked),
        "vendor_status": segment.vendor_status,
        "source_locale": segment.source_locale,
        "target_locale": segment.target_locale,
        "source_text": segment.source_text or "",
        "target_text": segment.target_text or "",
        "status": segment.status,
        "current_version_no": segment.current_version_no,
        "approved_version_no": segment.approved_version_no,
        "approved_at": iso_utc(segment.approved_at),
        "approved_by": segment.approved_by,
        "created_at": iso_utc(segment.created_at),
        "updated_at": iso_utc(segment.updated_at),
    }
    if include_tokens:
        data["source_tokens"] = decode_tokens(segment.source_tokens_json)
        data["target_tokens"] = decode_tokens(segment.target_tokens_json)
    if issues is not None:
        data["issues"] = [serialize_issue(issue) for issue in issues]
    return data


def _attach_issue_counts(data: Dict[str, Any], issues: Sequence[QaIssue]) -> None:
    open_issues = [i for i in issues if not i.dismissed]
    data["issue_counts"] = {
        "open": len(open_issues),
        "open_errors": sum(1 for i in open_issues if i.severity == "error"),
        "open_warnings": sum(1 for i in open_issues if i.severity == "warning"),
        "dismissed": len(issues) - len(open_issues),
    }


def _segment_matches(
    seg: Segment,
    issues: Sequence[QaIssue],
    *,
    scope: str,
    status: Optional[str],
    qa_filter: str,
    search: Optional[str],
) -> bool:
    if scope == "editable" and not seg.editable:
        return False
    if scope == "locked" and seg.editable:
        return False
    if status and seg.status != status:
        return False
    open_issues = [i for i in issues if not i.dismissed]
    if qa_filter == "issues" and not open_issues:
        return False
    if qa_filter == "errors" and not any(i.severity == "error" for i in open_issues):
        return False
    if qa_filter == "warnings" and not any(i.severity == "warning" for i in open_issues):
        return False
    if qa_filter == "clean" and open_issues:
        return False
    if qa_filter == "dismissed" and not any(i.dismissed for i in issues):
        return False
    if search:
        needle = normalize_search(search)
        if needle:
            hay = " ".join(
                [
                    seg.source_text or "",
                    seg.target_text or "",
                    seg.unit_id or "",
                    seg.segment_id or "",
                ]
            )
            if needle not in normalize_search(hay):
                return False
    return True


def list_segments(
    session: Session,
    document: Document,
    project: Optional[Project],
    *,
    scope: str = "all",
    status: Optional[str] = None,
    qa_filter: str = "all",
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    include_tokens: bool = True,
) -> Dict[str, Any]:
    if scope not in SCOPES:
        raise ValidationError("Unknown segment scope.")
    if qa_filter not in QA_FILTERS:
        raise ValidationError("Unknown QA filter.")
    if status is not None and status not in STATUSES:
        raise ValidationError("Unknown segment status filter.")
    if page < 1:
        raise ValidationError("page must be >= 1.")
    if page_size < 1 or page_size > 200:
        raise ValidationError("page_size must be between 1 and 200.")
    result = compute_document_qa(session, document, project)
    grouped = issues_by_segment(result)
    rows = (
        session.query(Segment)
        .filter(Segment.document_id == document.id)
        .order_by(Segment.ordinal.asc())
        .all()
    )
    matched: List[Segment] = []
    for seg in rows:
        seg_issues = grouped.get(seg.id, [])
        if _segment_matches(
            seg,
            seg_issues,
            scope=scope,
            status=status,
            qa_filter=qa_filter,
            search=search,
        ):
            matched.append(seg)
    total = len(matched)
    pages = max(1, (total + page_size - 1) // page_size)
    start = (page - 1) * page_size
    page_rows = matched[start : start + page_size]
    items: List[Dict[str, Any]] = []
    for seg in page_rows:
        seg_issues = grouped.get(seg.id, [])
        data = serialize_segment(seg, issues=seg_issues, include_tokens=include_tokens)
        _attach_issue_counts(data, seg_issues)
        items.append(data)
    return {
        "document_id": document.id,
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "scope": scope,
        "status": status,
        "qa_filter": qa_filter,
        "search": search or "",
        "qa_summary": result.summary,
    }


def get_segment_detail(
    session: Session, document: Document, segment: Segment, project: Optional[Project]
) -> Dict[str, Any]:
    result = compute_document_qa(session, document, project)
    grouped = issues_by_segment(result)
    seg_issues = grouped.get(segment.id, [])
    data = serialize_segment(segment, issues=seg_issues, include_tokens=True)
    _attach_issue_counts(data, seg_issues)
    versions = (
        session.query(SegmentVersion)
        .filter(SegmentVersion.segment_id == segment.id)
        .order_by(SegmentVersion.version_no.asc())
        .all()
    )
    data["versions"] = [
        {
            "version_no": v.version_no,
            "author": v.author,
            "action": v.action,
            "target_text": v.target_text,
            "target_tokens": decode_tokens(v.target_tokens_json),
            "created_at": iso_utc(v.created_at),
        }
        for v in versions
    ]
    data["qa_summary"] = result.summary
    return data


def _has_target_content(tokens: Sequence[Token]) -> bool:
    for token in tokens:
        if token.get("kind") == "tag":
            return True
        if (token.get("text") or "").strip():
            return True
    return False


def edit_segment(
    session: Session,
    document: Document,
    segment: Segment,
    project: Optional[Project],
    base_version: int,
    raw_tokens: Any,
) -> Tuple[Segment, bool]:
    if segment.locked or not segment.editable:
        raise ForbiddenError("This segment is locked and read-only.", code="locked_segment")
    if isinstance(base_version, bool) or not isinstance(base_version, int):
        raise ValidationError("base_version must be an integer.")
    if base_version != segment.current_version_no:
        raise ConflictError(
            "This segment changed since it was loaded. Reload before saving.",
            code="version_conflict",
            extra={"current_version_no": segment.current_version_no},
        )
    try:
        cleaned = validate_token_shape(raw_tokens)
    except InvalidXliffError as exc:
        raise ValidationError(str(exc) or "Invalid target content.", code="invalid_tokens")

    current = decode_tokens(segment.target_tokens_json)
    # Tags may be repositioned but never added, removed, duplicated or edited:
    # compare order-independent identities (raw markup + metadata + ns).
    if tag_multiset_signature(cleaned) != tag_multiset_signature(current):
        raise ValidationError(
            "Inline tags and placeholders are protected: they can be repositioned, "
            "but not added, removed, duplicated or modified.",
            code="inline_tags_protected",
        )
    try:
        validate_token_nesting(cleaned)
    except InvalidXliffError:
        raise ValidationError(
            "Moved inline tags must stay properly nested: an opening tag cannot "
            "move past its matching closing tag.",
            code="inline_tags_unbalanced",
        )
    if tokens_content_equal(cleaned, current):
        return segment, False

    new_text = tokens_to_text(cleaned)
    old_text = segment.target_text or ""
    new_version = segment.current_version_no + 1
    tokens_json = dumps_json(cleaned)
    new_status = "reviewed" if _has_target_content(cleaned) else "untranslated"
    # Capture approval state before the guarded UPDATE synchronizes the ORM
    # instance in place (which clears approved_version_no).
    approval_cleared = segment.approved_version_no is not None
    now = utcnow()
    try:
        # Guarded UPDATE: the version check and the write happen atomically,
        # so two concurrent saves of the same base version cannot both win.
        result = session.execute(
            update(Segment)
            .where(
                Segment.id == segment.id,
                Segment.current_version_no == base_version,
                Segment.editable.is_(True),
                Segment.locked.is_(False),
            )
            .values(
                current_version_no=new_version,
                target_tokens_json=tokens_json,
                target_text=new_text,
                status=new_status,
                approved_version_no=None,
                approved_at=None,
                approved_by=None,
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            session.rollback()
            fresh = session.get(Segment, segment.id)
            raise ConflictError(
                "This segment changed since it was loaded. Reload before saving.",
                code="version_conflict",
                extra={"current_version_no": fresh.current_version_no if fresh else None},
            )
        session.add(
            SegmentVersion(
                segment_id=segment.id,
                version_no=new_version,
                target_tokens_json=tokens_json,
                target_text=new_text,
                author="local-user",
                action="edit",
            )
        )
        add_audit(
            session,
            "segment.edit",
            project_id=document.project_id,
            document_id=document.id,
            segment_id=segment.id,
            details={
                "segment_id": segment.id,
                "old_version": base_version,
                "new_version": new_version,
                "char_delta": len(new_text) - len(old_text),
                "tag_count": sum(1 for token in cleaned if token.get("kind") == "tag"),
                "tag_order_changed": token_raw_signature(cleaned) != token_raw_signature(current),
                "status": new_status,
                "approval_cleared": approval_cleared,
            },
        )
        session.commit()
    except ConflictError:
        raise
    except Exception:
        session.rollback()
        raise
    session.expire(segment)
    session.refresh(segment)
    return segment, True


def approve_segment(
    session: Session,
    document: Document,
    segment: Segment,
    project: Optional[Project],
    base_version: Optional[int] = None,
) -> Segment:
    if segment.locked or not segment.editable:
        raise ForbiddenError("This segment is locked and cannot be approved.", code="locked_segment")
    if base_version is not None and base_version != segment.current_version_no:
        raise ConflictError(
            "This segment changed since it was loaded. Reload before approving.",
            code="version_conflict",
            extra={"current_version_no": segment.current_version_no},
        )
    tokens = decode_tokens(segment.target_tokens_json)
    if not _has_target_content(tokens):
        raise ValidationError("Cannot approve an empty translation.", code="empty_target")
    if segment.status == "approved" and segment.approved_version_no == segment.current_version_no:
        return segment
    result = compute_document_qa(session, document, project)
    blocking = [
        issue
        for issue in result.issues
        if issue.segment_db_id == segment.id
        and issue.severity == "error"
        and not issue.dismissed
    ]
    if blocking:
        raise ConflictError(
            "Resolve or dismiss error-severity QA issues before approving this segment.",
            code="qa_errors",
            extra={
                "issues": [
                    {
                        "rule_id": issue.rule_id,
                        "rule_title": issue.to_dict()["rule_title"],
                        "message": issue.message,
                        "fingerprint": issue.fingerprint,
                    }
                    for issue in blocking
                ]
            },
        )
    version_snapshot = segment.current_version_no
    now = utcnow()
    try:
        result = session.execute(
            update(Segment)
            .where(
                Segment.id == segment.id,
                Segment.current_version_no == version_snapshot,
                Segment.editable.is_(True),
                Segment.locked.is_(False),
                Segment.approved_version_no.is_(None),
            )
            .values(
                approved_version_no=version_snapshot,
                approved_at=now,
                approved_by="local-user",
                status="approved",
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            session.rollback()
            fresh = session.get(Segment, segment.id)
            if (
                fresh is not None
                and fresh.status == "approved"
                and fresh.approved_version_no == version_snapshot
                and fresh.current_version_no == version_snapshot
            ):
                return fresh
            raise ConflictError(
                "This segment changed since it was loaded. Reload before approving.",
                code="version_conflict",
                extra={"current_version_no": fresh.current_version_no if fresh else None},
            )
        add_audit(
            session,
            "segment.approve",
            project_id=document.project_id,
            document_id=document.id,
            segment_id=segment.id,
            details={
                "segment_id": segment.id,
                "version_no": version_snapshot,
            },
        )
        # Approved translations feed the translation memory as part of the
        # same transaction; the index update happens before commit.
        if project is not None:
            from . import tm_service

            tm_service.record_approval_unit(session, project, document, segment)
        session.commit()
    except ConflictError:
        raise
    except Exception:
        session.rollback()
        raise
    session.expire(segment)
    session.refresh(segment)
    return segment


def dismiss_issue(
    session: Session,
    document: Document,
    segment: Segment,
    project: Optional[Project],
    rule_id: str,
    fingerprint: str,
    reason: str,
) -> QaResult:
    if not isinstance(reason, str) or len(reason.strip()) < 3 or len(reason.strip()) > 500:
        raise ValidationError("A dismissal reason of 3–500 characters is required.")
    result = compute_document_qa(session, document, project)
    match = None
    for issue in result.issues:
        if (
            issue.segment_db_id == segment.id
            and issue.rule_id == rule_id
            and issue.fingerprint == fingerprint
        ):
            match = issue
            break
    if match is None:
        raise ConflictError(
            "This QA issue is no longer current. Refresh the segment and try again.",
            code="issue_not_found",
        )
    if match.dismissed:
        return result
    try:
        session.add(
            QaDismissal(
                document_id=document.id,
                segment_id=segment.id,
                rule_id=rule_id,
                fingerprint=fingerprint,
                reason=reason.strip(),
                dismissed_by="local-user",
            )
        )
        add_audit(
            session,
            "qa.dismiss",
            project_id=document.project_id,
            document_id=document.id,
            segment_id=segment.id,
            details={
                "segment_id": segment.id,
                "rule_id": rule_id,
                "fingerprint": fingerprint,
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return compute_document_qa(session, document, project)


def search_issues(
    result: QaResult,
    *,
    open_only: bool = True,
    severity: Optional[str] = None,
    rule_id: Optional[str] = None,
    dismissed: Optional[bool] = None,
    page: int = 1,
    page_size: int = 100,
) -> Dict[str, Any]:
    if severity is not None and severity not in ("error", "warning", "info"):
        raise ValidationError("Unknown severity filter.")
    if page < 1 or page_size < 1 or page_size > 500:
        raise ValidationError("Invalid pagination.")
    issues = list(result.issues)
    if open_only:
        issues = [i for i in issues if not i.dismissed]
    if dismissed is not None:
        issues = [i for i in issues if i.dismissed == dismissed]
    if severity:
        issues = [i for i in issues if i.severity == severity]
    if rule_id:
        issues = [i for i in issues if i.rule_id == rule_id]
    total = len(issues)
    start = (page - 1) * page_size
    page_items = issues[start : start + page_size]
    return {
        "items": [serialize_issue(i) for i in page_items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
        "summary": result.summary,
    }
