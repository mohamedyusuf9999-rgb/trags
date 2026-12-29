"""Translation memory: CRUD, import/export, exact/fuzzy lookup, scoping."""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from ..config import MAX_TM_IMPORT_UNITS
from ..db import Document, Project, Segment, TmUnit, dumps_json, utcnow
from ..rag import index as rag_index
from ..rag.embeddings import EmbeddingUnavailable
from ..textmatch import fuzzy_similarity, normalize_match_text
from .audit import add_audit
from .errors import NotFoundError, ValidationError, is_valid_db_id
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

logger = logging.getLogger("trags.tm")

MAX_TEXT_CHARS = 200_000
MAX_NOTE_CHARS = 2000
TM_FORMATS = ("json", "csv", "tmx")
_XML_ILLEGAL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


# ---------------------------------------------------------------------------
# Serialization / lookup helpers


def serialize_unit(unit: TmUnit) -> Dict[str, Any]:
    return {
        "id": unit.id,
        "project_id": unit.project_id,
        "client": unit.client or "",
        "domain": unit.domain or "",
        "source_locale": unit.source_locale,
        "target_locale": unit.target_locale,
        "source_text": unit.source_text,
        "target_text": unit.target_text,
        "approved": bool(unit.approved),
        "origin": unit.origin,
        "note": unit.note or "",
        "created_by": unit.created_by,
        "created_at": iso_utc(unit.created_at),
        "updated_at": iso_utc(unit.updated_at),
    }


def get_unit(session: Session, unit_id: int) -> TmUnit:
    if not is_valid_db_id(unit_id):
        raise NotFoundError("Translation memory unit not found")
    unit = session.get(TmUnit, unit_id)
    if unit is None:
        raise NotFoundError("Translation memory unit not found")
    return unit


def _apply_scope_filters(
    units: Iterable[TmUnit],
    *,
    project_id: Optional[int],
    client: Optional[str],
    domain: Optional[str],
) -> List[TmUnit]:
    out: List[TmUnit] = []
    for unit in units:
        if project_id is not None and unit.project_id not in (None, project_id):
            continue
        if client is not None and client != "" and unit.client not in ("", client):
            continue
        if domain is not None and domain != "" and unit.domain not in ("", domain):
            continue
        out.append(unit)
    return out


def _page_params(page: int, page_size: int) -> Tuple[int, int]:
    if page < 1:
        raise ValidationError("page must be >= 1.")
    if page_size < 1 or page_size > 200:
        raise ValidationError("page_size must be between 1 and 200.")
    return page, page_size


def list_units(
    session: Session,
    *,
    project_id: Optional[int] = None,
    client: Optional[str] = None,
    domain: Optional[str] = None,
    source_locale: Optional[str] = None,
    target_locale: Optional[str] = None,
    approved: Optional[bool] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
) -> Dict[str, Any]:
    _page_params(page, page_size)
    query = session.query(TmUnit)
    if source_locale:
        query = query.filter(TmUnit.source_locale == source_locale.strip())
    if target_locale:
        query = query.filter(TmUnit.target_locale == target_locale.strip())
    if approved is not None:
        query = query.filter(TmUnit.approved.is_(bool(approved)))
    rows = query.order_by(TmUnit.updated_at.desc(), TmUnit.id.desc()).all()
    rows = _apply_scope_filters(rows, project_id=project_id, client=client, domain=domain)
    if search:
        needle = normalize_match_text(search)
        if needle:
            rows = [
                u
                for u in rows
                if needle in normalize_match_text(u.source_text)
                or needle in normalize_match_text(u.target_text)
                or needle in normalize_match_text(u.note)
            ]
    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]
    return {
        "items": [serialize_unit(u) for u in page_rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
        "stats": {
            "total_units": session.query(TmUnit).count(),
            "approved_units": session.query(TmUnit).filter(TmUnit.approved.is_(True)).count(),
        },
    }


# ---------------------------------------------------------------------------
# Validation / CRUD


def _validate_unit_fields(session: Session, payload: Dict[str, Any], existing: Optional[TmUnit] = None) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    current: Dict[str, Any] = {}
    if existing is not None:
        current = {
            "source_text": existing.source_text,
            "target_text": existing.target_text,
            "source_locale": existing.source_locale,
            "target_locale": existing.target_locale,
            "client": existing.client,
            "domain": existing.domain,
            "project_id": existing.project_id,
            "approved": bool(existing.approved),
            "origin": existing.origin,
            "note": existing.note,
        }
    else:
        current = {
            "source_locale": "en",
            "target_locale": "ar",
            "client": "",
            "domain": "",
            "project_id": None,
            "approved": False,
            "origin": "manual",
            "note": "",
        }
    if "source_text" in payload or existing is None:
        current["source_text"] = require_text(
            payload.get("source_text"), "source_text", max_len=MAX_TEXT_CHARS
        )
    if "target_text" in payload or existing is None:
        current["target_text"] = require_text(
            payload.get("target_text"), "target_text", max_len=MAX_TEXT_CHARS
        )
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
    if "approved" in payload:
        current["approved"] = validate_bool(payload["approved"], "approved")
    if "note" in payload:
        note = payload["note"]
        if note is None:
            note = ""
        if not isinstance(note, str) or len(note) > MAX_NOTE_CHARS:
            raise ValidationError("note must be a string (max %d characters)." % MAX_NOTE_CHARS)
        current["note"] = note.strip()
    if "origin" in payload and existing is None:
        origin = payload["origin"]
        if not isinstance(origin, str) or not origin.strip() or len(origin.strip()) > 40:
            raise ValidationError("origin must be a short string.")
        current["origin"] = origin.strip()
    return current


def _safe_tm_index(session: Session, **kwargs: Any) -> None:
    try:
        rag_index.tm_changed(session, **kwargs)
    except EmbeddingUnavailable:
        rag_index.bump_tm_revision(session)
        logger.warning("tm index update deferred: configured embedding provider is unavailable")


def create_unit(session: Session, payload: Dict[str, Any]) -> TmUnit:
    fields = _validate_unit_fields(session, payload if isinstance(payload, dict) else {})
    unit = TmUnit(
        project_id=fields["project_id"],
        client=fields["client"],
        domain=fields["domain"],
        source_locale=fields["source_locale"],
        target_locale=fields["target_locale"],
        source_text=fields["source_text"],
        target_text=fields["target_text"],
        source_norm=normalize_match_text(fields["source_text"]),
        approved=fields["approved"],
        origin=fields.get("origin", "manual"),
        note=fields["note"],
        created_by="local-user",
    )
    try:
        session.add(unit)
        session.flush()
        _safe_tm_index(session, created=[unit])
        add_audit(
            session,
            "tm.create",
            project_id=unit.project_id,
            details={"unit_id": unit.id, "approved": bool(unit.approved), "origin": unit.origin},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(unit)
    return unit


def update_unit(session: Session, unit: TmUnit, payload: Dict[str, Any]) -> TmUnit:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    fields = _validate_unit_fields(session, payload, existing=unit)
    changed = []
    for key in (
        "source_text",
        "target_text",
        "source_locale",
        "target_locale",
        "client",
        "domain",
        "project_id",
        "approved",
        "note",
    ):
        if getattr(unit, key) != fields[key]:
            changed.append(key)
    if not changed:
        return unit
    for key in changed:
        setattr(unit, key, fields[key])
    unit.source_norm = normalize_match_text(unit.source_text)
    unit.updated_at = utcnow()
    try:
        _safe_tm_index(session, updated=[unit])
        add_audit(
            session,
            "tm.update",
            project_id=unit.project_id,
            details={"unit_id": unit.id, "changed_fields": sorted(changed)},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(unit)
    return unit


def delete_unit(session: Session, unit: TmUnit) -> None:
    unit_id = unit.id
    project_id = unit.project_id
    try:
        session.delete(unit)
        session.flush()
        _safe_tm_index(session, deleted_ids=[unit_id])
        add_audit(session, "tm.delete", project_id=project_id, details={"unit_id": unit_id})
        session.commit()
    except Exception:
        session.rollback()
        raise


# ---------------------------------------------------------------------------
# Import


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _xml_text(value: str) -> str:
    return _XML_ILLEGAL_RE.sub("", value or "")


def _parse_tmx(
    text: str,
    defaults: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], int]:
    lowered = text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise ValidationError("DTD/ENTITY declarations are not allowed in TMX imports.", code="unsafe_xml")
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError:
        raise ValidationError("Malformed TMX XML.", code="malformed_tmx")
    if _localname(root.tag).lower() != "tmx":
        raise ValidationError("The file is not a TMX document (root element is not <tmx>).", code="malformed_tmx")
    body = None
    for child in list(root):
        if _localname(child.tag).lower() == "body":
            body = child
            break
    if body is None:
        raise ValidationError("TMX document has no <body>.", code="malformed_tmx")
    xml_lang_attr = "{http://www.w3.org/XML/1998/namespace}lang"
    rows: List[Dict[str, Any]] = []
    skipped = 0
    for tu in list(body):
        if _localname(tu.tag).lower() != "tu":
            continue
        if len(rows) >= MAX_TM_IMPORT_UNITS:
            raise ValidationError(
                "Import exceeds the %d-unit limit." % MAX_TM_IMPORT_UNITS, code="too_many_units"
            )
        props: Dict[str, str] = {}
        note = ""
        for child in list(tu):
            name = _localname(child.tag).lower()
            if name == "prop":
                ptype = (child.attrib.get("type") or "").lower()
                props[ptype] = (child.text or "").strip()
            elif name == "note":
                note = (child.text or "").strip()
        tuvs = []
        for child in list(tu):
            if _localname(child.tag).lower() != "tuv":
                continue
            lang = (child.attrib.get(xml_lang_attr) or child.attrib.get("lang") or "").strip()
            seg_text = None
            for seg in child:
                if _localname(seg.tag).lower() == "seg":
                    seg_text = "".join(seg.itertext())
                    break
            if seg_text is not None:
                tuvs.append((lang, seg_text.strip()))
        if len(tuvs) < 2:
            skipped += 1
            continue
        src_loc = defaults["source_locale"]
        tgt_loc = defaults["target_locale"]
        source_text = None
        target_text = None
        for lang, seg_text in tuvs:
            if lang.lower() == src_loc.lower() or lang.lower().split("-")[0] == src_loc.lower().split("-")[0]:
                if source_text is None:
                    source_text = seg_text
                    if lang:
                        src_loc = lang
            if lang.lower() == tgt_loc.lower() or lang.lower().split("-")[0] == tgt_loc.lower().split("-")[0]:
                if target_text is None:
                    target_text = seg_text
                    if lang:
                        tgt_loc = lang
        if source_text is None and target_text is None:
            source_text, target_text = tuvs[0][1], tuvs[1][1]
            if tuvs[0][0]:
                src_loc = tuvs[0][0]
            if tuvs[1][0]:
                tgt_loc = tuvs[1][0]
        elif source_text is None:
            source_text = next((t for _l, t in tuvs if t != target_text), None)
        elif target_text is None:
            target_text = next((t for _l, t in tuvs if t != source_text), None)
        if not source_text or not target_text:
            skipped += 1
            continue
        approved = defaults["approved"]
        if "x-approved" in props:
            approved = parse_boolish(props.get("x-approved"), defaults["approved"])
        elif "approved" in tu.attrib:
            approved = parse_boolish(tu.attrib.get("approved"), defaults["approved"])
        rows.append(
            {
                "source_text": source_text,
                "target_text": target_text,
                "source_locale": src_loc,
                "target_locale": tgt_loc,
                "client": props.get("x-client", defaults["client"]),
                "domain": props.get("x-domain", defaults["domain"]),
                "project_id": defaults["project_id"],
                "approved": approved,
                "note": note[:MAX_NOTE_CHARS],
            }
        )
    return rows, skipped


def _parse_json_import(text: str, defaults: Dict[str, Any]) -> List[Dict[str, Any]]:
    try:
        payload = json.loads(text)
    except ValueError:
        raise ValidationError("Malformed TM JSON import.", code="malformed_json")
    if isinstance(payload, dict):
        items = payload.get("units")
    else:
        items = payload
    if not isinstance(items, list):
        raise ValidationError("TM JSON import must be a list of units or an object with a 'units' list.", code="malformed_json")
    rows: List[Dict[str, Any]] = []
    for index, item in enumerate(items):
        if len(rows) >= MAX_TM_IMPORT_UNITS:
            raise ValidationError(
                "Import exceeds the %d-unit limit." % MAX_TM_IMPORT_UNITS, code="too_many_units"
            )
        if not isinstance(item, dict):
            raise ValidationError("Unit %d: expected an object." % (index + 1))
        source = item.get("source_text", item.get("source"))
        target = item.get("target_text", item.get("target"))
        if not isinstance(source, str) or not source.strip() or not isinstance(target, str) or not target.strip():
            raise ValidationError("Unit %d: source and target text are required." % (index + 1))
        row = dict(defaults)
        row.update(
            {
                "source_text": source.strip(),
                "target_text": target.strip(),
                "source_locale": str(item.get("source_locale", defaults["source_locale"])),
                "target_locale": str(item.get("target_locale", defaults["target_locale"])),
                "client": str(item.get("client", defaults["client"]) or ""),
                "domain": str(item.get("domain", defaults["domain"]) or ""),
                "project_id": item.get("project_id", defaults["project_id"])
                if item.get("project_id", defaults["project_id"]) is not None
                else None,
                "approved": parse_boolish(item.get("approved"), defaults["approved"]),
                "note": str(item.get("note", "") or "")[:MAX_NOTE_CHARS],
            }
        )
        rows.append(row)
    return rows


def _parse_csv_import(text: str, defaults: Dict[str, Any]) -> List[Dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError("TM CSV import needs a header row with at least source,target.", code="malformed_csv")
    headers = [h.strip().lower() for h in reader.fieldnames if h is not None]
    if not (("source" in headers or "source_text" in headers) and ("target" in headers or "target_text" in headers)):
        raise ValidationError("TM CSV header must include source and target columns.", code="malformed_csv")
    rows: List[Dict[str, Any]] = []
    for index, raw in enumerate(reader):
        if len(rows) >= MAX_TM_IMPORT_UNITS:
            raise ValidationError(
                "Import exceeds the %d-unit limit." % MAX_TM_IMPORT_UNITS, code="too_many_units"
            )
        if raw is None:
            continue
        data = {(k or "").strip().lower(): (v if isinstance(v, str) else "") for k, v in raw.items()}
        if not any(v.strip() for v in data.values()):
            continue
        source = data.get("source_text", data.get("source", "")).strip()
        target = data.get("target_text", data.get("target", "")).strip()
        if not source or not target:
            raise ValidationError("Row %d: source and target text are required." % (index + 2))
        project_value: Any = defaults["project_id"]
        if data.get("project_id", "").strip():
            try:
                project_value = int(data["project_id"].strip())
            except ValueError:
                raise ValidationError("Row %d: project_id must be an integer." % (index + 2))
        rows.append(
            {
                "source_text": source,
                "target_text": target,
                "source_locale": (data.get("source_locale") or defaults["source_locale"]).strip(),
                "target_locale": (data.get("target_locale") or defaults["target_locale"]).strip(),
                "client": (data.get("client") or defaults["client"]).strip(),
                "domain": (data.get("domain") or defaults["domain"]).strip(),
                "project_id": project_value,
                "approved": parse_boolish(data.get("approved"), defaults["approved"]),
                "note": data.get("note", "").strip()[:MAX_NOTE_CHARS],
            }
        )
    return rows


def import_units(
    session: Session,
    filename: str,
    data: bytes,
    *,
    fmt: Optional[str] = None,
    defaults: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    display = clean_display_filename(filename, "import.tm")
    defaults = defaults or {}
    base: Dict[str, Any] = {
        "source_locale": "en",
        "target_locale": "ar",
        "client": "",
        "domain": "",
        "project_id": None,
        "approved": False,
    }
    for key in ("source_locale", "target_locale", "client", "domain", "project_id", "approved"):
        if key in defaults and defaults[key] is not None and defaults[key] != "":
            base[key] = defaults[key]
    base["source_locale"] = validate_locale(base["source_locale"], "source_locale")
    base["target_locale"] = validate_locale(base["target_locale"], "target_locale")
    base["client"] = clean_scope_value(base["client"], "client")
    base["domain"] = clean_scope_value(base["domain"], "domain")
    base["project_id"] = validate_project_scope(session, base["project_id"])
    base["approved"] = parse_boolish(base["approved"], False)

    text = decode_utf8_text(data, "TM file")
    chosen = (fmt or "").strip().lower()
    if not chosen:
        lower_name = display.lower()
        stripped = text.lstrip()
        if lower_name.endswith(".tmx") or stripped.startswith("<"):
            chosen = "tmx"
        elif lower_name.endswith(".json") or stripped.startswith("{") or stripped.startswith("["):
            chosen = "json"
        elif lower_name.endswith(".csv"):
            chosen = "csv"
        else:
            raise ValidationError(
                "Unsupported TM import format. Use JSON, CSV or TMX.", code="unsupported_tm_format"
            )
    if chosen not in TM_FORMATS:
        raise ValidationError("Unsupported TM import format. Use JSON, CSV or TMX.", code="unsupported_tm_format")

    if chosen == "tmx":
        rows, skipped_initial = _parse_tmx(text, base)
    elif chosen == "json":
        rows, skipped_initial = _parse_json_import(text, base), 0
    else:
        rows, skipped_initial = _parse_csv_import(text, base), 0

    existing = set()
    for unit in session.query(TmUnit).all():
        existing.add(
            (
                unit.project_id,
                unit.client or "",
                unit.domain or "",
                unit.source_locale,
                unit.target_locale,
                unit.source_text,
                unit.target_text,
            )
        )
    added = 0
    skipped = skipped_initial
    created_units: List[TmUnit] = []
    try:
        for position, row in enumerate(rows):
            try:
                source_text = require_text(row.get("source_text"), "source_text", max_len=MAX_TEXT_CHARS)
                target_text = require_text(row.get("target_text"), "target_text", max_len=MAX_TEXT_CHARS)
                source_locale = validate_locale(row.get("source_locale"), "source_locale")
                target_locale = validate_locale(row.get("target_locale"), "target_locale")
                client = clean_scope_value(row.get("client", ""), "client")
                domain = clean_scope_value(row.get("domain", ""), "domain")
                project_id = validate_project_scope(session, row.get("project_id"))
            except NotFoundError:
                raise ValidationError("Row %d: project_id does not exist." % (position + 1))
            except ValidationError as exc:
                raise ValidationError("Row %d: %s" % (position + 1, exc.message))
            key = (project_id, client, domain, source_locale, target_locale, source_text, target_text)
            if key in existing:
                skipped += 1
                continue
            existing.add(key)
            unit = TmUnit(
                project_id=project_id,
                client=client,
                domain=domain,
                source_locale=source_locale,
                target_locale=target_locale,
                source_text=source_text,
                target_text=target_text,
                source_norm=normalize_match_text(source_text),
                approved=bool(row.get("approved", False)),
                origin="import",
                note=str(row.get("note", "") or "")[:MAX_NOTE_CHARS],
                created_by="local-user",
            )
            session.add(unit)
            session.flush()
            created_units.append(unit)
            added += 1
        if created_units:
            _safe_tm_index(session, full=True)
        else:
            rag_index.bump_tm_revision(session)
        add_audit(
            session,
            "tm.import",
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
        "units": [serialize_unit(u) for u in created_units[:50]],
    }


# ---------------------------------------------------------------------------
# Export


def _select_export_units(
    session: Session,
    *,
    project_id: Optional[int],
    client: Optional[str],
    domain: Optional[str],
    source_locale: Optional[str],
    target_locale: Optional[str],
    approved: Optional[bool],
) -> List[TmUnit]:
    query = session.query(TmUnit)
    if source_locale:
        query = query.filter(TmUnit.source_locale == source_locale.strip())
    if target_locale:
        query = query.filter(TmUnit.target_locale == target_locale.strip())
    if approved is not None:
        query = query.filter(TmUnit.approved.is_(bool(approved)))
    rows = query.order_by(TmUnit.id.asc()).all()
    return _apply_scope_filters(rows, project_id=project_id, client=client, domain=domain)


def _xml_escape(value: str, attr: bool = False) -> str:
    cleaned = _xml_text(value or "")
    cleaned = cleaned.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if attr:
        cleaned = cleaned.replace('"', "&quot;").replace("\n", "&#10;").replace("\r", "&#13;").replace("\t", "&#9;")
    return cleaned


def _export_tmx(units: Sequence[TmUnit]) -> bytes:
    srclang = units[0].source_locale if units else "en"
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<tmx version="1.4">',
        '  <header creationtool="T.R.A.G.S" creationtoolversion="0.3.0" segtype="sentence" '
        'o-tmf="T.R.A.G.S TM" adminlang="en" srclang="%s" datatype="plaintext" creationdate="%s"/>'
        % (_xml_escape(srclang, True), stamp),
        "  <body>",
    ]
    for unit in units:
        lines.append('    <tu tuid="tm-%d" creationdate="%s">' % (unit.id, _attr_date(unit.created_at)))
        if unit.client:
            lines.append('      <prop type="x-client">%s</prop>' % _xml_escape(unit.client))
        if unit.domain:
            lines.append('      <prop type="x-domain">%s</prop>' % _xml_escape(unit.domain))
        lines.append('      <prop type="x-approved">%s</prop>' % ("true" if unit.approved else "false"))
        if unit.note:
            lines.append("      <note>%s</note>" % _xml_escape(unit.note))
        lines.append('      <tuv xml:lang="%s"><seg>%s</seg></tuv>' % (_xml_escape(unit.source_locale, True), _xml_escape(unit.source_text)))
        lines.append('      <tuv xml:lang="%s"><seg>%s</seg></tuv>' % (_xml_escape(unit.target_locale, True), _xml_escape(unit.target_text)))
        lines.append("    </tu>")
    lines.extend(["  </body>", "</tmx>", ""])
    return "\n".join(lines).encode("utf-8")


def _attr_date(value: Optional[datetime]) -> str:
    if value is None:
        return "19700101T000000Z"
    return value.strftime("%Y%m%dT%H%M%SZ")


def _export_csv(units: Sequence[TmUnit]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(
        [
            "source",
            "target",
            "source_locale",
            "target_locale",
            "client",
            "domain",
            "project_id",
            "approved",
            "origin",
            "note",
        ]
    )
    for unit in units:
        writer.writerow(
            [
                unit.source_text,
                unit.target_text,
                unit.source_locale,
                unit.target_locale,
                unit.client or "",
                unit.domain or "",
                "" if unit.project_id is None else unit.project_id,
                "true" if unit.approved else "false",
                unit.origin,
                unit.note or "",
            ]
        )
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def _export_json(units: Sequence[TmUnit]) -> bytes:
    payload = {
        "format": "trags-tm-v1",
        "units": [
            {
                "source": u.source_text,
                "target": u.target_text,
                "source_locale": u.source_locale,
                "target_locale": u.target_locale,
                "client": u.client or "",
                "domain": u.domain or "",
                "project_id": u.project_id,
                "approved": bool(u.approved),
                "origin": u.origin,
                "note": u.note or "",
            }
            for u in units
        ],
    }
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def export_units(
    session: Session,
    fmt: str,
    *,
    project_id: Optional[int] = None,
    client: Optional[str] = None,
    domain: Optional[str] = None,
    source_locale: Optional[str] = None,
    target_locale: Optional[str] = None,
    approved: Optional[bool] = None,
) -> Tuple[bytes, str, str]:
    chosen = (fmt or "").strip().lower()
    if chosen not in TM_FORMATS:
        raise ValidationError("Unsupported TM export format. Use JSON, CSV or TMX.", code="unsupported_tm_format")
    units = _select_export_units(
        session,
        project_id=project_id,
        client=client,
        domain=domain,
        source_locale=source_locale,
        target_locale=target_locale,
        approved=approved,
    )
    if chosen == "tmx":
        data = _export_tmx(units)
        media = "application/x-tmx+xml; charset=utf-8"
    elif chosen == "csv":
        data = _export_csv(units)
        media = "text/csv; charset=utf-8"
    else:
        data = _export_json(units)
        media = "application/json; charset=utf-8"
    filename = "trags-tm-%s.%s" % (timestamp_slug(), chosen)
    return data, filename, media


# ---------------------------------------------------------------------------
# Lookup


def lookup_units(session: Session, payload: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    source_text = require_text(payload.get("source_text"), "source_text", max_len=MAX_TEXT_CHARS)
    source_locale = validate_locale(payload.get("source_locale", "en") or "en", "source_locale")
    target_locale = validate_locale(payload.get("target_locale", "ar") or "ar", "target_locale")
    project_id = validate_project_scope(session, payload.get("project_id"))
    client = clean_scope_value(payload.get("client"), "client")
    domain = clean_scope_value(payload.get("domain"), "domain")
    if project_id is not None:
        project = session.get(Project, project_id)
        if project is not None:
            if not client:
                client = project.client or ""
            if not domain:
                domain = project.domain or ""
    limit = payload.get("limit", 20)
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 100):
        raise ValidationError("limit must be an integer between 1 and 100.")
    min_score_raw = payload.get("min_score")
    if min_score_raw is None:
        from .settings_service import get_retrieval_settings

        min_score = float(get_retrieval_settings(session).get("fuzzy_min_score", 0.5))
    else:
        if isinstance(min_score_raw, bool) or not isinstance(min_score_raw, (int, float)):
            raise ValidationError("min_score must be a number between 0 and 1.")
        min_score = float(min_score_raw)
        if not (0.0 <= min_score <= 1.0):
            raise ValidationError("min_score must be between 0 and 1.")

    query_norm = normalize_match_text(source_text)
    candidates = (
        session.query(TmUnit)
        .filter(TmUnit.source_locale == source_locale, TmUnit.target_locale == target_locale)
        .all()
    )
    filtered: List[TmUnit] = []
    for unit in candidates:
        # With a project context, shared units plus that project's units apply.
        # Without one, only shared units may be returned.
        if project_id is None:
            if unit.project_id is not None:
                continue
        elif unit.project_id not in (None, project_id):
            continue
        if client and unit.client not in ("", client):
            continue
        if domain and unit.domain not in ("", domain):
            continue
        filtered.append(unit)
    exact: List[Dict[str, Any]] = []
    fuzzy: List[Dict[str, Any]] = []

    def scope_rank(unit: TmUnit) -> int:
        score = 0
        if project_id is not None and unit.project_id == project_id:
            score += 4
        if client and unit.client == client:
            score += 2
        if domain and unit.domain == domain:
            score += 1
        return score

    for unit in filtered:
        unit_norm = unit.source_norm or normalize_match_text(unit.source_text)
        item = serialize_unit(unit)
        item["match"] = "exact" if unit_norm == query_norm else "fuzzy"
        if unit_norm == query_norm:
            item["score"] = 1.0
            exact.append(item)
            continue
        score = fuzzy_similarity(query_norm, unit_norm)
        if score < min_score:
            continue
        item["score"] = score
        fuzzy.append(item)

    exact.sort(
        key=lambda item: (
            item["approved"],
            scope_rank(session.get(TmUnit, item["id"])),
            item["updated_at"] or "",
            item["id"],
        ),
        reverse=True,
    )
    fuzzy.sort(
        key=lambda item: (
            item["score"],
            item["approved"],
            scope_rank(session.get(TmUnit, item["id"])),
            item["updated_at"] or "",
            item["id"],
        ),
        reverse=True,
    )
    return {
        "source_locale": source_locale,
        "target_locale": target_locale,
        "project_id": project_id,
        "client": client,
        "domain": domain,
        "min_score": min_score,
        "exact": exact[:limit],
        "fuzzy": fuzzy[:limit],
        "total_exact": len(exact),
        "total_fuzzy": len(fuzzy),
    }


# ---------------------------------------------------------------------------
# Segment / approval integration


def _segment_locales(document: Document, segment: Segment, project: Project) -> Tuple[str, str]:
    src = segment.source_locale or document.source_locale or project.source_locale or "en"
    tgt = segment.target_locale or document.target_locale or project.target_locale or "ar"
    return src, tgt


def _find_duplicate(
    session: Session,
    *,
    project_id: Optional[int],
    client: str,
    domain: str,
    source_locale: str,
    target_locale: str,
    source_text: str,
    target_text: str,
) -> Optional[TmUnit]:
    return (
        session.query(TmUnit)
        .filter(
            TmUnit.project_id == project_id if project_id is not None else TmUnit.project_id.is_(None),
            TmUnit.client == client,
            TmUnit.domain == domain,
            TmUnit.source_locale == source_locale,
            TmUnit.target_locale == target_locale,
            TmUnit.source_text == source_text,
            TmUnit.target_text == target_text,
        )
        .first()
    )


def add_from_segment(
    session: Session,
    document: Document,
    segment: Segment,
    project: Project,
    approved: bool = True,
) -> Tuple[TmUnit, bool]:
    source_text = (segment.source_text or "").strip()
    target_text = (segment.target_text or "").strip()
    if not source_text or not target_text:
        raise ValidationError(
            "Segment needs both source and target text before it can be added to the translation memory.",
            code="empty_segment",
        )
    src_locale, tgt_locale = _segment_locales(document, segment, project)
    client = project.client or ""
    domain = project.domain or ""
    existing = _find_duplicate(
        session,
        project_id=project.id,
        client=client,
        domain=domain,
        source_locale=src_locale,
        target_locale=tgt_locale,
        source_text=source_text,
        target_text=target_text,
    )
    if existing is not None:
        return existing, False
    unit = TmUnit(
        project_id=project.id,
        client=client,
        domain=domain,
        source_locale=src_locale,
        target_locale=tgt_locale,
        source_text=source_text,
        target_text=target_text,
        source_norm=normalize_match_text(source_text),
        approved=bool(approved),
        origin="segment",
        note="",
        created_by="local-user",
    )
    try:
        session.add(unit)
        session.flush()
        _safe_tm_index(session, created=[unit])
        add_audit(
            session,
            "tm.add_from_segment",
            project_id=project.id,
            document_id=document.id,
            segment_id=segment.id,
            details={
                "unit_id": unit.id,
                "segment_id": segment.id,
                "approved": bool(approved),
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(unit)
    return unit, True


def record_approval_unit(
    session: Session, project: Project, document: Document, segment: Segment
) -> Optional[TmUnit]:
    """Add an approved pair to the TM as part of the approval transaction.

    Called before the caller commits.  Never raises for index problems: if the
    embedding step fails the vector-count check forces a rebuild later.
    """
    source_text = (segment.source_text or "").strip()
    target_text = (segment.target_text or "").strip()
    if not source_text or not target_text:
        return None
    src_locale, tgt_locale = _segment_locales(document, segment, project)
    client = project.client or ""
    domain = project.domain or ""
    existing = _find_duplicate(
        session,
        project_id=project.id,
        client=client,
        domain=domain,
        source_locale=src_locale,
        target_locale=tgt_locale,
        source_text=source_text,
        target_text=target_text,
    )
    if existing is not None:
        if not existing.approved:
            existing.approved = True
            existing.updated_at = utcnow()
            try:
                _safe_tm_index(session, updated=[existing])
            except Exception:  # pragma: no cover - index is rebuilt lazily
                logger.warning("tm index deferred for updated approval unit")
        return existing
    unit = TmUnit(
        project_id=project.id,
        client=client,
        domain=domain,
        source_locale=src_locale,
        target_locale=tgt_locale,
        source_text=source_text,
        target_text=target_text,
        source_norm=normalize_match_text(source_text),
        approved=True,
        origin="approval",
        note="",
        created_by="local-user",
    )
    session.add(unit)
    session.flush()
    try:
        _safe_tm_index(session, created=[unit])
    except Exception:  # pragma: no cover - index is rebuilt lazily
        logger.warning("tm index deferred for approval unit")
        try:
            rag_index.bump_tm_revision(session)
        except Exception:
            pass
    return unit
