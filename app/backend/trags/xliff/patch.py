"""Lossless XLIFF patcher.

Only text inside an existing target container is replaced, or a missing
``<target>`` is inserted directly after its source element.  Every other byte
of the uploaded document, including BOM, XML declaration, CRLF line endings,
namespace prefixes, comments, vendor metadata and alt-trans content, stays
untouched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .errors import ExportError, InvalidXliffError, UnsupportedXliffError
from .spans import Edit, ElementNode, XmlParseError, XmlTree, apply_edits, parse_xml
from .tokens import (
    Token,
    check_xml_text,
    serialize_tokens,
    tag_multiset_signature,
    validate_token_nesting,
    validate_token_shape,
)

_QNAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*(?::[A-Za-z_][A-Za-z0-9_.-]*)?$")


@dataclass
class ExportSpec:
    """Everything needed to patch (or skip) one segment on export."""

    segment_key: str
    imported_tokens: List[Token]
    current_tokens: List[Token]
    target_container_path: Optional[Tuple[int, ...]]
    target_self_closing: bool
    create_target_after_path: Optional[Tuple[int, ...]]
    create_target_qualname: str


def build_patched_document(original: bytes, tree: XmlTree, specs: Sequence[ExportSpec]) -> bytes:
    edits: List[Edit] = []
    touched = 0
    for spec in specs:
        current = validate_token_shape(spec.current_tokens)
        imported = spec.imported_tokens
        if _tokens_equal(current, imported):
            continue
        # Defense in depth: the editor API already rejects tag changes, but the
        # patcher refuses to emit markup whose tag set differs from import.
        # Tags may be repositioned, so compare order-independent identities
        # (raw markup + metadata) and require the moved stream to stay nested.
        if tag_multiset_signature(current) != tag_multiset_signature(imported):
            raise ExportError(
                "Segment %s inline tags differ from the imported segment" % spec.segment_key
            )
        try:
            validate_token_nesting(current)
        except InvalidXliffError:
            raise ExportError(
                "Segment %s inline tags are not properly nested" % spec.segment_key
            )
        if spec.target_container_path is None and spec.create_target_after_path is None:
            raise ExportError(
                "Segment %s has no writable target container" % spec.segment_key
            )
        inner = serialize_tokens(current)
        if spec.target_container_path is not None:
            try:
                node = tree.node(spec.target_container_path)
            except XmlParseError as exc:
                raise ExportError(str(exc))
            if node.self_closing:
                open_tag = _open_from_self_closing(tree, node)
                close_tag = ("</%s>" % node.raw_name).encode("utf-8")
                edits.append(Edit(node.start, node.end, open_tag + inner + close_tag))
            else:
                if node.end_tag_start is None:
                    raise ExportError("Target container is missing a closing tag")
                edits.append(Edit(node.start_tag_end, node.end_tag_start, inner))
        else:
            qualname = spec.create_target_qualname or "target"
            if not _QNAME_RE.match(qualname):
                raise ExportError("Cannot construct a safe target element name")
            try:
                insert_after = tree.node(spec.create_target_after_path or ())
            except XmlParseError as exc:
                raise ExportError(str(exc))
            replacement = (
                ("<%s>" % qualname).encode("utf-8")
                + inner
                + ("</%s>" % qualname).encode("utf-8")
            )
            edits.append(Edit(insert_after.end, insert_after.end, replacement))
        touched += 1
    if not edits:
        return original
    try:
        patched = apply_edits(original, edits)
    except XmlParseError as exc:
        raise ExportError("Could not apply export edits safely: %s" % exc)
    try:
        parse_xml(patched)
    except XmlParseError as exc:
        raise ExportError("Patched XLIFF would not be well-formed: %s" % exc)
    return patched


def _tokens_equal(a: Sequence[Dict[str, Any]], b: Sequence[Dict[str, Any]]) -> bool:
    return _canonical_tokens(a) == _canonical_tokens(b)


def _canonical_tokens(tokens: Iterable[Dict[str, Any]]) -> List[Tuple[Any, ...]]:
    """Compare token content, ignoring insignificant metadata differences."""
    out: List[Tuple[Any, ...]] = []
    for token in tokens:
        if token.get("kind") == "text":
            text = token.get("text", "")
            if not text:
                continue
            if out and out[-1][0] == "text":
                out[-1] = ("text", out[-1][1] + text)
            else:
                out.append(("text", text))
        else:
            out.append(("tag", token.get("raw", "")))
    return out


def _open_from_self_closing(tree: XmlTree, node: ElementNode) -> bytes:
    start_raw = tree.data[node.start : node.start_tag_end]
    body = start_raw[:-1].rstrip()  # drop '>' and trailing whitespace
    if not body.endswith(b"/"):
        raise ExportError("Expected a self-closing target element")
    body = body[:-1].rstrip()
    return body + b">"
