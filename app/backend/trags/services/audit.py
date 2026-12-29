"""Audit log helper.  Never store or log source/target text or API keys."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from ..db import AuditLog, dumps_json

logger = logging.getLogger("trags.audit")


def add_audit(
    session: Session,
    action: str,
    project_id: Optional[int] = None,
    document_id: Optional[int] = None,
    segment_id: Optional[int] = None,
    details: Optional[Dict[str, Any]] = None,
    actor: str = "local-user",
) -> AuditLog:
    entry = AuditLog(
        project_id=project_id,
        document_id=document_id,
        segment_id=segment_id,
        action=action,
        details_json=dumps_json(details or {}),
        actor=actor,
    )
    session.add(entry)
    # IDs and action only; never details or text.
    logger.info("audit action=%s document_id=%s segment_id=%s", action, document_id, segment_id)
    return entry
