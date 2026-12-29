"""XLIFF 1.2 / 2.x adapter built on the span-preserving XML tree."""

from __future__ import annotations

from typing import Dict, Iterator, List, Optional, Tuple

from .errors import InvalidXliffError, UnsupportedXliffError
from .models import FORMAT_LABELS, ParsedFile, ParsedSegment
from .spans import ElementNode, TextNode, XmlTree, parse_xml
from .tokens import tokenize_inner

XLIFF1_NS = "urn:oasis:names:tc:xliff:document:1.2"
XLIFF2_NS = "urn:oasis:names:tc:xliff:document:2.0"
SDL_NS = "http://sdl.com/FileTypes/SdlXliff/1.0"
MQ_NS = "MQXliff"
MX_NS = "http://www.memsource.com/mxlf/2.0"
UNSUPPORTED_LEGACY_NS = {
    "urn:oasis:names:tc:xliff:document:1.0": "1.0",
    "urn:oasis:names:tc:xliff:document:1.1": "1.1",
}
TRUE_VALUES = {"true", "1", "yes", "locked"}


def parse_xliff(data: bytes) -> Tuple[XmlTree, ParsedFile]:
    """Parse and classify XLIFF bytes. Raises safe XliffError subclasses."""
    tree = parse_xml(data)
    root = tree.root
    if root.local != "xliff":
        raise InvalidXliffError("File root is not an <xliff> element")
    nsmap_uris = set()
    # ElementNode does not keep xmlns declarations; vendor detection uses
    # element URIs, attribute URIs and unit/child names instead.
    uri = root.uri or ""
    root_version = root.attr("version") or ""
    if uri == XLIFF1_NS:
        return tree, _parse_xliff1(tree, root, root_version)
    if uri == XLIFF2_NS:
        return tree, _parse_xliff2(tree, root, root_version)
    if uri in UNSUPPORTED_LEGACY_NS:
        raise UnsupportedXliffError(
            "XLIFF %s is not supported; only XLIFF 1.2 and 2.0/2.1 are accepted"
            % UNSUPPORTED_LEGACY_NS[uri]
        )
    if uri == "" and root_version.startswith("1.1"):
        raise UnsupportedXliffError(
            "XLIFF 1.1 is not supported; only XLIFF 1.2 and 2.0/2.1 are accepted"
        )
    if root_version.startswith("2.") and uri != XLIFF2_NS:
        raise UnsupportedXliffError(
            "XLIFF 2.x namespace is not the OASIS XLIFF 2.0/2.1 namespace"
        )
    raise UnsupportedXliffError(
        "Unsupported or missing XLIFF namespace; only XLIFF 1.2 and 2.0/2.1 are accepted"
    )


# ---------------------------------------------------------------------------
# Shared helpers


def _is_locked(node: ElementNode) -> bool:
    for _uri, name, value in node.attrs:
        if name == "locked" and (value or "").strip().lower() in TRUE_VALUES:
            return True
    return False


def _translate_no(node: ElementNode) -> bool:
    return (node.attr("translate") or "").strip().lower() == "no"


def _first_direct(node: ElementNode, local: str) -> Optional[ElementNode]:
    matches = [c for c in node.element_children if c.local == local]
    if len(matches) > 1:
        raise UnsupportedXliffError(
            "Multiple <%s> elements are not supported in this position" % local
        )
    return matches[0] if matches else None


def _direct_children(node: ElementNode, local: str) -> List[ElementNode]:
    return [c for c in node.element_children if c.local == local]


def _prefix_of(raw_name: str) -> str:
    return raw_name.split(":", 1)[0] + ":" if ":" in raw_name else ""


def _vendor_status_xliff1(unit: ElementNode) -> Optional[str]:
    # memoQ vendor status lives in its own namespace; prefer namespaced status
    for uri, name, value in unit.attrs:
        if name == "status" and uri and value:
            return value
    for uri, name, value in unit.attrs:
        if name == "confirmed" and uri and value:
            return value
    value = unit.attr("state") or unit.attr("status")
    return value


def _detect_vendor_xliff1(root: ElementNode) -> str:
    units = list(_iter_xliff1_units(root))
    sample = units[:20]
    for unit in sample:
        for uri, _name, _value in unit.attrs:
            if uri == SDL_NS:
                return "sdl"
            if uri == MQ_NS:
                return "memoq"
            if uri == MX_NS:
                return "memsource"
        for child in unit.element_children:
            if child.uri == SDL_NS or child.uri == MQ_NS or child.uri == MX_NS:
                return {
                    SDL_NS: "sdl",
                    MQ_NS: "memoq",
                    MX_NS: "memsource",
                }[child.uri]
            for uri, _name, _value in child.attrs:
                if uri == SDL_NS:
                    return "sdl"
                if uri == MQ_NS:
                    return "memoq"
                if uri == MX_NS:
                    return "memsource"
    return "standard"


# ---------------------------------------------------------------------------
# XLIFF 1.2


def _iter_units_in_file(file_node: ElementNode) -> Iterator[ElementNode]:
    """Yield trans-unit elements inside one file's body, recursing groups."""
    for body in _direct_children(file_node, "body"):
        stack: List[ElementNode] = [c for c in reversed(body.element_children)]
        while stack:
            node = stack.pop()
            if node.local == "trans-unit":
                yield node
                continue
            if node.local == "group":
                stack.extend(reversed(node.element_children))


def _iter_xliff1_units(root: ElementNode) -> Iterator[ElementNode]:
    for file_node in _direct_children(root, "file"):
        for unit in _iter_units_in_file(file_node):
            yield unit


def _parse_xliff1(tree: XmlTree, root: ElementNode, root_version: str) -> ParsedFile:
    files = _direct_children(root, "file")
    if not files:
        raise InvalidXliffError("XLIFF 1.2 file has no <file> element")
    vendor = _detect_vendor_xliff1(root)
    label = FORMAT_LABELS.get((vendor, 1)) or FORMAT_LABELS[("standard", 1)]
    if vendor == "standard" and root_version not in ("1.2", ""):
        # Vendor files often put their own root version (e.g. SDL 1.0/MX 2.13)
        # but the namespace still identifies XLIFF 1.2.
        label = "XLIFF 1.2"
    source_locale = files[0].attr("source-language")
    target_locale = files[0].attr("target-language")
    original = files[0].attr("original")
    datatype = files[0].attr("datatype")
    parsed_segments: List[ParsedSegment] = []
    unit_ordinal = 0
    locked_units = 0
    editable_units = 0
    total_units = 0
    for file_node in files:
        file_src = file_node.attr("source-language")
        file_tgt = file_node.attr("target-language")
        for unit in _iter_units_in_file(file_node):
            total_units += 1
            unit_ordinal += 1
            locked = _translate_no(unit) or _is_locked(unit)
            if locked:
                locked_units += 1
            else:
                editable_units += 1
            unit_id = unit.attr("id") or ("unit-%d" % unit_ordinal)
            source_node = _first_direct(unit, "source")
            seg_source = _first_direct(unit, "seg-source")
            target_node = _first_direct(unit, "target")
            if source_node is None:
                raise InvalidXliffError(
                    "trans-unit %s has no <source> element" % _safe_id(unit_id)
                )
            source_container = seg_source or source_node
            seg_status_map = _sdl_seg_statuses(unit)
            seg_mrks = [
                c
                for c in source_container.element_children
                if c.local == "mrk" and (c.attr("mtype") or "") == "seg"
            ]
            if seg_mrks:
                if not locked and target_node is None:
                    raise UnsupportedXliffError(
                        "Segmented trans-unit %s has no target container; editing this structure is not supported"
                        % _safe_id(unit_id)
                    )
                target_mrks: Dict[str, ElementNode] = {}
                if target_node is not None:
                    for c in target_node.element_children:
                        if c.local == "mrk" and (c.attr("mtype") or "") == "seg":
                            mid = c.attr("mid")
                            if mid:
                                if mid in target_mrks:
                                    raise UnsupportedXliffError(
                                        "Duplicate target segment mid in trans-unit %s"
                                        % _safe_id(unit_id)
                                    )
                                target_mrks[mid] = c
                seen_mids = set()
                for mrk in seg_mrks:
                    mid = mrk.attr("mid")
                    if not mid:
                        raise UnsupportedXliffError(
                            "Segmented source in trans-unit %s is missing mid"
                            % _safe_id(unit_id)
                        )
                    if mid in seen_mids:
                        raise UnsupportedXliffError(
                            "Duplicate source segment mid in trans-unit %s"
                            % _safe_id(unit_id)
                        )
                    seen_mids.add(mid)
                    target_mrk = target_mrks.get(mid)
                    if target_mrk is None and not locked:
                        raise UnsupportedXliffError(
                            "Segmented trans-unit %s is missing target mid %s; editing this structure is not supported"
                            % (_safe_id(unit_id), _safe_id(mid))
                        )
                    source_tokens = tokenize_inner(tree, mrk, 1)
                    if target_mrk is not None:
                        target_tokens = (
                            []
                            if target_mrk.self_closing
                            else tokenize_inner(tree, target_mrk, 1)
                        )
                        target_present = True
                        container_path = target_mrk.path
                        self_closing = target_mrk.self_closing
                    else:
                        target_tokens = []
                        target_present = False
                        container_path = None
                        self_closing = False
                    merged_target_status = _merge_status(
                        _vendor_status_xliff1(unit), seg_status_map.get(mid)
                    )
                    parsed_segments.append(
                        ParsedSegment(
                            ordinal=len(parsed_segments) + 1,
                            unit_ordinal=unit_ordinal,
                            unit_id=unit_id,
                            segment_id=mid,
                            locked=locked,
                            editable=not locked,
                            vendor_status=merged_target_status,
                            source_locale=file_src or source_locale,
                            target_locale=file_tgt or target_locale,
                            source_tokens=source_tokens,
                            target_tokens=target_tokens,
                            target_present=target_present,
                            target_container_path=container_path,
                            target_self_closing=self_closing,
                        )
                    )
                continue

            # Non-segmented unit: one segment built from source (or seg-source)
            # and the direct <target> child when present.
            source_tokens = tokenize_inner(tree, source_container, 1)
            if target_node is not None:
                target_tokens = (
                    [] if target_node.self_closing else tokenize_inner(tree, target_node, 1)
                )
                target_present = True
                container_path = target_node.path
                self_closing = target_node.self_closing
                create_path = None
            else:
                target_tokens = []
                target_present = False
                container_path = None
                self_closing = False
                create_path = None if locked else source_container.path
            qualname = _prefix_of(source_container.raw_name) + "target"
            parsed_segments.append(
                ParsedSegment(
                    ordinal=len(parsed_segments) + 1,
                    unit_ordinal=unit_ordinal,
                    unit_id=unit_id,
                    segment_id="1",
                    locked=locked,
                    editable=not locked,
                    vendor_status=_vendor_status_xliff1(unit),
                    source_locale=file_src or source_locale,
                    target_locale=file_tgt or target_locale,
                    source_tokens=source_tokens,
                    target_tokens=target_tokens,
                    target_present=target_present,
                    target_container_path=container_path,
                    target_self_closing=self_closing,
                    create_target_after_path=create_path,
                    create_target_qualname=qualname,
                )
            )
    if total_units == 0:
        raise InvalidXliffError("XLIFF file contains no trans-unit elements")
    return ParsedFile(
        xliff_major=1,
        xliff_version="1.2",
        format_label=label,
        vendor=vendor,
        root_version=root_version or None,
        source_locale=source_locale,
        target_locale=target_locale,
        original=original,
        datatype=datatype,
        segments=parsed_segments,
        unit_count=total_units,
        locked_unit_count=locked_units,
        editable_unit_count=editable_units,
    )


def _safe_id(value: str) -> str:
    """IDs appear in errors; keep them short and never include text."""
    cleaned = "".join(ch for ch in str(value) if ch.isalnum() or ch in "-_:.")[:80]
    return cleaned or "?"


def _merge_status(*values: Optional[str]) -> Optional[str]:
    for value in values:
        if value:
            return value
    return None


def _sdl_seg_statuses(unit: ElementNode) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for child in unit.element_children:
        if child.local != "seg-defs":
            continue
        for seg in child.element_children:
            if seg.local == "seg":
                seg_id = seg.attr("id")
                conf = seg.attr("conf")
                if seg_id and conf:
                    out[seg_id] = conf
    return out


# ---------------------------------------------------------------------------
# XLIFF 2.0 / 2.1


def _iter_xliff2_units(file_node: ElementNode) -> Iterator[ElementNode]:
    stack: List[ElementNode] = [c for c in reversed(file_node.element_children)]
    while stack:
        node = stack.pop()
        if node.local == "unit":
            yield node
            continue
        if node.local == "group":
            stack.extend(reversed(node.element_children))


def _parse_xliff2(tree: XmlTree, root: ElementNode, root_version: str) -> ParsedFile:
    version = root_version.strip()
    if version not in ("2.0", "2.1"):
        raise UnsupportedXliffError(
            "Unsupported XLIFF 2.x version; expected 2.0 or 2.1"
        )
    files = _direct_children(root, "file")
    if not files:
        raise InvalidXliffError("XLIFF 2.x file has no <file> element")
    source_locale = root.attr("srcLang")
    target_locale = root.attr("trgLang")
    original = files[0].attr("original")
    datatype = files[0].attr("datatype")
    parsed_segments: List[ParsedSegment] = []
    unit_ordinal = 0
    locked_units = 0
    editable_units = 0
    total_units = 0
    for file_node in files:
        file_src = file_node.attr("srcLang") or source_locale
        file_tgt = file_node.attr("trgLang") or target_locale
        for unit in _iter_xliff2_units(file_node):
            total_units += 1
            unit_ordinal += 1
            locked = _translate_no(unit) or _is_locked(unit)
            if locked:
                locked_units += 1
            else:
                editable_units += 1
            unit_id = unit.attr("id")
            if not unit_id:
                raise InvalidXliffError("A <unit> element is missing its id attribute")
            unit_state = unit.attr("state")
            seg_index = 0
            for segment in _direct_children(unit, "segment"):
                seg_index += 1
                source_node = _first_direct(segment, "source")
                target_node = _first_direct(segment, "target")
                if source_node is None:
                    raise InvalidXliffError(
                        "segment in unit %s has no <source> element"
                        % _safe_id(unit_id)
                    )
                seg_id = segment.attr("id") or str(seg_index)
                source_tokens = tokenize_inner(tree, source_node, 2)
                if target_node is not None:
                    target_tokens = (
                        []
                        if target_node.self_closing
                        else tokenize_inner(tree, target_node, 2)
                    )
                    target_present = True
                    container_path = target_node.path
                    self_closing = target_node.self_closing
                    create_path = None
                else:
                    target_tokens = []
                    target_present = False
                    container_path = None
                    self_closing = False
                    create_path = None if locked else source_node.path
                qualname = _prefix_of(segment.raw_name) + "target"
                status = segment.attr("state") or unit_state
                parsed_segments.append(
                    ParsedSegment(
                        ordinal=len(parsed_segments) + 1,
                        unit_ordinal=unit_ordinal,
                        unit_id=unit_id,
                        segment_id=seg_id,
                        locked=locked,
                        editable=not locked,
                        vendor_status=status,
                        source_locale=file_src,
                        target_locale=file_tgt,
                        source_tokens=source_tokens,
                        target_tokens=target_tokens,
                        target_present=target_present,
                        target_container_path=container_path,
                        target_self_closing=self_closing,
                        create_target_after_path=create_path,
                        create_target_qualname=qualname,
                    )
                )
    if total_units == 0:
        raise InvalidXliffError("XLIFF 2.x file contains no unit elements")
    return ParsedFile(
        xliff_major=2,
        xliff_version=version,
        format_label="XLIFF %s" % version,
        vendor="standard",
        root_version=root_version or None,
        source_locale=source_locale,
        target_locale=target_locale,
        original=original,
        datatype=datatype,
        segments=parsed_segments,
        unit_count=total_units,
        locked_unit_count=locked_units,
        editable_unit_count=editable_units,
    )
