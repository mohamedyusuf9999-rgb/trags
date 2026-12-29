"""Inline token model that keeps code/tag markup opaque and byte-exact.

Translatable text is split into text tokens and tag tokens.  A tag token keeps
the original raw XML slice for the element (or, for container tags such as
``<g>`` / ``<pc>``, for the raw opening and closing tags).  The editor edits
text and may reposition tag tokens, but every tag token keeps its metadata and
is re-emitted byte-for-byte.  Tag tokens can never be added, removed, duplicated
or modified, and moving container tags must preserve XML nesting.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .errors import InvalidXliffError, UnsupportedXliffError
from .spans import ElementNode, RawNode, TextNode, XmlTree

Token = Dict[str, Any]

# Elements that wrap editable text and/or other inline elements.
CONTAINER_ELEMENTS = {
    1: {"g", "mrk", "sub"},
    2: {"pc", "mrk"},
}
# Leaf inline elements.  Their entire raw element is preserved as opaque code.
LEAF_ELEMENTS = {
    1: {"x", "bx", "ex", "bpt", "ept", "ph", "it"},
    2: {"sc", "ec", "ph", "cp", "sm", "em"},
}
# Leaf elements whose source/target occurrence is part of the code signature.
CODE_LEAVES = {
    1: {"x", "bx", "ex", "bpt", "ept", "ph", "it"},
    2: {"sc", "ec", "ph", "cp"},
}
# Container elements that are real inline codes (as opposed to annotations).
CODE_CONTAINERS = {
    1: {"g", "sub"},
    2: {"pc"},
}
PAIRED_ROLE = {
    "bpt": "open",
    "ept": "close",
    "bx": "open",
    "ex": "close",
    "sc": "open",
    "ec": "close",
}
SIGNATURE_ATTRS = ("id", "rid", "xid", "mid", "ctype", "type", "equiv-text")
MAX_TOKENS_PER_SEGMENT = 5000
MAX_TEXT_CHARS = 200_000


def attr_dict(node: ElementNode) -> Dict[str, str]:
    """Keep a small set of identifier attributes for QA pairing."""
    out: Dict[str, str] = {}
    for uri, name, value in node.attrs:
        if name in SIGNATURE_ATTRS and name not in out:
            out[name] = value
    return out


def _tag_token(
    name: str,
    raw: str,
    role: str,
    attrs: Dict[str, str],
    code: bool,
    namespace: Optional[str],
) -> Token:
    return {
        "kind": "tag",
        "name": name,
        "raw": raw,
        "role": role,
        "attrs": dict(attrs),
        "code": bool(code),
        "ns": namespace,
    }


def tokenize_inner(tree: XmlTree, container: ElementNode, xliff_major: int) -> List[Token]:
    """Turn the content of a source/target/segment container into tokens.

    Raises ``UnsupportedXliffError`` for unknown inline elements so an export
    can never silently drop structure the editor does not understand.
    """
    if xliff_major not in CONTAINER_ELEMENTS:
        raise UnsupportedXliffError("Unsupported XLIFF major version")
    tokens: List[Token] = []
    _walk_children(tree, container, xliff_major, tokens, depth=0)
    return merge_text_tokens(tokens)


def _append_text(tokens: List[Token], text: str) -> None:
    if not text:
        return
    if tokens and tokens[-1]["kind"] == "text":
        tokens[-1]["text"] += text
    else:
        tokens.append({"kind": "text", "text": text})


def _raw_slice(tree: XmlTree, start: int, end: int) -> str:
    return tree.data[start:end].decode("utf-8")


def _walk_children(
    tree: XmlTree,
    parent: ElementNode,
    xliff_major: int,
    tokens: List[Token],
    depth: int,
) -> None:
    if depth > 40:
        raise UnsupportedXliffError("Inline element nesting is too deep")
    for child in parent.children:
        if isinstance(child, TextNode):
            _append_text(tokens, child.text)
        elif isinstance(child, RawNode):
            if child.kind == "comment":
                tokens.append(
                    _tag_token("#comment", child.raw, "raw", {}, False, None)
                )
            else:
                tokens.append(_tag_token("#pi", child.raw, "raw", {}, False, None))
        elif isinstance(child, ElementNode):
            _handle_element(tree, child, xliff_major, tokens, depth)


def _handle_element(
    tree: XmlTree,
    node: ElementNode,
    xliff_major: int,
    tokens: List[Token],
    depth: int,
) -> None:
    name = node.local
    attrs = attr_dict(node)
    containers = CONTAINER_ELEMENTS[xliff_major]
    leaves = LEAF_ELEMENTS[xliff_major]
    if name in leaves:
        if name not in CODE_LEAVES[xliff_major]:
            code = False
        else:
            code = True
        role = PAIRED_ROLE.get(name, "single")
        tokens.append(
            _tag_token(
                name,
                tree.raw_outer(node),
                role,
                attrs,
                code,
                node.uri,
            )
        )
        return
    if name not in containers:
        # Unknown inline XML is preserved nowhere on edit, so refuse early.
        raise UnsupportedXliffError(
            "Unsupported inline element <%s> inside text content" % name
        )
    is_code = name in CODE_CONTAINERS[xliff_major]
    if node.self_closing:
        tokens.append(
            _tag_token(name, tree.raw_outer(node), "single", attrs, is_code, node.uri)
        )
        return
    open_raw = _raw_slice(tree, node.start, node.start_tag_end)
    tokens.append(_tag_token(name, open_raw, "open", attrs, is_code, node.uri))
    _walk_children(tree, node, xliff_major, tokens, depth + 1)
    if node.end_tag_start is None:
        raise InvalidXliffError("Container element has no closing tag")
    close_raw = _raw_slice(tree, node.end_tag_start, node.end)
    tokens.append(_tag_token(name, close_raw, "close", attrs, is_code, node.uri))


def merge_text_tokens(tokens: Iterable[Token]) -> List[Token]:
    out: List[Token] = []
    for token in tokens:
        if token.get("kind") == "text":
            _append_text(out, token.get("text", ""))
        else:
            out.append(token)
    return out


def tokens_to_text(tokens: Iterable[Token]) -> str:
    return "".join(
        token.get("text", "") for token in tokens if token.get("kind") == "text"
    )


_OPEN_TAG_RE = re.compile(r"^<[A-Za-z_][\w:.-]*(?:\s[^<>]*?)?\s*>$", re.DOTALL)
_SINGLE_TAG_RE = re.compile(
    r"^<([A-Za-z_][\w:.-]*)(?:\s[^<>]*?)?(?:/>|>.*</\1\s*>)$", re.DOTALL
)
_SINGLE_EMPTY_RE = re.compile(r"^<[A-Za-z_][\w:.-]*(?:\s[^<>]*?)?/>$", re.DOTALL)
_CLOSE_TAG_RE = re.compile(r"^</[A-Za-z_][\w:.-]*\s*>$")
_COMMENT_RE = re.compile(r"^<!--.*-->$", re.DOTALL)
_PI_RE = re.compile(r"^<\?.*\?>$", re.DOTALL)


def validate_token_shape(tokens: Any) -> List[Token]:
    """Validate untrusted token JSON coming from the editor API."""
    if not isinstance(tokens, list):
        raise InvalidXliffError("Tokens must be a list")
    if len(tokens) > MAX_TOKENS_PER_SEGMENT:
        raise InvalidXliffError("Too many inline tokens in segment")
    cleaned: List[Token] = []
    total_text = 0
    for item in tokens:
        if not isinstance(item, dict):
            raise InvalidXliffError("Invalid token object")
        kind = item.get("kind")
        if kind == "text":
            text = item.get("text")
            if not isinstance(text, str):
                raise InvalidXliffError("Text token value must be a string")
            total_text += len(text)
            if total_text > MAX_TEXT_CHARS:
                raise InvalidXliffError("Segment target text is too long")
            check_xml_text(text)
            _append_text(cleaned, text)
        elif kind == "tag":
            raw = item.get("raw")
            name = item.get("name")
            role = item.get("role")
            code = item.get("code", False)
            attrs = item.get("attrs", {})
            if not isinstance(raw, str) or not raw or len(raw) > MAX_TEXT_CHARS:
                raise InvalidXliffError("Invalid tag token")
            if not isinstance(name, str) or not isinstance(attrs, dict):
                raise InvalidXliffError("Invalid tag metadata")
            if role not in ("open", "close", "single", "raw"):
                raise InvalidXliffError("Invalid tag role")
            if not isinstance(code, bool):
                raise InvalidXliffError("Invalid tag code flag")
            if not _looks_like_raw_tag(raw, role):
                raise InvalidXliffError("Tag token is not a raw XML tag or element")
            cleaned.append(
                {
                    "kind": "tag",
                    "name": name,
                    "raw": raw,
                    "role": role,
                    "attrs": {
                        str(k): str(v)
                        for k, v in attrs.items()
                        if isinstance(k, str) and isinstance(v, str)
                    },
                    "code": code,
                    "ns": item.get("ns") if isinstance(item.get("ns"), str) else None,
                }
            )
        else:
            raise InvalidXliffError("Unknown token kind")
    return merge_text_tokens(cleaned)


def _looks_like_raw_tag(raw: str, role: str) -> bool:
    if not raw or not raw.startswith("<"):
        return False
    if raw.startswith("<!--"):
        return bool(_COMMENT_RE.match(raw))
    if raw.startswith("<?"):
        return bool(_PI_RE.match(raw))
    if raw.startswith("<!") or raw.startswith("</"):
        return role == "close" and bool(_CLOSE_TAG_RE.match(raw))
    if role == "open":
        # Container open tags are raw start-tag fragments, e.g. ``<g id="1">``.
        end = _tag_close_index(raw)
        if (
            not raw.startswith("</")
            and end == len(raw) - 1
            and not raw.rstrip().endswith("/>")
        ):
            return True
    # A leaf token may be a complete element (``<ph .../>`` or memoQ's
    # ``<bpt>...</bpt>``).  Validate it inside a disposable wrapper.  Expat is
    # namespace-unaware here so vendor prefixes inside the fragment are fine.
    try:
        from xml.parsers import expat

        parser = expat.ParserCreate()
        starts = [0]

        def start(_name, _attrs):
            starts[0] += 1

        parser.StartElementHandler = start
        parser.Parse(("<root>" + raw + "</root>").encode("utf-8"), True)
    except Exception:
        return False
    # wrapper root + exactly one fragment element
    return starts[0] == 2


def _tag_close_index(raw: str) -> Optional[int]:
    quote: Optional[str] = None
    i = 1
    while i < len(raw):
        ch = raw[i]
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "<":
            return None
        elif ch == ">":
            return i
        i += 1
    return None


def check_xml_text(text: str) -> None:
    """Reject characters that cannot be represented in XML 1.0."""
    for ch in text:
        cp = ord(ch)
        if cp in (0x9, 0xA, 0xD) or 0x20 <= cp <= 0xD7FF or 0xE000 <= cp <= 0xFFFD:
            continue
        if 0x10000 <= cp <= 0x10FFFF:
            continue
        raise InvalidXliffError("Text contains a character not allowed in XML 1.0")


def escape_xml_text(text: str) -> str:
    check_xml_text(text)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def serialize_tokens(tokens: Iterable[Token]) -> bytes:
    """Serialize tokens back to UTF-8 XML fragment bytes.

    Tag tokens are emitted exactly as stored.  Text is XML-escaped; only text
    can differ from the imported target fragment.
    """
    parts: List[str] = []
    for token in tokens:
        if token.get("kind") == "text":
            parts.append(escape_xml_text(token.get("text", "")))
        elif token.get("kind") == "tag":
            raw = token.get("raw")
            if not isinstance(raw, str):
                raise InvalidXliffError("Invalid tag token")
            parts.append(raw)
        else:
            raise InvalidXliffError("Unknown token kind")
    return "".join(parts).encode("utf-8")


def token_tag_signature(tokens: Iterable[Token]) -> List[Tuple[str, str, Tuple[Tuple[str, str], ...], bool]]:
    """Canonical order of all tag tokens (code and annotation) for anti-tamper."""
    sig = []
    for token in tokens:
        if token.get("kind") != "tag":
            continue
        attrs = token.get("attrs") or {}
        sig.append(
            (
                str(token.get("name", "")),
                str(token.get("role", "")),
                tuple(sorted((str(k), str(v)) for k, v in attrs.items())),
                bool(token.get("code", False)),
            )
        )
    return sig


def token_raw_signature(tokens: Iterable[Token]) -> List[str]:
    return [str(token.get("raw", "")) for token in tokens if token.get("kind") == "tag"]


def tag_identity(token: Token) -> Tuple[Any, ...]:
    """Complete identity of one tag token (raw markup plus metadata)."""
    attrs = token.get("attrs") or {}
    return (
        str(token.get("raw", "")),
        str(token.get("name", "")),
        str(token.get("role", "")),
        tuple(sorted((str(k), str(v)) for k, v in attrs.items())),
        bool(token.get("code", False)),
        str(token.get("ns") or ""),
    )


def tag_multiset_signature(tokens: Iterable[Token]) -> List[Tuple[Any, ...]]:
    """Order-independent identity of all tag tokens (anti-tamper).

    Tags may be repositioned in a target segment, so order is deliberately
    ignored here; every tag's raw markup and metadata still have to match
    exactly (including duplicates: two identical tags must stay two tags).
    """
    return sorted(tag_identity(t) for t in tokens if t.get("kind") == "tag")


def validate_token_nesting(tokens: Iterable[Token]) -> None:
    """Verify the serialized token stream is well-formed and properly nested.

    Container tags are split into separate open/close tokens, so moving them
    can produce crossing markup (for example a closing tag before its opening
    tag).  Every other token is a complete element or comment/PI.  Wrapping the
    serialized stream in a dummy root and parsing it with expat catches broken
    nesting, mismatched prefixes and truncated markup before anything is saved.
    """
    from xml.parsers import expat

    payload = b"<trags-root>" + serialize_tokens(tokens) + b"</trags-root>"
    parser = expat.ParserCreate()
    try:
        parser.Parse(payload, True)
    except Exception:
        raise InvalidXliffError(
            "Inline tags must stay properly nested (an opening tag must remain before its matching closing tag)"
        )


def code_signature(tokens: Iterable[Token]) -> List[Tuple[str, str, Tuple[Tuple[str, str], ...]]]:
    """Ordered signature of inline code tags used for deterministic QA."""
    out: List[Tuple[str, str, Tuple[Tuple[str, str], ...]]] = []
    for token in tokens:
        if token.get("kind") == "tag" and token.get("code"):
            attrs = token.get("attrs") or {}
            out.append(
                (
                    str(token.get("name", "")),
                    str(token.get("role", "")),
                    tuple(sorted((str(k), str(v)) for k, v in attrs.items())),
                )
            )
    return out


def tokens_content_equal(a: Iterable[Token], b: Iterable[Token]) -> bool:
    """Compare token streams by text content and raw tag markup."""

    def canon(tokens: Iterable[Token]):
        out = []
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

    return canon(a) == canon(b)


def strip_tokens(tokens: List[Token]) -> List[Token]:
    """Return deep-ish copies without shared mutable dicts (for snapshots)."""
    return [dict(token, attrs=dict(token.get("attrs", {}))) if token.get("kind") == "tag" else dict(token) for token in tokens]
