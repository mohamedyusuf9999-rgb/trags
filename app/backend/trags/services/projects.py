"""Projects and their local Arabic/QA settings."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..config import DEFAULT_ARABIC_PROFILE, DEFAULT_QA_THRESHOLDS
from ..db import Document, Project, dumps_json, loads_json, utcnow
from .audit import add_audit
from .errors import NotFoundError, ValidationError, is_valid_db_id

_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


def iso_utc(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def get_project(session: Session, project_id: int) -> Project:
    if not is_valid_db_id(project_id):
        raise NotFoundError("Project not found")
    project = session.get(Project, project_id)
    if project is None:
        raise NotFoundError("Project not found")
    return project


def _validate_locale(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _LOCALE_RE.match(value.strip()):
        raise ValidationError("%s must be a language tag such as 'en' or 'ar-EG'." % field)
    return value.strip()


def _scope_field(value: Any, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("%s must be a string." % field)
    cleaned = value.strip()
    if len(cleaned) > 120:
        raise ValidationError("%s must be at most 120 characters." % field)
    return cleaned


def validate_arabic_profile(raw: Any) -> Dict[str, Any]:
    if raw is None:
        return dict(DEFAULT_ARABIC_PROFILE)
    if not isinstance(raw, dict):
        raise ValidationError("Arabic profile must be an object.")
    merged = dict(DEFAULT_ARABIC_PROFILE)
    text_fields = {
        "variety": 60,
        "tone": 60,
        "gender_policy": 40,
        "default_gender": 40,
    }
    for key, max_len in text_fields.items():
        if key in raw:
            value = raw[key]
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > max_len:
                raise ValidationError("Invalid Arabic profile value for '%s'." % key)
            merged[key] = value.strip()
    if "numerals" in raw:
        if raw["numerals"] not in ("arabic-indic", "western"):
            raise ValidationError("numerals must be 'arabic-indic' or 'western'.")
        merged["numerals"] = raw["numerals"]
    if "punctuation" in raw:
        if raw["punctuation"] not in ("arabic", "source"):
            raise ValidationError("punctuation must be 'arabic' or 'source'.")
        merged["punctuation"] = raw["punctuation"]
    if merged["gender_policy"] not in ("flag", "neutral", "masculine", "feminine"):
        raise ValidationError("gender_policy must be flag, neutral, masculine or feminine.")
    if merged["default_gender"] not in ("neutral", "masculine", "feminine"):
        raise ValidationError("default_gender must be neutral, masculine or feminine.")
    return merged


def validate_qa_thresholds(raw: Any) -> Dict[str, Any]:
    if raw is None:
        return dict(DEFAULT_QA_THRESHOLDS)
    if not isinstance(raw, dict):
        raise ValidationError("QA thresholds must be an object.")
    merged = dict(DEFAULT_QA_THRESHOLDS)

    def number(key: str, low: float, high: float) -> None:
        if key not in raw:
            return
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError("Threshold '%s' must be a number." % key)
        if not (low <= float(value) <= high):
            raise ValidationError("Threshold '%s' is outside the allowed range." % key)
        merged[key] = float(value) if key.startswith("length_ratio") else int(value)

    number("length_ratio_min", 0.05, 1.0)
    number("length_ratio_max", 1.0, 10.0)
    number("min_length_chars", 0, 1000)
    number("inconsistency_min_chars", 1, 1000)
    for key in ("allow_bidi_controls", "require_arabic_plural_categories", "icu_enabled"):
        if key in raw:
            if not isinstance(raw[key], bool):
                raise ValidationError("Threshold '%s' must be true or false." % key)
            merged[key] = raw[key]
    if merged["length_ratio_min"] >= merged["length_ratio_max"]:
        raise ValidationError("length_ratio_min must be smaller than length_ratio_max.")
    return merged


def serialize_project(project: Project, document_count: Optional[int] = None) -> Dict[str, Any]:
    data = {
        "id": project.id,
        "name": project.name,
        "source_locale": project.source_locale,
        "target_locale": project.target_locale,
        "client": project.client or "",
        "domain": project.domain or "",
        "arabic_profile": loads_json(project.arabic_profile_json, {}),
        "qa_thresholds": loads_json(project.qa_thresholds_json, {}),
        "offline_locked": bool(project.offline_locked),
        "created_at": iso_utc(project.created_at),
        "updated_at": iso_utc(project.updated_at),
    }
    if document_count is not None:
        data["document_count"] = document_count
    return data


def list_projects(session: Session) -> List[Dict[str, Any]]:
    projects = session.query(Project).order_by(Project.id.asc()).all()
    out = []
    for project in projects:
        count = session.query(Document).filter(Document.project_id == project.id).count()
        out.append(serialize_project(project, count))
    return out


def create_project(session: Session, payload: Dict[str, Any]) -> Project:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        raise ValidationError("Project name is required (max 200 characters).")
    source_locale = _validate_locale(payload.get("source_locale", "en"), "source_locale")
    target_locale = _validate_locale(payload.get("target_locale", "ar"), "target_locale")
    if payload.get("offline_locked") is False:
        raise ValidationError(
            "Offline lock cannot be disabled; T.R.A.G.S is local-only and makes no remote calls.",
            code="offline_lock_required",
        )
    client = _scope_field(payload.get("client"), "client")
    domain = _scope_field(payload.get("domain"), "domain")
    profile = validate_arabic_profile(payload.get("arabic_profile"))
    thresholds = validate_qa_thresholds(payload.get("qa_thresholds"))
    project = Project(
        name=name.strip(),
        source_locale=source_locale,
        target_locale=target_locale,
        client=client,
        domain=domain,
        arabic_profile_json=dumps_json(profile),
        qa_thresholds_json=dumps_json(thresholds),
        offline_locked=True,
    )
    session.add(project)
    session.flush()
    add_audit(session, "project.create", project_id=project.id, details={"project_id": project.id})
    session.commit()
    session.refresh(project)
    return project


def update_project(session: Session, project: Project, payload: Dict[str, Any]) -> Project:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be an object.")
    if "offline_locked" in payload and payload["offline_locked"] is not True:
        raise ValidationError(
            "Offline lock cannot be disabled; T.R.A.G.S is local-only and makes no remote calls.",
            code="offline_lock_required",
        )
    if "name" in payload:
        name = payload["name"]
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            raise ValidationError("Project name is required (max 200 characters).")
        project.name = name.strip()
    if "source_locale" in payload:
        project.source_locale = _validate_locale(payload["source_locale"], "source_locale")
    if "target_locale" in payload:
        project.target_locale = _validate_locale(payload["target_locale"], "target_locale")
    if "client" in payload:
        project.client = _scope_field(payload["client"], "client")
    if "domain" in payload:
        project.domain = _scope_field(payload["domain"], "domain")
    if "arabic_profile" in payload:
        if not isinstance(payload["arabic_profile"], dict):
            raise ValidationError("Arabic profile must be an object.")
        merged = loads_json(project.arabic_profile_json, {})
        merged.update(payload["arabic_profile"])
        project.arabic_profile_json = dumps_json(validate_arabic_profile(merged))
    if "qa_thresholds" in payload:
        if not isinstance(payload["qa_thresholds"], dict):
            raise ValidationError("QA thresholds must be an object.")
        merged_t = loads_json(project.qa_thresholds_json, {})
        merged_t.update(payload["qa_thresholds"])
        project.qa_thresholds_json = dumps_json(validate_qa_thresholds(merged_t))
    project.offline_locked = True
    project.updated_at = utcnow()
    add_audit(session, "project.update", project_id=project.id, details={"project_id": project.id})
    session.commit()
    session.refresh(project)
    return project
