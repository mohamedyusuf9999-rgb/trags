"""AI proposal workflow: generate, preview, accept or reject.

AI never edits a segment or an XLIFF file directly.  A generated proposal is
stored separately, validated against the tag policy and previewed with the
deterministic QA engine.  Accepting a proposal routes the suggested tokens
through the normal guarded edit path (version check, tag identity/nesting,
status becomes ``reviewed`` and any approval is cleared).  Proposals are
never auto-approved and never exported until a human accepts and approves.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from ..db import (
    AiProposal,
    Document,
    Project,
    Segment,
    dumps_json,
    loads_json,
    utcnow,
)
from ..qa.engine import QaSegment, run_qa, summarize
from ..rag.prompt import build_prompt, parse_proposal_output
from ..xliff.errors import InvalidXliffError
from ..xliff.tokens import (
    tag_multiset_signature,
    validate_token_nesting,
    validate_token_shape,
)
from . import qa_service, retrieval_service, term_service
from .audit import add_audit
from .errors import ConflictError, ForbiddenError, NotFoundError, ValidationError, is_valid_db_id
from .llm_service import PROVIDER_NAME, LocalLlmClient
from .projects import iso_utc
from .settings_service import get_llm_settings, get_retrieval_settings

logger = logging.getLogger("trags.agent")

MAX_PROPOSAL_CHARS = 200_000


def get_proposal(session: Session, proposal_id: int) -> AiProposal:
    if not is_valid_db_id(proposal_id):
        raise NotFoundError("Proposal not found")
    proposal = session.get(AiProposal, proposal_id)
    if proposal is None:
        raise NotFoundError("Proposal not found")
    return proposal


def serialize_proposal(proposal: AiProposal, current_version_no: Optional[int] = None) -> Dict[str, Any]:
    tokens = loads_json(proposal.target_tokens_json, None) if proposal.target_tokens_json else None
    data: Dict[str, Any] = {
        "id": proposal.id,
        "document_id": proposal.document_id,
        "segment_id": proposal.segment_id,
        "base_version": proposal.base_version,
        "kind": proposal.kind,
        "provider": proposal.provider,
        "model": proposal.model,
        "proposed_text": proposal.proposed_text,
        "target_tokens": tokens,
        "applicable": bool(proposal.applicable),
        "invalid_reason": proposal.invalid_reason,
        "status": proposal.status,
        "qa_issues": loads_json(proposal.qa_json, []),
        "qa_summary": loads_json(proposal.qa_summary_json, {}),
        "prompt_meta": loads_json(proposal.prompt_meta_json, {}),
        "retrieval_id": proposal.retrieval_id,
        "accepted_version_no": proposal.accepted_version_no,
        "decided_at": iso_utc(proposal.decided_at),
        "created_at": iso_utc(proposal.created_at),
        "updated_at": iso_utc(proposal.updated_at),
    }
    if current_version_no is not None:
        data["stale"] = bool(
            proposal.status == "pending" and proposal.base_version != current_version_no
        )
    return data


def preview_qa(
    session: Session,
    document: Document,
    segment: Segment,
    project: Project,
    tokens: List[Dict[str, Any]],
    target_text: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Run deterministic QA on hypothetical target content for a proposal."""
    thresholds = loads_json(project.qa_thresholds_json, {})
    profile = loads_json(project.arabic_profile_json, {})
    qa_seg = dataclasses.replace(
        qa_service.qa_segment_from_row(segment),
        target_tokens=tokens,
        target_text=target_text,
    )
    entries = term_service.applicable_entries(session, project)
    result = run_qa(
        [qa_seg],
        thresholds=thresholds,
        profile=profile,
        project_target_locale=document.target_locale or project.target_locale or "ar",
        term_entries=entries,
        project_source_locale=document.source_locale or project.source_locale or "en",
    )
    return [issue.to_dict() for issue in result.issues], result.summary


def generate_proposal(
    session: Session,
    document: Document,
    segment: Segment,
    project: Project,
    *,
    transport: Any = None,
    refresh_retrieval: bool = True,
    max_tokens: Optional[int] = None,
    draft_tokens: Any = None,
) -> AiProposal:
    if segment.locked or not segment.editable:
        raise ForbiddenError("This segment is locked; AI proposals cannot be generated for it.", code="locked_segment")
    if not (segment.source_text or "").strip():
        raise ValidationError("This segment has no source text to translate.", code="empty_source")
    base_version = segment.current_version_no
    source_tokens = qa_service.decode_tokens(segment.source_tokens_json)
    target_tokens = qa_service.decode_tokens(segment.target_tokens_json)
    prompt_target_tokens = target_tokens
    draft_from_editor = False
    if draft_tokens is not None:
        # The browser may send the unsaved editor contents so the model reviews
        # what the user actually sees.  Tags still have to be the exact same
        # immutable identities as the saved target; only wording and tag
        # positions/order may differ.
        try:
            cleaned_draft = validate_token_shape(draft_tokens)
        except InvalidXliffError:
            raise ValidationError("draft_tokens must be a valid token list.", code="invalid_tokens")
        if tag_multiset_signature(cleaned_draft) != tag_multiset_signature(target_tokens):
            raise ValidationError(
                "Unsaved draft inline tags are protected: they can be repositioned, "
                "but not added, removed, duplicated or modified.",
                code="inline_tags_protected",
            )
        try:
            validate_token_nesting(cleaned_draft)
        except InvalidXliffError:
            raise ValidationError(
                "Moved inline tags must stay properly nested: an opening tag cannot "
                "move past its matching closing tag.",
                code="inline_tags_unbalanced",
            )
        prompt_target_tokens = cleaned_draft
        draft_from_editor = True
    source_locale, target_locale = retrieval_service.segment_locales(document, segment, project)

    retrieval_record = retrieval_service.retrieve_segment(
        session, document, segment, project, refresh=refresh_retrieval
    )
    retrieval_payload = retrieval_record["retrieval"]
    settings = get_retrieval_settings(session)
    llm_settings = get_llm_settings(session)
    profile = loads_json(project.arabic_profile_json, {})
    messages, prompt_meta = build_prompt(
        source_tokens=source_tokens,
        target_tokens=prompt_target_tokens,
        source_locale=source_locale,
        target_locale=target_locale,
        profile=profile,
        retrieval=retrieval_payload,
        settings=settings,
    )
    max_out = 2048
    if max_tokens is not None:
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not (16 <= max_tokens <= 8192):
            raise ValidationError("max_tokens must be an integer between 16 and 8192.")
        max_out = max_tokens
    client = LocalLlmClient(llm_settings, transport=transport)
    result = client.chat(messages, temperature=0.0, max_tokens=max_out)
    parsed = parse_proposal_output(result["text"], prompt_target_tokens)

    if parsed["applicable"] and parsed["tokens"] is not None:
        qa_issues, qa_summary = preview_qa(
            session, document, segment, project, parsed["tokens"], parsed["text"]
        )
    else:
        qa_issues, qa_summary = [], summarize([], 1, 0)

    prompt_meta.update(
        {
            "llm_model": result["model"],
            "usage": result["usage"],
            "latency_ms": result["latency_ms"],
            "retrieval_id": retrieval_record["id"],
            "retrieval_examples": len(retrieval_payload.get("examples") or []),
            "output_format": "markers-v1",
            "applicable": bool(parsed["applicable"]),
            "invalid_reason": parsed["invalid_reason"],
            "draft_from_editor": draft_from_editor,
        }
    )
    proposed_text = (parsed["text"] or "")[:MAX_PROPOSAL_CHARS]
    proposal = AiProposal(
        document_id=document.id,
        segment_id=segment.id,
        base_version=base_version,
        kind="translate",
        provider=PROVIDER_NAME,
        model=result["model"],
        proposed_text=proposed_text,
        target_tokens_json=dumps_json(parsed["tokens"]) if parsed["applicable"] and parsed["tokens"] is not None else None,
        applicable=bool(parsed["applicable"]),
        invalid_reason=parsed["invalid_reason"],
        status="pending",
        qa_json=dumps_json(qa_issues),
        qa_summary_json=dumps_json(qa_summary),
        prompt_meta_json=dumps_json(prompt_meta),
        retrieval_id=retrieval_record["id"],
    )
    try:
        session.add(proposal)
        session.flush()
        add_audit(
            session,
            "proposal.create",
            project_id=project.id,
            document_id=document.id,
            segment_id=segment.id,
            details={
                "proposal_id": proposal.id,
                "segment_id": segment.id,
                "base_version": base_version,
                "applicable": bool(proposal.applicable),
                "invalid_reason": proposal.invalid_reason,
                "model": proposal.model,
                "retrieval_id": proposal.retrieval_id,
                "examples_included": prompt_meta.get("examples_included", 0),
                "prompt_chars": prompt_meta.get("prompt_chars", 0),
                "draft_from_editor": draft_from_editor,
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(proposal)
    logger.info(
        "proposal_id=%s segment_id=%s applicable=%s reason=%s model=%s retrieval_id=%s",
        proposal.id,
        segment.id,
        proposal.applicable,
        proposal.invalid_reason,
        proposal.model,
        proposal.retrieval_id,
    )
    return proposal


def list_proposals(session: Session, segment: Segment, limit: int = 50) -> List[Dict[str, Any]]:
    rows = (
        session.query(AiProposal)
        .filter(AiProposal.segment_id == segment.id)
        .order_by(AiProposal.id.desc())
        .limit(max(1, min(int(limit), 200)))
        .all()
    )
    return [serialize_proposal(row, segment.current_version_no) for row in rows]


def accept_proposal(
    session: Session,
    proposal: AiProposal,
    document: Document,
    segment: Segment,
    project: Project,
    base_version: Optional[int] = None,
) -> Tuple[AiProposal, Segment, bool]:
    if proposal.status != "pending":
        raise ConflictError(
            "This proposal has already been decided.", code="proposal_not_pending"
        )
    if proposal.segment_id != segment.id:
        raise NotFoundError("Proposal not found")
    if base_version is not None:
        if (
            isinstance(base_version, bool)
            or not isinstance(base_version, int)
            or base_version != segment.current_version_no
            or base_version != proposal.base_version
        ):
            raise ConflictError(
                "This segment changed since the proposal was generated. Generate a new proposal.",
                code="proposal_stale",
                extra={"current_version_no": segment.current_version_no, "proposal_base_version": proposal.base_version},
            )
    if proposal.base_version != segment.current_version_no:
        raise ConflictError(
            "This segment changed since the proposal was generated. Generate a new proposal.",
            code="proposal_stale",
            extra={"current_version_no": segment.current_version_no, "proposal_base_version": proposal.base_version},
        )
    if not proposal.applicable or not proposal.target_tokens_json:
        raise ValidationError(
            "This proposal cannot be applied because it did not pass tag validation.",
            code="proposal_not_applicable",
            extra={"invalid_reason": proposal.invalid_reason},
        )
    tokens = loads_json(proposal.target_tokens_json, [])
    segment, changed = qa_service.edit_segment(
        session, document, segment, project, segment.current_version_no, tokens
    )
    now = utcnow()
    proposal.status = "accepted"
    proposal.accepted_version_no = segment.current_version_no
    proposal.decided_at = now
    proposal.updated_at = now
    try:
        add_audit(
            session,
            "proposal.accept",
            project_id=project.id,
            document_id=document.id,
            segment_id=segment.id,
            details={
                "proposal_id": proposal.id,
                "segment_id": segment.id,
                "changed": bool(changed),
                "version_no": segment.current_version_no,
                "base_version": proposal.base_version,
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(proposal)
    session.refresh(segment)
    return proposal, segment, changed


def reject_proposal(
    session: Session, proposal: AiProposal, document: Document
) -> AiProposal:
    if proposal.status == "rejected":
        return proposal
    if proposal.status != "pending":
        raise ConflictError(
            "This proposal has already been accepted and cannot be rejected.",
            code="proposal_not_pending",
        )
    proposal.status = "rejected"
    proposal.decided_at = utcnow()
    proposal.updated_at = utcnow()
    try:
        add_audit(
            session,
            "proposal.reject",
            project_id=document.project_id,
            document_id=document.id,
            segment_id=proposal.segment_id,
            details={"proposal_id": proposal.id, "segment_id": proposal.segment_id},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(proposal)
    return proposal
