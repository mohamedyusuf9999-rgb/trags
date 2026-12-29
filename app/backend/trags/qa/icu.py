"""A small, deliberately strict ICU MessageFormat parser for QA.

It supports the subset commonly found in UI strings: text, simple arguments
``{name}``, and typed arguments for plural, selectordinal, select, number,
date and time, including nested messages.  It is not a formatter; it only
builds an AST so QA can compare variables/types/branches deterministically.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

TYPED_ARG_RE = re.compile(
    r"\{\s*[^\s{},]+\s*,\s*(plural|selectordinal|select|number|date|time)\s*,",
    re.IGNORECASE,
)
_TYPES = {"plural", "selectordinal", "select", "number", "date", "time"}
_AR_NAME_RE = re.compile(r"^[^\s{},]+$")


class IcuParseError(ValueError):
    pass


@dataclass
class ArgNode:
    name: str
    arg_type: Optional[str]  # None means simple {name}
    selectors: Dict[str, List[Any]] = field(default_factory=dict)
    style: Optional[str] = None
    ordinal_type: Optional[str] = None


def has_typed_icu(text: str) -> bool:
    return bool(TYPED_ARG_RE.search(text or ""))


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.length = len(text)

    def parse(self) -> List[Any]:
        nodes, pos = self._message(0, stop_at_brace=False, plural_context=False)
        if pos != self.length:
            raise IcuParseError("unexpected trailing input")
        return nodes

    def _message(
        self, pos: int, stop_at_brace: bool, plural_context: bool
    ) -> Tuple[List[Any], int]:
        nodes: List[Any] = []
        buf: List[str] = []
        text = self.text

        def flush():
            if buf:
                nodes.append("".join(buf))
                buf.clear()

        while pos < self.length:
            ch = text[pos]
            if ch == "'":
                if pos + 1 < self.length and text[pos + 1] == "'":
                    buf.append("'")
                    pos += 2
                    continue
                # Apostrophe quoting: '{', '}', '#', or start of quoted run.
                if pos + 1 < self.length and text[pos + 1] in "{}#":
                    pos += 1
                    quoted: List[str] = []
                    while pos < self.length:
                        if text[pos] == "'":
                            if pos + 1 < self.length and text[pos + 1] == "'":
                                quoted.append("'")
                                pos += 2
                                continue
                            pos += 1
                            break
                        quoted.append(text[pos])
                        pos += 1
                    buf.append("".join(quoted))
                    continue
                buf.append(ch)
                pos += 1
                continue
            if ch == "{":
                flush()
                node, pos = self._argument(pos + 1)
                nodes.append(node)
                continue
            if ch == "}":
                if not stop_at_brace:
                    raise IcuParseError("unmatched closing brace")
                flush()
                return nodes, pos + 1
            buf.append(ch)
            pos += 1
        if stop_at_brace:
            raise IcuParseError("unclosed argument branch")
        flush()
        return nodes, pos

    def _skip_ws(self, pos: int) -> int:
        while pos < self.length and self.text[pos].isspace():
            pos += 1
        return pos

    def _read_identifier(self, pos: int, stop_chars: str) -> Tuple[str, int]:
        start = pos
        while pos < self.length and self.text[pos] not in stop_chars:
            pos += 1
        return self.text[start:pos], pos

    def _argument(self, pos: int) -> Tuple[ArgNode, int]:
        text = self.text
        pos = self._skip_ws(pos)
        start = pos
        while pos < self.length and text[pos] not in ",}\t\r\n ":
            pos += 1
        name = text[start:pos]
        if not name or not _AR_NAME_RE.match(name):
            raise IcuParseError("missing argument name")
        pos = self._skip_ws(pos)
        if pos >= self.length:
            raise IcuParseError("unclosed argument")
        if text[pos] == "}":
            return ArgNode(name=name, arg_type=None), pos + 1
        if text[pos] != ",":
            raise IcuParseError("expected comma after argument name")
        pos = self._skip_ws(pos + 1)
        type_start = pos
        while pos < self.length and text[pos] not in ",}\t\r\n ":
            pos += 1
        arg_type = text[type_start:pos].lower()
        if arg_type not in _TYPES:
            raise IcuParseError("unknown ICU argument type")
        pos = self._skip_ws(pos)
        if arg_type in ("plural", "selectordinal", "select"):
            if pos >= self.length or text[pos] != ",":
                raise IcuParseError("expected comma before ICU branches")
            pos += 1
            selectors: Dict[str, List[Any]] = {}
            while True:
                pos = self._skip_ws(pos)
                if pos >= self.length:
                    raise IcuParseError("unclosed ICU branches")
                if text[pos] == "}":
                    pos += 1
                    break
                sel_start = pos
                while pos < self.length and text[pos] not in "{}":
                    if text[pos].isspace():
                        break
                    pos += 1
                selector = text[sel_start:pos].strip()
                if not selector:
                    raise IcuParseError("missing ICU selector")
                pos = self._skip_ws(pos)
                if pos >= self.length or text[pos] != "{":
                    raise IcuParseError("expected branch after ICU selector")
                branch, pos = self._message(
                    pos + 1,
                    stop_at_brace=True,
                    plural_context=arg_type in ("plural", "selectordinal"),
                )
                if selector in selectors:
                    raise IcuParseError("duplicate ICU selector")
                selectors[selector] = branch
            if not selectors:
                raise IcuParseError("ICU branches are empty")
            if "other" not in selectors:
                raise IcuParseError("ICU branches require an 'other' selector")
            return ArgNode(name=name, arg_type=arg_type, selectors=selectors), pos
        # number / date / time may carry a style until the closing brace.
        if pos >= self.length:
            raise IcuParseError("unclosed argument")
        if text[pos] == "}":
            return ArgNode(name=name, arg_type=arg_type), pos + 1
        if text[pos] != ",":
            raise IcuParseError("expected comma or closing brace")
        pos += 1
        style_start = pos
        depth = 0
        while pos < self.length:
            ch = text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                if depth == 0:
                    break
                depth -= 1
            pos += 1
        if pos >= self.length:
            raise IcuParseError("unclosed argument style")
        style = text[style_start:pos].strip()
        if not style or depth != 0:
            raise IcuParseError("invalid argument style")
        return ArgNode(name=name, arg_type=arg_type, style=style), pos + 1


def parse_icu(text: str) -> List[Any]:
    return _Parser(text).parse()


def _walk(nodes: List[Any], typed: Dict[str, Any], simple: set, problems: List[str]) -> None:
    for node in nodes:
        if isinstance(node, str):
            continue
        if node.arg_type is None:
            simple.add(node.name)
            continue
        typed[node.name] = node
        for branch in node.selectors.values():
            _walk(branch, typed, simple, problems)


def signature(text: str) -> Tuple[Dict[str, Any], set]:
    nodes = parse_icu(text)
    typed: Dict[str, Any] = {}
    simple: set = set()
    _walk(nodes, typed, simple, [])
    return typed, simple


def compare_icu(
    source: str,
    target: str,
    require_arabic_plural: bool,
) -> Optional[Dict[str, Any]]:
    """Compare ICU structure. Returns None when equal, else issue details."""
    src_typed, src_simple = signature(source)
    tgt_typed, tgt_simple = signature(target)
    details: Dict[str, Any] = {}

    def typed_shape(arg: ArgNode) -> Tuple[Any, ...]:
        return (arg.arg_type, arg.style)

    src_shapes = {k: typed_shape(v) for k, v in src_typed.items()}
    tgt_shapes = {k: typed_shape(v) for k, v in tgt_typed.items()}
    missing_vars = sorted(set(src_typed) - set(tgt_typed))
    extra_vars = sorted(set(tgt_typed) - set(src_typed))
    mismatched_types = sorted(
        k for k in set(src_typed) & set(tgt_typed) if src_shapes[k] != tgt_shapes[k]
    )
    missing_simple = sorted(src_simple - tgt_simple)
    extra_simple = sorted(tgt_simple - src_simple)
    if missing_vars:
        details["missing_variables"] = missing_vars
    if extra_vars:
        details["extra_variables"] = extra_vars
    if mismatched_types:
        details["type_mismatches"] = mismatched_types
    if missing_simple:
        details["missing_variables"] = sorted(set(details.get("missing_variables", [])) | set(missing_simple))
    if extra_simple:
        details["extra_variables"] = sorted(set(details.get("extra_variables", [])) | set(extra_simple))

    selector_problems: List[Dict[str, Any]] = []
    for name in sorted(set(src_typed) & set(tgt_typed)):
        src_arg = src_typed[name]
        tgt_arg = tgt_typed[name]
        if src_arg.arg_type != tgt_arg.arg_type:
            continue
        if src_arg.arg_type == "select":
            src_keys = set(src_arg.selectors)
            tgt_keys = set(tgt_arg.selectors)
            if src_keys != tgt_keys:
                selector_problems.append(
                    {
                        "variable": name,
                        "kind": "select_selectors",
                        "missing": sorted(src_keys - tgt_keys),
                        "extra": sorted(tgt_keys - src_keys),
                    }
                )
        elif src_arg.arg_type in ("plural", "selectordinal"):
            src_keys = set(src_arg.selectors)
            tgt_keys = set(tgt_arg.selectors)
            missing_exact = sorted(k for k in src_keys - tgt_keys if k.startswith("="))
            missing_other = sorted(
                k for k in src_keys - tgt_keys if not k.startswith("=")
            )
            problem: Dict[str, Any] = {"variable": name, "kind": "plural_selectors"}
            if require_arabic_plural:
                required = {"zero", "one", "two", "few", "many", "other"}
                missing_categories = sorted(required - tgt_keys)
                if missing_categories:
                    problem["missing_categories"] = missing_categories
            elif missing_other or missing_exact:
                problem["missing"] = sorted(set(missing_other) | set(missing_exact))
            if missing_exact and not require_arabic_plural:
                problem["missing_exact"] = missing_exact
            elif missing_exact and require_arabic_plural:
                problem["missing_exact"] = missing_exact
            if any(k in problem for k in ("missing_categories", "missing", "missing_exact")):
                selector_problems.append(problem)
            # recurse into nested branches of matching selectors
            for sel in set(src_arg.selectors) & set(tgt_arg.selectors):
                nested = _compare_nodes(
                    src_arg.selectors[sel],
                    tgt_arg.selectors[sel],
                    require_arabic_plural,
                )
                if nested:
                    selector_problems.append({"variable": name, "selector": sel, "nested": nested})
        if src_arg.arg_type in ("plural", "selectordinal") and require_arabic_plural:
            # Even if source had only 'other', Arabic needs all six categories.
            tgt_keys = set(tgt_arg.selectors)
            required = {"zero", "one", "two", "few", "many", "other"}
            missing_categories = sorted(required - tgt_keys)
            if missing_categories and not any(
                p.get("variable") == name and p.get("missing_categories") == missing_categories
                for p in selector_problems
            ):
                selector_problems.append(
                    {
                        "variable": name,
                        "kind": "plural_selectors",
                        "missing_categories": missing_categories,
                    }
                )
    if selector_problems:
        details["selectors"] = selector_problems
    return details or None


def _compare_nodes(src_nodes: List[Any], tgt_nodes: List[Any], require_arabic_plural: bool) -> Dict[str, Any]:
    # Flatten nested structures into temporary source strings is unnecessary;
    # reuse the same comparison on AST nodes via a lightweight re-render-free
    # walker.
    src_typed: Dict[str, ArgNode] = {}
    tgt_typed: Dict[str, ArgNode] = {}
    src_simple: set = set()
    tgt_simple: set = set()
    problems: List[str] = []
    _walk(src_nodes, src_typed, src_simple, problems)
    _walk(tgt_nodes, tgt_typed, tgt_simple, problems)
    details: Dict[str, Any] = {}
    if set(src_typed) != set(tgt_typed):
        details["missing_variables"] = sorted(set(src_typed) - set(tgt_typed))
        details["extra_variables"] = sorted(set(tgt_typed) - set(src_typed))
    mismatch = sorted(
        k for k in set(src_typed) & set(tgt_typed)
        if (src_typed[k].arg_type, src_typed[k].style) != (tgt_typed[k].arg_type, tgt_typed[k].style)
    )
    if mismatch:
        details["type_mismatches"] = mismatch
    if src_simple != tgt_simple:
        details["missing_variables"] = sorted(set(details.get("missing_variables", [])) | (src_simple - tgt_simple))
        details["extra_variables"] = sorted(set(details.get("extra_variables", [])) | (tgt_simple - src_simple))
    for name in sorted(set(src_typed) & set(tgt_typed)):
        s_arg, t_arg = src_typed[name], tgt_typed[name]
        if s_arg.arg_type == "select" and s_arg.arg_type == t_arg.arg_type:
            if set(s_arg.selectors) != set(t_arg.selectors):
                details.setdefault("selectors", []).append(
                    {
                        "variable": name,
                        "kind": "select_selectors",
                        "missing": sorted(set(s_arg.selectors) - set(t_arg.selectors)),
                        "extra": sorted(set(t_arg.selectors) - set(s_arg.selectors)),
                    }
                )
        if s_arg.arg_type in ("plural", "selectordinal") and s_arg.arg_type == t_arg.arg_type:
            missing_categories = []
            if require_arabic_plural:
                missing_categories = sorted(
                    {"zero", "one", "two", "few", "many", "other"} - set(t_arg.selectors)
                )
            if missing_categories:
                details.setdefault("selectors", []).append(
                    {"variable": name, "kind": "plural_selectors", "missing_categories": missing_categories}
                )
    return details
