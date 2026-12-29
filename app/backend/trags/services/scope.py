"""Shared validation helpers for scoped Phase 2/3 resources."""

from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..config import MAX_LOCALE_SCOPE_CHARS
from ..db import Project
from ..textmatch import apply_clean, collapse_ws
from .errors import NotFoundError, ValidationError

_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


def validate_locale(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _LOCALE_RE.match(value.strip()):
        raise ValidationError("%s must be a language tag such as 'en' or 'ar-EG'." % field)
    return value.strip()


def normalize_locale(value: Optional[str], default: str) -> str:
    if value is None or value == "":
        return default
    return str(value).strip()


def clean_scope_value(value: Any, field: str, max_len: int = MAX_LOCALE_SCOPE_CHARS) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("%s must be a string." % field)
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise ValidationError("%s must be at most %d characters." % (field, max_len))
    return cleaned


def validate_bool(value: Any, field: str, default: Optional[bool] = None) -> bool:
    if value is None:
        if default is None:
            raise ValidationError("%s must be true or false." % field)
        return default
    if not isinstance(value, bool):
        raise ValidationError("%s must be true or false." % field)
    return value


def parse_boolish(value: Any, default: bool = False) -> bool:
    """Parse booleans coming from CSV/JSON imports ('true', 'yes', '1', ...)."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "y", "approved"):
            return True
        if lowered in ("0", "false", "no", "n", ""):
            return False
    return default


def validate_project_scope(session: Session, value: Any) -> Optional[int]:
    """Return a valid project id or None for shared (global) resources."""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("project_id must be an integer or null.")
    if value <= 0:
        raise ValidationError("project_id must be a positive integer.")
    if session.get(Project, value) is None:
        raise NotFoundError("Project not found")
    return value


def require_text(
    value: Any,
    field: str,
    *,
    max_len: int,
    single_line: bool = False,
    required: bool = True,
) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError("%s must be a string." % field)
    text = collapse_ws(value) if single_line else value.strip()
    if len(text) > max_len:
        raise ValidationError("%s must be at most %d characters." % (field, max_len))
    if required and not text:
        raise ValidationError("%s is required." % field)
    return text


def decode_utf8_text(data: bytes, label: str = "file") -> str:
    if not data:
        raise ValidationError("The uploaded %s is empty." % label, code="empty_file")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    if b"\x00" in data:
        raise ValidationError(
            "Only UTF-8 text is supported for the %s." % label, code="unsupported_encoding"
        )
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError(
            "Only UTF-8 text (with or without BOM) is supported for the %s." % label,
            code="unsupported_encoding",
        )
