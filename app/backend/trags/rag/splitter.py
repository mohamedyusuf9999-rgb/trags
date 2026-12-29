"""Deterministic section splitter for style guides and reference documents."""

from __future__ import annotations

import re
from typing import Any, Dict, List

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FALLBACK_CHUNK_CHARS = 1200


def _normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _paragraph_chunks(text: str, limit: int = _FALLBACK_CHUNK_CHARS) -> List[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paragraphs:
        return [text.strip()] if text.strip() else []
    chunks: List[str] = []
    current = ""
    for paragraph in paragraphs:
        if len(paragraph) > limit:
            if current:
                chunks.append(current)
                current = ""
            # Hard-split an over-long paragraph on sentence or word boundaries.
            rest = paragraph
            while len(rest) > limit:
                cut = rest.rfind(". ", 0, limit)
                if cut < limit // 2:
                    cut = rest.rfind(" ", 0, limit)
                if cut < limit // 2:
                    cut = limit
                chunks.append(rest[: cut + 1].strip())
                rest = rest[cut + 1 :].strip()
            if rest:
                current = rest
            continue
        candidate = (current + "\n\n" + paragraph).strip() if current else paragraph
        if len(candidate) > limit and current:
            chunks.append(current)
            current = paragraph
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def split_sections(text: str, title: str = "", whole_max_chars: int = 1200) -> List[Dict[str, Any]]:
    """Split a document into ordered sections.

    * A short document (<= ``whole_max_chars``) is kept whole as one section so
      a short style guide is always sent complete.
    * Longer Markdown documents split at ATX headings (``#``..``######``).
    * Longer plain-text documents fall back to paragraph chunks.

    Each returned section has ``heading``, ``content`` (includes the heading
    line when present) and ``char_count``.
    """
    raw = _normalize_newlines(text)
    stripped = raw.strip()
    if not stripped:
        return []
    doc_title = (title or "").strip()
    if len(stripped) <= max(1, int(whole_max_chars)):
        first_line = stripped.split("\n", 1)[0].strip()
        heading = doc_title or first_line[:200] or "Document"
        return [
            {
                "heading": heading,
                "content": stripped,
                "char_count": len(stripped),
            }
        ]

    lines = stripped.split("\n")
    heading_indexes = [
        (idx, match) for idx, line in enumerate(lines) for match in [_HEADING_RE.match(line)] if match
    ]
    if heading_indexes:
        sections: List[Dict[str, Any]] = []
        first_idx = heading_indexes[0][0]
        preamble = "\n".join(lines[:first_idx]).strip()
        if preamble:
            sections.append(
                {
                    "heading": doc_title or "Introduction",
                    "content": preamble,
                    "char_count": len(preamble),
                }
            )
        for pos, (idx, match) in enumerate(heading_indexes):
            end = heading_indexes[pos + 1][0] if pos + 1 < len(heading_indexes) else len(lines)
            heading_text = match.group(2).strip()[:400]
            content = "\n".join(lines[idx:end]).strip()
            if not content:
                continue
            sections.append(
                {
                    "heading": heading_text,
                    "content": content,
                    "char_count": len(content),
                }
            )
        if sections:
            return sections

    chunks = _paragraph_chunks(stripped)
    sections = []
    for number, chunk in enumerate(chunks, start=1):
        sections.append(
            {
                "heading": "%s — section %d" % (doc_title or "Document", number),
                "content": chunk,
                "char_count": len(chunk),
            }
        )
    return sections
