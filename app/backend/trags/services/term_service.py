"""Term base: CRUD, import/export, scoping and deterministic term checks."""

from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from ..config import MAX_TERM_CHARS, MAX_TERM_IMPORT_ROWS
from ..db import Project, TermEntry, utcnow
from ..rag import index as rag_index
from ..textmatch import (
    collapse_ws,
    find_forbidden_term,
    find_target_term,
    normalize_match_text,
    source_term_matches,
)
from .audit import add_audit
from .errors import ConflictError, NotFoundError, ValidationError, is_valid_db_id
from .projects import iso_utc
from .scope import (
    clean_scope_value,
    decode_utf8_text,
    parse_boolish,
    require_text,
    validate_bool,
    validate_locale,
    validate_project_scope,
)
from .storage import clean_display_filename, timestamp_slug

MAX_NOTE_CHARS = 2000
TERM_FORMATS = ("json", "csv")


# ---------------------------------------------------------------------------
# Serialization / lookup


def serialize_entry(entry: TermEntry) -> Dict[str, Any]:
    return {
        "id": entry.id,
        "project_id": entry.project_id,
        "client": entry.client or "",
        "domain": entry.domain or "",
        "source_locale": entry.source_locale,
        "target_locale": entry.target_locale,
        "source_term": entry.source_term,
        "target_term": entry.target_term,
        "forbidden": bool(entry.forbidden),
        "approved": bool(entry.approved),
        "case_sensitive": bool(entry.case_sensitive),
        "note": entry.note or "",
        "created_at": iso_utc(entry.created_at),
        "updated_at": iso_utc(entry.updated_at),
    }


def entry_to_rule_dict(entry: TermEntry) -> Dict[str, Any]:
    """Plain dict consumed by the QA engine / retrieval (no ORM objects)."""
    return {
        "id": entry.id,
        "project_id": entry.project_id,
        "client": entry.client or "",
        "domain": entry.domain or "",
        "source_locale": entry.source_locale,
        "target_locale": entry.target_locale,
        "source_term": entry.source_term or "",
        "target_term": entry.target_term or "",
        "forbidden": bool(entry.forbidden),
        "approved": bool(entry.approved),
        "case_sensitive": bool(entry.case_sensitive),
        "note": entry.note or "",
    }


def get_entry(session: Session, entry_id: int) -> TermEntry:
    if not is_valid_db_id(entry_id):
        raise NotFoundError("Term entry not found")
    entry = session.get(TermEntry, entry_id)
    if entry is None:
        raise NotFoundError("Term entry not found")
    return entry


def _scope_filter(
    entries: Iterable[TermEntry],
    *,
    project_id: Optional[int],
    client: Optional[str],
    domain: Optional[str],
) -> List[TermEntry]:
    out: List[TermEntry] = []
    for entry in entries:
        if project_id is not None and entry.project_id not in (None, project_id):
            continue
        if client and entry.client not in ("", client):
            continue
        if domain and entry.domain not in ("", domain):
            continue
        out.append(entry)
    return out


def _matches_locale(stored: Optional[str], wanted: Optional[str]) -> bool:
    if not wanted:
        return True
    return (stored or "").strip().lower() == wanted.strip().lower()


def list_entries(
    session: Session,
    *,
    project_id: Optional[int] = None,
    client: Optional[str] = None,
    domain: Optional[str] = None,
    source_locale: Optional[str] = None,
    target_locale: Optional[str] = None,
    approved: Optional[bool] = None,
    forbidden: Optional[bool] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
) -> Dict[str, Any]:
    if page < 1:
        raise ValidationError("page must be >= 1.")
    if page_size < 1 or page_size > 200:
        raise ValidationError("page_size must be between 1 and 200.")
    query = session.query(TermEntry)
    if approved is not None:
        query = query.filter(TermEntry.approved.is_(bool(approved)))
    if forbidden is not None:
        query = query.filter(TermEntry.forbidden.is_(bool(forbidden)))
    rows = query.order_by(TermEntry.updated_at.desc(), TermEntry.id.desc()).all()
    rows = [
        entry
        for entry in _scope_filter(rows, project_id=project_id, client=client, domain=domain)
        if _matches_locale(entry.source_locale, source_locale)
        and _matches_locale(entry.target_locale, target_locale)
    ]
    if search:
        needle = normalize_match_text(search)
        if needle:
            rows = [
                entry
                for entry in rows
                if needle in normalize_match_text(entry.source_term)
                or needle in normalize_match_text(entry.target_term)
                or needle in normalize_match_text(entry.note)
            ]
    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]
    return {
        "items": [serialize_entry(entry) for entry in page_rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
        "stats": {
            "total_entries": session.query(TermEntry).count(),
            "approved_entries": session.query(TermEntry)
            .filter(TermEntry.approved.is_(True))
            .count(),
            "forbidden_entries": session.query(TermEntry)
            .filter(TermEntry.forbidden.is_(True))
            .count(),
        },
    }


# ---------------------------------------------------------------------------
# Validation / CRUD


def _clean_key(entry: Dict[str, Any], field: str) -> str:
    value = entry.get(field) or ""
    if entry.get("case_sensitive"):
        return collapse_ws(value)
    return normalize_match_text(value)


def _duplicate_of(session: Session, fields: Dict[str, Any], exclude_id: Optional[int] = None) -> Optional[TermEntry]:
    candidates = (
        session.query(TermEntry)
        .filter(
            TermEntry.forbidden.is_(bool(fields["forbidden"])),
            TermEntry.source_locale == fields["source_locale"],
            TermEntry.target_locale == fields["target_locale"],
        )
        .all()
    )
    for existing in candidates:
        if exclude_id is not None and existing.id == exclude_id:
            continue
        if existing.project_id != fields["project_id"]:
            continue
        if (existing.client or "") != fields["client"] or (existing.domain or "") != fields["domain"]:
            continue
        other = {
            "source_term": existing.source_term,
            "target_term": existing.target_term,
            "case_sensitive": bool(existing.case_sensitive),
        }
        if _clean_key(other, "source_term") == _clean_key(fields, "source_term") and _clean_key(
            other, "target_term"
        ) == _clean_key(fields, "target_term"):
            return existing
    return None


def _validate_entry_fields(
    session: Session, payload: Dict[str, Any], existing: Optional[TermEntry] = None
) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    if existing is not None:
        current: Dict[str, Any] = {
            "source_term": existing.source_term,
            "target_term": existing.target_term,
            "source_locale": existing.source_locale,
            "target_locale": existing.target_locale,
            "client": existing.client or "",
            "domain": existing.domain or "",
            "project_id": existing.project_id,
            "approved": bool(existing.approved),
            "forbidden": bool(existing.forbidden),
            "case_sensitive": bool(existing.case_sensitive),
            "note": existing.note or "",
        }
    else:
        current = {
            "source_term": "",
            "target_term": "",
            "source_locale": "en",
            "target_locale": "ar",
            "client": "",
            "domain": "",
            "project_id": None,
            "approved": True,
            "forbidden": False,
            "case_sensitive": False,
            "note": "",
        }
    for flag in ("approved", "forbidden", "case_sensitive"):
        if flag in payload:
            current[flag] = validate_bool(payload[flag], flag)
    for field in ("source_term", "target_term"):
        if field in payload or existing is None:
            current[field] = require_text(
                payload.get(field),
                field,
                max_len=MAX_TERM_CHARS,
                single_line=True,
                required=False,
            )
    if not current["target_term"]:
        raise ValidationError("target_term is required.")
    if not current["forbidden"] and not current["source_term"]:
        raise ValidationError("source_term is required.")
    if "source_locale" in payload:
        current["source_locale"] = validate_locale(payload["source_locale"], "source_locale")
    if "target_locale" in payload:
        current["target_locale"] = validate_locale(payload["target_locale"], "target_locale")
    if "client" in payload:
        current["client"] = clean_scope_value(payload["client"], "client")
    if "domain" in payload:
        current["domain"] = clean_scope_value(payload["domain"], "domain")
    if "project_id" in payload:
        current["project_id"] = validate_project_scope(session, payload["project_id"])
    if "note" in payload:
        note = payload["note"]
        if note is None:
            note = ""
        if not isinstance(note, str) or len(note) > MAX_NOTE_CHARS:
            raise ValidationError("note must be a string (max %d characters)." % MAX_NOTE_CHARS)
        current["note"] = note.strip()
    return current


def create_entry(session: Session, payload: Dict[str, Any]) -> TermEntry:
    fields = _validate_entry_fields(session, payload if isinstance(payload, dict) else {})
    if _duplicate_of(session, fields) is not None:
        raise ConflictError(
            "An identical term entry already exists in the same scope.", code="duplicate_term"
        )
    entry = TermEntry(
        project_id=fields["project_id"],
        client=fields["client"],
        domain=fields["domain"],
        source_locale=fields["source_locale"],
        target_locale=fields["target_locale"],
        source_term=fields["source_term"],
        target_term=fields["target_term"],
        forbidden=fields["forbidden"],
        approved=fields["approved"],
        case_sensitive=fields["case_sensitive"],
        note=fields["note"],
    )
    try:
        session.add(entry)
        session.flush()
        # Term changes do not touch vectors, but they invalidate cached
        # retrieval payloads (which carry the terms checklist).
        rag_index.bump_tm_revision(session)
        add_audit(
            session,
            "term.create",
            project_id=entry.project_id,
            details={
                "entry_id": entry.id,
                "forbidden": bool(entry.forbidden),
                "approved": bool(entry.approved),
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(entry)
    return entry


def update_entry(session: Session, entry: TermEntry, payload: Dict[str, Any]) -> TermEntry:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    fields = _validate_entry_fields(session, payload, existing=entry)
    changed = [
        key
        for key in (
            "source_term",
            "target_term",
            "source_locale",
            "target_locale",
            "client",
            "domain",
            "project_id",
            "approved",
            "forbidden",
            "case_sensitive",
            "note",
        )
        if getattr(entry, key) != fields[key]
    ]
    if not changed:
        return entry
    if _duplicate_of(session, fields, exclude_id=entry.id) is not None:
        raise ConflictError(
            "An identical term entry already exists in the same scope.", code="duplicate_term"
        )
    for key in changed:
        setattr(entry, key, fields[key])
    entry.updated_at = utcnow()
    rag_index.bump_tm_revision(session)
    try:
        add_audit(
            session,
            "term.update",
            project_id=entry.project_id,
            details={"entry_id": entry.id, "changed_fields": sorted(changed)},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(entry)
    return entry


def delete_entry(session: Session, entry: TermEntry) -> None:
    entry_id = entry.id
    project_id = entry.project_id
    try:
        session.delete(entry)
        rag_index.bump_tm_revision(session)
        add_audit(session, "term.delete", project_id=project_id, details={"entry_id": entry_id})
        session.commit()
    except Exception:
        session.rollback()
        raise


# ---------------------------------------------------------------------------
# Import / export


def _row_from_mapping(
    session: Session, data: Dict[str, Any], defaults: Dict[str, Any], label: str
) -> Dict[str, Any]:
    source_raw = data.get("source_term", data.get("source", data.get("term", "")))
    target_raw = data.get("target_term", data.get("target", data.get("translation", "")))
    forbidden = parse_boolish(data.get("forbidden"), defaults["forbidden"])
    approved = parse_boolish(data.get("approved"), defaults["approved"])
    case_sensitive = parse_boolish(data.get("case_sensitive"), defaults["case_sensitive"])
    source_term = require_text(
        str(source_raw or ""), "source_term", max_len=MAX_TERM_CHARS, single_line=True, required=False
    )
    target_term = require_text(
        str(target_raw or ""), "target_term", max_len=MAX_TERM_CHARS, single_line=True, required=False
    )
    if not target_term:
        raise ValidationError("%s: target_term is required." % label)
    if not forbidden and not source_term:
        raise ValidationError("%s: source_term is required for an approved term." % label)
    project_value: Any = defaults["project_id"]
    raw_project = data.get("project_id")
    if raw_project is not None and str(raw_project).strip() != "":
        if isinstance(raw_project, bool):
            raise ValidationError("%s: project_id must be an integer." % label)
        try:
            project_value = int(str(raw_project).strip())
        except ValueError:
            raise ValidationError("%s: project_id must be an integer." % label)
    try:
        project_id = validate_project_scope(session, project_value)
    except NotFoundError:
        raise ValidationError("%s: project_id does not exist." % label)
    try:
        source_locale = validate_locale(
            str(data.get("source_locale") or defaults["source_locale"]).strip(), "source_locale"
        )
        target_locale = validate_locale(
            str(data.get("target_locale") or defaults["target_locale"]).strip(), "target_locale"
        )
        client = clean_scope_value(
            data.get("client") if str(data.get("client") or "").strip() else defaults["client"],
            "client",
        )
        domain = clean_scope_value(
            data.get("domain") if str(data.get("domain") or "").strip() else defaults["domain"],
            "domain",
        )
    except ValidationError as exc:
        raise ValidationError("%s: %s" % (label, exc.message))
    note = str(data.get("note") or "")[:MAX_NOTE_CHARS]
    return {
        "source_term": source_term,
        "target_term": target_term,
        "source_locale": source_locale,
        "target_locale": target_locale,
        "client": client,
        "domain": domain,
        "project_id": project_id,
        "approved": approved,
        "forbidden": forbidden,
        "case_sensitive": case_sensitive,
        "note": note,
    }


def _parse_term_csv(session: Session, text: str, defaults: Dict[str, Any]) -> List[Dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError("Term CSV needs a header row.", code="malformed_csv")
    headers = {h.strip().lower() for h in reader.fieldnames if h is not None}
    if not ({"target_term", "target", "translation"} & headers):
        raise ValidationError(
            "Term CSV header must include a target_term (or target) column.", code="malformed_csv"
        )
    rows: List[Dict[str, Any]] = []
    for index, raw in enumerate(reader):
        if len(rows) >= MAX_TERM_IMPORT_ROWS:
            raise ValidationError(
                "Import exceeds the %d-row limit." % MAX_TERM_IMPORT_ROWS, code="too_many_rows"
            )
        if raw is None:
            continue
        data = {(k or "").strip().lower(): (v if isinstance(v, str) else "") for k, v in raw.items()}
        if not any(value.strip() for value in data.values()):
            continue
        rows.append(_row_from_mapping(session, data, defaults, "Row %d" % (index + 2)))
    return rows


def _parse_term_json(session: Session, text: str, defaults: Dict[str, Any]) -> List[Dict[str, Any]]:
    try:
        payload = json.loads(text)
    except ValueError:
        raise ValidationError("Malformed term JSON import.", code="malformed_json")
    if isinstance(payload, dict):
        items = payload.get("terms", payload.get("entries"))
    else:
        items = payload
    if not isinstance(items, list):
        raise ValidationError(
            "Term JSON import must be a list or an object with a 'terms' list.",
            code="malformed_json",
        )
    rows: List[Dict[str, Any]] = []
    for index, item in enumerate(items):
        if len(rows) >= MAX_TERM_IMPORT_ROWS:
            raise ValidationError(
                "Import exceeds the %d-row limit." % MAX_TERM_IMPORT_ROWS, code="too_many_rows"
            )
        if not isinstance(item, dict):
            raise ValidationError("Item %d: expected an object." % (index + 1))
        rows.append(_row_from_mapping(session, item, defaults, "Item %d" % (index + 1)))
    return rows


def import_entries(
    session: Session,
    filename: str,
    data: bytes,
    *,
    fmt: Optional[str] = None,
    defaults: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    display = clean_display_filename(filename, "import.terms")
    raw_defaults = defaults or {}
    base: Dict[str, Any] = {
        "source_locale": "en",
        "target_locale": "ar",
        "client": "",
        "domain": "",
        "project_id": None,
        "approved": True,
        "forbidden": False,
        "case_sensitive": False,
    }
    for key in ("source_locale", "target_locale", "client", "domain", "project_id", "approved", "forbidden", "case_sensitive"):
        value = raw_defaults.get(key)
        if value is None or value == "":
            continue
        base[key] = value
    base["source_locale"] = validate_locale(base["source_locale"], "source_locale")
    base["target_locale"] = validate_locale(base["target_locale"], "target_locale")
    base["client"] = clean_scope_value(base["client"], "client")
    base["domain"] = clean_scope_value(base["domain"], "domain")
    base["project_id"] = validate_project_scope(session, base["project_id"])
    base["approved"] = parse_boolish(base["approved"], True)
    base["forbidden"] = parse_boolish(base["forbidden"], False)
    base["case_sensitive"] = parse_boolish(base["case_sensitive"], False)

    text = decode_utf8_text(data, "term file")
    chosen = (fmt or "").strip().lower()
    if not chosen:
        stripped = text.lstrip()
        if display.lower().endswith(".json") or stripped.startswith("[") or stripped.startswith("{"):
            chosen = "json"
        elif display.lower().endswith(".csv"):
            chosen = "csv"
        else:
            raise ValidationError(
                "Unsupported term import format. Use CSV or JSON.", code="unsupported_term_format"
            )
    if chosen not in TERM_FORMATS:
        raise ValidationError(
            "Unsupported term import format. Use CSV or JSON.", code="unsupported_term_format"
        )
    rows = (
        _parse_term_json(session, text, base)
        if chosen == "json"
        else _parse_term_csv(session, text, base)
    )

    existing: set = set()
    for entry in session.query(TermEntry).all():
        existing.add(
            (
                entry.project_id,
                entry.client or "",
                entry.domain or "",
                entry.source_locale,
                entry.target_locale,
                bool(entry.forbidden),
                _clean_key(
                    {
                        "source_term": entry.source_term,
                        "case_sensitive": bool(entry.case_sensitive),
                    },
                    "source_term",
                ),
                _clean_key(
                    {
                        "target_term": entry.target_term,
                        "case_sensitive": bool(entry.case_sensitive),
                    },
                    "target_term",
                ),
            )
        )
    added = 0
    skipped = 0
    created: List[TermEntry] = []
    try:
        for position, row in enumerate(rows):
            key = (
                row["project_id"],
                row["client"],
                row["domain"],
                row["source_locale"],
                row["target_locale"],
                row["forbidden"],
                _clean_key(row, "source_term"),
                _clean_key(row, "target_term"),
            )
            if key in existing:
                skipped += 1
                continue
            existing.add(key)
            entry = TermEntry(**row)
            session.add(entry)
            session.flush()
            created.append(entry)
            added += 1
        if added:
            rag_index.bump_tm_revision(session)
        add_audit(
            session,
            "term.import",
            project_id=base["project_id"],
            details={"format": chosen, "added": added, "skipped": skipped},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return {
        "format": chosen,
        "added": added,
        "skipped": skipped,
        "total": len(rows),
        "entries": [serialize_entry(entry) for entry in created[:50]],
    }


def _select_export_entries(
    session: Session,
    *,
    project_id: Optional[int],
    client: Optional[str],
    domain: Optional[str],
    source_locale: Optional[str],
    target_locale: Optional[str],
    approved: Optional[bool],
    forbidden: Optional[bool],
) -> List[TermEntry]:
    query = session.query(TermEntry)
    if approved is not None:
        query = query.filter(TermEntry.approved.is_(bool(approved)))
    if forbidden is not None:
        query = query.filter(TermEntry.forbidden.is_(bool(forbidden)))
    rows = query.order_by(TermEntry.id.asc()).all()
    rows = _scope_filter(rows, project_id=project_id, client=client, domain=domain)
    return [
        entry
        for entry in rows
        if _matches_locale(entry.source_locale, source_locale)
        and _matches_locale(entry.target_locale, target_locale)
    ]


def export_entries(
    session: Session,
    fmt: str,
    *,
    project_id: Optional[int] = None,
    client: Optional[str] = None,
    domain: Optional[str] = None,
    source_locale: Optional[str] = None,
    target_locale: Optional[str] = None,
    approved: Optional[bool] = None,
    forbidden: Optional[bool] = None,
) -> Tuple[bytes, str, str]:
    chosen = (fmt or "").strip().lower()
    if chosen not in TERM_FORMATS:
        raise ValidationError(
            "Unsupported term export format. Use CSV or JSON.", code="unsupported_term_format"
        )
    entries = _select_export_entries(
        session,
        project_id=project_id,
        client=client,
        domain=domain,
        source_locale=source_locale,
        target_locale=target_locale,
        approved=approved,
        forbidden=forbidden,
    )
    if chosen == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow(
            [
                "source_term",
                "target_term",
                "source_locale",
                "target_locale",
                "client",
                "domain",
                "project_id",
                "approved",
                "forbidden",
                "case_sensitive",
                "note",
            ]
        )
        for entry in entries:
            writer.writerow(
                [
                    entry.source_term,
                    entry.target_term,
                    entry.source_locale,
                    entry.target_locale,
                    entry.client or "",
                    entry.domain or "",
                    "" if entry.project_id is None else entry.project_id,
                    "true" if entry.approved else "false",
                    "true" if entry.forbidden else "false",
                    "true" if entry.case_sensitive else "false",
                    entry.note or "",
                ]
            )
        data = ("\ufeff" + buffer.getvalue()).encode("utf-8")
        media = "text/csv; charset=utf-8"
    else:
        payload = {"format": "trags-terms-v1", "terms": [serialize_entry(e) for e in entries]}
        data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        media = "application/json; charset=utf-8"
    add_audit(
        session,
        "term.export",
        project_id=project_id,
        details={"format": chosen, "count": len(entries)},
    )
    session.commit()
    return data, "trags-terms-%s.%s" % (timestamp_slug(), chosen), media


# ---------------------------------------------------------------------------
# Scoping for QA / retrieval


def applicable_entries(
    session: Session, project: Optional[Project]
) -> List[Dict[str, Any]]:
    """All active/inactive entry rows that apply to a project's scope.

    Locale filtering happens per segment in the QA engine because a document
    may contain segments with different language tags.  Project-specific
    entries come first, then entries matching client/domain over wildcards.
    """
    project_id = project.id if project is not None else None
    client = (project.client or "") if project is not None else ""
    domain = (project.domain or "") if project is not None else ""
    rows = session.query(TermEntry).order_by(TermEntry.id.asc()).all()
    selected: List[Tuple[int, TermEntry]] = []
    for entry in rows:
        if entry.project_id is not None and entry.project_id != project_id:
            continue
        if entry.client and entry.client != client:
            continue
        if entry.domain and entry.domain != domain:
            continue
        rank = 0
        if entry.project_id is not None and entry.project_id == project_id:
            rank += 4
        if entry.client and entry.client == client:
            rank += 2
        if entry.domain and entry.domain == domain:
            rank += 1
        selected.append((rank, entry))
    selected.sort(key=lambda pair: (-pair[0], pair[1].id))
    return [entry_to_rule_dict(entry) for _rank, entry in selected]


def check_terms(session: Session, payload: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    source_text = payload.get("source_text", "")
    target_text = payload.get("target_text", "")
    if not isinstance(source_text, str) or len(source_text) > 200_000:
        raise ValidationError("source_text must be a string of at most 200000 characters.")
    if target_text is None:
        target_text = ""
    if not isinstance(target_text, str) or len(target_text) > 200_000:
        raise ValidationError("target_text must be a string of at most 200000 characters.")
    source_locale = validate_locale(payload.get("source_locale") or "en", "source_locale").lower()
    target_locale = validate_locale(payload.get("target_locale") or "ar", "target_locale").lower()
    project_id = validate_project_scope(session, payload.get("project_id"))
    client = clean_scope_value(payload.get("client"), "client")
    domain = clean_scope_value(payload.get("domain"), "domain")
    project = session.get(Project, project_id) if project_id is not None else None
    if project is not None:
        if not client:
            client = project.client or ""
        if not domain:
            domain = project.domain or ""
    entries = _scope_filter(
        [e for e in session.query(TermEntry).order_by(TermEntry.id.asc()).all() if e.approved],
        project_id=None,
        client=client or None,
        domain=domain or None,
    )
    # Apply project scope when given (shared + that project).  Without a
    # project, only shared entries (project_id IS NULL) apply.
    active: List[TermEntry] = []
    for entry in entries:
        if entry.project_id is not None and entry.project_id != project_id:
            continue
        if not _matches_locale(entry.source_locale, source_locale):
            continue
        if not _matches_locale(entry.target_locale, target_locale):
            continue
        active.append(entry)
    terms: List[Dict[str, Any]] = []
    forbidden: List[Dict[str, Any]] = []
    for entry in active:
        if entry.forbidden:
            matched = find_forbidden_term(target_text, entry.target_term, bool(entry.case_sensitive))
            forbidden.append(
                {
                    "entry_id": entry.id,
                    "source_term": entry.source_term or "",
                    "target_term": entry.target_term,
                    "present_in_target": matched is not None,
                    "matched": matched,
                    "case_sensitive": bool(entry.case_sensitive),
                    "note": entry.note or "",
                    "project_id": entry.project_id,
                    "client": entry.client or "",
                    "domain": entry.domain or "",
                    "approved": bool(entry.approved),
                }
            )
            continue
        in_source = source_term_matches(source_text, entry.source_term, bool(entry.case_sensitive))
        in_target = find_target_term(target_text, entry.target_term, bool(entry.case_sensitive)) is not None
        terms.append(
            {
                "entry_id": entry.id,
                "source_term": entry.source_term,
                "target_term": entry.target_term,
                "required": in_source,
                "in_source": in_source,
                "in_target": in_target,
                "missing": in_source and not in_target,
                "case_sensitive": bool(entry.case_sensitive),
                "note": entry.note or "",
                "project_id": entry.project_id,
                "client": entry.client or "",
                "domain": entry.domain or "",
                "approved": bool(entry.approved),
            }
        )
    terms.sort(key=lambda t: (not t["required"], not t["in_source"], t["entry_id"]))
    forbidden.sort(key=lambda t: (not t["present_in_target"], t["entry_id"]))
    required = [t for t in terms if t["required"]]
    return {
        "source_locale": source_locale,
        "target_locale": target_locale,
        "project_id": project_id,
        "client": client,
        "domain": domain,
        "terms": terms,
        "required": required,
        "missing": [t for t in required if t["missing"]],
        "forbidden": forbidden,
        "used_forbidden": [t for t in forbidden if t["present_in_target"]],
        "summary": {
            "applicable_terms": len(terms),
            "required": len(required),
            "missing": sum(1 for t in required if t["missing"]),
            "forbidden": len(forbidden),
            "used_forbidden": sum(1 for t in forbidden if t["present_in_target"]),
        },
    }
