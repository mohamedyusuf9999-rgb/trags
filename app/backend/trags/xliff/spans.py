"""Span-preserving XML parsing for lossless XLIFF round-trips.

The standard XML libraries do not expose the original byte ranges of elements
and text, and serialising a parsed tree rewrites namespaces, quoting, whitespace
and attribute order. This module uses Expat only to validate XML and locate
offsets; every edit is later spliced into the original UTF-8 bytes.

Security constraints:
  * only UTF-8 (with or without BOM) is supported;
  * external entities are never fetched;
  * a DOCTYPE with an internal subset is rejected;
  * nesting depth and input size are bounded by the caller.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple
from xml.parsers import expat

from ..config import MAX_XML_DEPTH


class XmlParseError(ValueError):
    """Safe XML error. Messages never contain document text."""


class UnsafeXmlError(XmlParseError):
    """Unsupported or dangerous XML construct."""


class XmlEncodingError(XmlParseError):
    """XML is not UTF-8 encoded."""


_XML_DECL_ENCODING = re.compile(
    r"<\?xml[^>]*?encoding\s*=\s*['\"]([^'\"]+)['\"]", re.IGNORECASE
)
_RAW_NAME = re.compile(r"^<\s*([^\s/>]+)")


@dataclass
class TextNode:
    text: str


@dataclass
class RawNode:
    """A comment or processing instruction, preserved as opaque text."""

    raw: str
    start: int
    end: int
    kind: str  # "comment" | "pi"


@dataclass
class ElementNode:
    uri: Optional[str]
    local: str
    raw_name: str
    attrs: List[Tuple[Optional[str], str, str]]
    start: int
    start_tag_end: int
    self_closing: bool
    end_tag_start: Optional[int]
    end: int
    path: Tuple[int, ...]
    parent: Optional["ElementNode"] = field(default=None, repr=False)
    children: List[Any] = field(default_factory=list, repr=False)
    element_children: List["ElementNode"] = field(default_factory=list, repr=False)

    def attr(self, local: str, default: Optional[str] = None) -> Optional[str]:
        for _uri, name, value in self.attrs:
            if name == local:
                return value
        return default

    def attr_ns(self, local: str, uri: Optional[str] = None) -> Optional[str]:
        for a_uri, name, value in self.attrs:
            if name == local and (uri is None or a_uri == uri):
                return value
        return None

    def child_elements(self, local: Optional[str] = None) -> List["ElementNode"]:
        if local is None:
            return list(self.element_children)
        return [child for child in self.element_children if child.local == local]

    def first_child(self, local: str) -> Optional["ElementNode"]:
        for child in self.element_children:
            if child.local == local:
                return child
        return None

    def iter_descendants(self, local: Optional[str] = None) -> Iterable["ElementNode"]:
        for child in self.element_children:
            if local is None or child.local == local:
                yield child
            for descendant in child.iter_descendants(local):
                yield descendant


class XmlTree:
    def __init__(self, data: bytes, root: ElementNode, by_path: Dict[Tuple[int, ...], ElementNode]):
        self.data = data
        self.root = root
        self.by_path = by_path

    def node(self, path: Iterable[int]) -> ElementNode:
        key = tuple(path)
        try:
            return self.by_path[key]
        except KeyError:
            raise XmlParseError("Referenced XML element no longer exists in the original file")

    def raw_slice(self, start: int, end: int) -> str:
        return self.data[start:end].decode("utf-8")

    def raw_start_tag(self, node: ElementNode) -> str:
        return self.raw_slice(node.start, node.start_tag_end)

    def raw_outer(self, node: ElementNode) -> str:
        return self.raw_slice(node.start, node.end)

    def raw_end_tag(self, node: ElementNode) -> str:
        if node.self_closing or node.end_tag_start is None:
            return ""
        return self.raw_slice(node.end_tag_start, node.end)

    def inner_bytes(self, node: ElementNode) -> bytes:
        if node.self_closing or node.end_tag_start is None:
            return b""
        return self.data[node.start_tag_end:node.end_tag_start]


def _ensure_utf8(data: bytes) -> None:
    if not isinstance(data, (bytes, bytearray)):
        raise XmlParseError("XML input must be bytes")
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff") or data.startswith(b"\x00\x00\xfe\xff"):
        raise XmlEncodingError("Only UTF-8 XLIFF XML is supported for lossless round-trip")
    head = bytes(data[:512]).decode("ascii", "ignore")
    match = _XML_DECL_ENCODING.search(head)
    if match:
        declared = match.group(1).strip().lower().replace("_", "-")
        if declared not in ("utf-8", "utf8"):
            raise XmlEncodingError("Only UTF-8 XLIFF XML is supported for lossless round-trip")
    try:
        bytes(data).decode("utf-8")
    except UnicodeDecodeError:
        raise XmlEncodingError("File is not valid UTF-8")


def _tag_end(data: bytes, start: int) -> Tuple[int, bool]:
    """Return (index of closing '>', is_self_closing) for a start tag."""
    quote = 0
    i = start + 1
    n = len(data)
    while i < n:
        b = data[i]
        if quote:
            if b == quote:
                quote = 0
        elif b in (34, 39):  # " or '
            quote = b
        elif b == 62:  # >
            return i, data[i - 1] == 47  # '/'
        i += 1
    raise XmlParseError("Unterminated XML tag")


def _split_expanded(name: str) -> Tuple[Optional[str], str]:
    # Expat's namespace separator is a single space; XML URIs contain no spaces.
    if " " in name:
        uri, local = name.rsplit(" ", 1)
        return uri, local
    return None, name


def parse_xml(data: bytes, max_depth: int = MAX_XML_DEPTH) -> XmlTree:
    """Parse UTF-8 XML bytes and return a span-preserving tree."""
    _ensure_utf8(data)
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    by_path: Dict[Tuple[int, ...], ElementNode] = {}
    stack: List[ElementNode] = []
    pending_text: Dict[Tuple[int, ...], List[str]] = {}
    state: Dict[str, Any] = {"root": None, "doctype": None}

    def start_namespace_decl(prefix, uri):  # pragma: no cover - handled by Expat
        return None

    def start_doctype(name, sysid, pubid, has_internal_subset):
        if has_internal_subset:
            raise UnsafeXmlError("XML DOCTYPE with an internal subset is not allowed")
        if state["doctype"] is not None:
            raise UnsafeXmlError("Multiple DOCTYPE declarations are not allowed")
        state["doctype"] = name

    def external_entity_ref(context, base, system_id, public_id):
        raise UnsafeXmlError("External XML entities are not allowed")

    def entity_decl(*args):
        raise UnsafeXmlError("XML entity declarations are not allowed")

    def start_element(name, attrs):
        uri, local = _split_expanded(name)
        idx = parser.CurrentByteIndex
        if idx < 0 or idx >= len(data) or data[idx:idx + 1] != b"<":
            raise XmlParseError("Unable to locate XML start tag; unsupported encoding or construct")
        if len(stack) >= max_depth:
            raise UnsafeXmlError("XML nesting is too deep")
        close_idx, self_closing = _tag_end(data, idx)
        tag_end = close_idx + 1
        raw_tag = data[idx:tag_end].decode("utf-8")
        match = _RAW_NAME.match(raw_tag)
        if not match:
            raise XmlParseError("Malformed XML start tag")
        raw_name = match.group(1)
        attr_list: List[Tuple[Optional[str], str, str]] = []
        for key, value in attrs.items():
            a_uri, a_local = _split_expanded(key)
            attr_list.append((a_uri, a_local, value))
        if stack:
            parent = stack[-1]
            path = parent.path + (len(parent.element_children),)
        else:
            parent = None
            path = ()
        node = ElementNode(
            uri=uri,
            local=local,
            raw_name=raw_name,
            attrs=attr_list,
            start=idx,
            start_tag_end=tag_end,
            self_closing=self_closing,
            end_tag_start=None,
            end=tag_end if self_closing else -1,
            path=path,
            parent=parent,
        )
        if parent is not None:
            parent.children.append(node)
            parent.element_children.append(node)
        else:
            if state["root"] is not None:
                raise XmlParseError("XML has more than one root element")
            state["root"] = node
        by_path[path] = node
        stack.append(node)

    def end_element(name):
        if not stack:
            raise XmlParseError("Unexpected XML close tag")
        node = stack.pop()
        _uri, _local = _split_expanded(name)
        if node.self_closing:
            # Expat reports the end of a self-closing element after its only tag.
            if parser.CurrentByteIndex != node.end:
                node.end = node.end  # keep the start-tag end; spans stay exact
            return
        idx = parser.CurrentByteIndex
        if idx < 0 or data[idx:idx + 2] != b"</":
            raise XmlParseError("Unable to locate XML end tag")
        close_idx = data.find(b">", idx)
        if close_idx < 0:
            raise XmlParseError("Unterminated XML end tag")
        node.end_tag_start = idx
        node.end = close_idx + 1

    def char_data(text):
        if not stack or not text:
            return
        parent = stack[-1]
        if parent.children and isinstance(parent.children[-1], TextNode):
            parent.children[-1].text += text
        else:
            parent.children.append(TextNode(text))

    def comment_handler(text):
        if not stack:
            return
        idx = parser.CurrentByteIndex
        end_idx = data.find(b"-->", idx + 4)
        if idx < 0 or data[idx:idx + 4] != b"<!--" or end_idx < 0:
            raise XmlParseError("Unable to locate XML comment span")
        end = end_idx + 3
        stack[-1].children.append(
            RawNode(raw=data[idx:end].decode("utf-8"), start=idx, end=end, kind="comment")
        )

    def pi_handler(target, text):
        if not stack:
            return
        idx = parser.CurrentByteIndex
        end_idx = data.find(b"?>", idx + 2)
        if idx < 0 or data[idx:idx + 2] != b"<?" or end_idx < 0:
            raise XmlParseError("Unable to locate XML processing instruction span")
        end = end_idx + 2
        stack[-1].children.append(
            RawNode(raw=data[idx:end].decode("utf-8"), start=idx, end=end, kind="pi")
        )

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.CharacterDataHandler = char_data
    parser.CommentHandler = comment_handler
    parser.ProcessingInstructionHandler = pi_handler
    parser.StartDoctypeDeclHandler = start_doctype
    parser.ExternalEntityRefHandler = external_entity_ref
    parser.EntityDeclHandler = entity_decl
    parser.StartNamespaceDeclHandler = start_namespace_decl
    try:
        parser.Parse(data, True)
    except (UnsafeXmlError, XmlParseError):
        raise
    except expat.ExpatError as exc:
        raise XmlParseError(
            "Malformed XML (line %s, column %s)" % (exc.lineno, exc.offset)
        )
    except (UnicodeError, ValueError) as exc:
        raise XmlParseError("Unable to parse XML: %s" % type(exc).__name__)
    root = state["root"]
    if root is None:
        raise XmlParseError("XML document has no root element")
    if stack:
        raise XmlParseError("Malformed XML: unclosed elements")
    return XmlTree(bytes(data), root, by_path)


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    replacement: bytes

    def __post_init__(self):
        if self.start < 0 or self.end < self.start:
            raise ValueError("Invalid edit range")


def apply_edits(data: bytes, edits: List[Edit]) -> bytes:
    """Apply non-overlapping byte edits. Zero-length insertions may share an offset."""
    if not edits:
        return data
    ordered = sorted(enumerate(edits), key=lambda pair: (pair[1].start, pair[1].end, pair[0]))
    cursor = 0
    chunks: List[bytes] = []
    pending_insert_at: Optional[int] = None
    for _idx, edit in ordered:
        if edit.end < cursor:
            raise XmlParseError("Overlapping export edits")
        if edit.start < cursor:
            raise XmlParseError("Overlapping export edits")
        if edit.start == edit.end and edit.start == cursor and pending_insert_at == cursor:
            # Consecutive zero-length insertions at the same point are allowed
            # and keep their caller-supplied order.
            chunks.append(edit.replacement)
            continue
        if edit.start > cursor:
            chunks.append(data[cursor:edit.start])
            cursor = edit.start
        if edit.start == edit.end:
            chunks.append(edit.replacement)
            pending_insert_at = edit.start
        else:
            chunks.append(edit.replacement)
            cursor = edit.end
            pending_insert_at = None
    if cursor < len(data):
        chunks.append(data[cursor:])
    return b"".join(chunks)
