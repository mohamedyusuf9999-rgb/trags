"""Deterministic QA engine.

Every rule is local, explainable and reproducible.  Issues never include the
segment source/target text in messages, and logs/audit entries never include
either; structured details may include placeholder names, counts, or glossary
entries for the local QA panel and reports.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..textmatch import find_forbidden_term, find_target_term, source_term_matches
from ..xliff.tokens import Token, tokens_to_text
from .icu import IcuParseError, compare_icu, has_typed_icu, parse_icu

# ---------------------------------------------------------------------------
# Rule catalog


RULE_CATALOG: Dict[str, Dict[str, str]] = {
    "empty_target": {
        "title": "Empty target",
        "description": "A source segment with text has no target text.",
        "severity": "error",
        "category": "Completeness",
    },
    "untranslated_same_as_source": {
        "title": "Target equals source",
        "description": "Target text is identical to source text.",
        "severity": "error",
        "category": "Completeness",
    },
    "target_script": {
        "title": "Target script",
        "description": "Arabic target contains Latin text but no Arabic-script letters.",
        "severity": "warning",
        "category": "Language",
    },
    "tag_mismatch": {
        "title": "Inline tag mismatch",
        "description": "Inline code tags are missing, duplicated or differ from the source (their position in the target may change).",
        "severity": "error",
        "category": "Markup",
    },
    "placeholder_mismatch": {
        "title": "Placeholder mismatch",
        "description": "Printf, brace or ${...} placeholders differ from the source.",
        "severity": "error",
        "category": "Placeholders",
    },
    "icu_mismatch": {
        "title": "ICU MessageFormat mismatch",
        "description": "ICU variables, types, selectors or plural categories differ or are invalid.",
        "severity": "error",
        "category": "ICU",
    },
    "icu_source_invalid": {
        "title": "Source ICU not validated",
        "description": "The ICU MessageFormat in the source could not be parsed by the QA parser.",
        "severity": "warning",
        "category": "ICU",
    },
    "number_mismatch": {
        "title": "Number mismatch",
        "description": "Numbers in the target do not match the numbers in the source.",
        "severity": "error",
        "category": "Numbers",
    },
    "numeral_style": {
        "title": "Numeral style",
        "description": "Arabic target uses Western digits while the project profile requests Arabic-Indic numerals.",
        "severity": "warning",
        "category": "Numbers",
    },
    "url_email_mismatch": {
        "title": "URL / e-mail mismatch",
        "description": "URLs or e-mail addresses in the target do not match the source.",
        "severity": "error",
        "category": "Protected content",
    },
    "terminal_punctuation": {
        "title": "Sentence punctuation",
        "description": "Sentence-ending punctuation differs from the source or uses the non-Arabic form.",
        "severity": "warning",
        "category": "Punctuation",
    },
    "arabic_punctuation": {
        "title": "Arabic punctuation",
        "description": "Arabic target contains ASCII question marks, semicolons or commas in prose.",
        "severity": "warning",
        "category": "Punctuation",
    },
    "bidi_controls": {
        "title": "Bidirectional control characters",
        "description": "Target contains explicit bidi control characters while they are disabled for the project.",
        "severity": "error",
        "category": "Directionality",
    },
    "length_ratio": {
        "title": "Length ratio",
        "description": "Target length is outside the configured source/target ratio thresholds.",
        "severity": "warning",
        "category": "Length",
    },
    "term_missing": {
        "title": "Approved term missing",
        "description": "The source uses an approved term-base term whose required target term is absent from the target.",
        "severity": "error",
        "category": "Terminology",
    },
    "term_forbidden": {
        "title": "Forbidden term used",
        "description": "The target contains a term marked as forbidden in the applicable term base.",
        "severity": "error",
        "category": "Terminology",
    },
    "inconsistency": {
        "title": "Inconsistent translation",
        "description": "Identical source text is translated differently in this document.",
        "severity": "warning",
        "category": "Consistency",
    },
}

RULE_ORDER = list(RULE_CATALOG.keys())


# ---------------------------------------------------------------------------
# Data structures


@dataclass
class QaSegment:
    db_id: int
    ordinal: int
    unit_id: str
    segment_id: str
    segment_key: str
    editable: bool
    locked: bool
    status: str
    source_locale: Optional[str]
    target_locale: Optional[str]
    source_tokens: List[Token]
    target_tokens: List[Token]
    source_text: str
    target_text: str


@dataclass
class QaIssue:
    segment_db_id: int
    ordinal: int
    unit_id: str
    segment_id: str
    rule_id: str
    severity: str
    message: str
    details: Dict[str, Any]
    fingerprint: str
    dismissed: bool = False
    dismiss_reason: Optional[str] = None
    dismissed_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        meta = RULE_CATALOG.get(self.rule_id, {})
        return {
            "segment_db_id": self.segment_db_id,
            "ordinal": self.ordinal,
            "unit_id": self.unit_id,
            "segment_id": self.segment_id,
            "rule_id": self.rule_id,
            "rule_title": meta.get("title", self.rule_id),
            "category": meta.get("category", ""),
            "severity": self.severity,
            "message": self.message,
            "details": self.details,
            "fingerprint": self.fingerprint,
            "dismissed": self.dismissed,
            "dismiss_reason": self.dismiss_reason,
            "dismissed_at": self.dismissed_at,
        }


@dataclass
class QaResult:
    issues: List[QaIssue] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Extraction helpers

_URL_RE = re.compile(r"(?:https?://|ftp://|www\.)[^\s<>\"'`]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PRINTF_RE = re.compile(
    r"%(?:\d+\$)?(?:\([^)]+\))?[-+#0']*(?:\d+)?(?:\.\d+)?[diouxXeEfFgGcspaA@]"
)
_BRACE_RE = re.compile(r"\$\{[^{}\n]+\}|\{\{[^{}\n]+\}\}|\{[^{}\n]+\}")
_ANY_BRACE_RE = re.compile(r"\{[^{}\n]*\}")
_URL_TRAIL = ".,;:!?)]}»”’،؛؟"
BIDI_CONTROLS = {
    0x061C,
    0x200E,
    0x200F,
    0x202A,
    0x202B,
    0x202C,
    0x202D,
    0x202E,
    0x2066,
    0x2067,
    0x2068,
    0x2069,
}
_ASCII_DIGITS_RE = re.compile(r"[0-9]")
_DIGIT_TRANSLATION = {ord(ch): ord("0") + i for i, ch in enumerate("٠١٢٣٤٥٦٧٨٩")}
_DIGIT_TRANSLATION.update({ord(ch): ord("0") + i for i, ch in enumerate("۰۱۲۳۴۵۶۷۸۹")})

_TERMINAL_ALLOWED = {
    "?": {"?", "؟"},
    "؟": {"؟", "?"},
    "!": {"!"},
    ".": {".", "۔"},
    "۔": {"۔", "."},
    ":": {":", "："},
    ";": {";", "؛"},
    "؛": {"؛", ";"},
}
_CLOSING_TRAILERS = "\"'”’»)]}"


def _mask_patterns(text: str, replacements: List[Tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in replacements:
        for i in range(max(0, start), min(len(chars), end)):
            chars[i] = " "
    return "".join(chars)


def _balanced_brace_spans(text: str) -> List[Tuple[int, int]]:
    spans: List[Tuple[int, int]] = []
    stack: List[int] = []
    for i, ch in enumerate(text):
        if ch == "{":
            stack.append(i)
        elif ch == "}" and stack:
            start = stack.pop()
            if not stack:
                spans.append((start, i + 1))
    return spans


def _mask_protected(text: str, include_braces: bool = True) -> str:
    spans: List[Tuple[int, int]] = []
    for regex in (_URL_RE, _EMAIL_RE, _PRINTF_RE):
        for match in regex.finditer(text):
            spans.append((match.start(), match.end()))
    if include_braces:
        spans.extend(_balanced_brace_spans(text))
    return _mask_patterns(text, spans)


def _extract_urls_emails(text: str) -> Tuple[Counter, Counter]:
    urls: Counter = Counter()
    emails: Counter = Counter()
    for match in _URL_RE.finditer(text):
        raw = match.group(0).rstrip(_URL_TRAIL)
        if raw:
            urls[raw] += 1
    for match in _EMAIL_RE.finditer(text):
        raw = match.group(0).rstrip(_URL_TRAIL)
        if raw:
            emails[raw] += 1
    return urls, emails


def _extract_placeholders(text: str) -> Counter:
    counter: Counter = Counter()
    masked = _URL_RE.sub(lambda m: " " * len(m.group(0)), text)
    masked = _EMAIL_RE.sub(lambda m: " " * len(m.group(0)), masked)
    for match in _PRINTF_RE.finditer(masked):
        token = match.group(0)
        if token != "%%":
            counter[token] += 1
    if not has_typed_icu(text):
        for match in _BRACE_RE.finditer(text):
            counter[match.group(0)] += 1
    else:
        # printf and ${...} placeholders still apply inside ICU messages.
        for match in re.finditer(r"\$\{[^{}\n]+\}", text):
            counter[match.group(0)] += 1
    return counter


def _extract_numbers(text: str) -> Counter:
    masked = _mask_protected(text, include_braces=True)
    for regex in (_URL_RE, _EMAIL_RE):
        masked = regex.sub(lambda m: " " * len(m.group(0)), masked)
    for ch, repl in _DIGIT_TRANSLATION.items():
        masked = masked.replace(chr(ch), chr(repl))
    masked = masked.replace("٫", ".").replace("٬", ",")
    counter: Counter = Counter()
    for match in re.finditer(r"\d+(?:[.,]\d+)*", masked):
        token = match.group(0)
        if "," in token:
            if re.match(r"^\d{1,3}(?:,\d{3})+$", token):
                token = token.replace(",", "")
            else:
                token = token.replace(",", ".")
        counter[token] += 1
    return counter


def _has_letters(text: str) -> bool:
    return any(ch.isalpha() for ch in text)


def _is_arabic_letter(ch: str) -> bool:
    cp = ord(ch)
    if not ch.isalpha():
        return False
    if (
        0x0600 <= cp <= 0x06FF
        or 0x0750 <= cp <= 0x077F
        or 0x08A0 <= cp <= 0x08FF
        or 0xFB50 <= cp <= 0xFDFF
        or 0xFE70 <= cp <= 0xFEFF
    ):
        return True
    try:
        return unicodedata.name(ch).startswith("ARABIC ")
    except ValueError:
        return False


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _terminal_char(text: str) -> Optional[str]:
    s = text.rstrip()
    while s and s[-1] in _CLOSING_TRAILERS:
        s = s[:-1].rstrip()
    if not s:
        return None
    return s[-1]


def _code_tokens(tokens: Iterable[Token]) -> List[Token]:
    return [t for t in tokens if t.get("kind") == "tag" and t.get("code")]


def _code_raw_signature(tokens: Iterable[Token]) -> List[str]:
    return [str(t.get("raw", "")) for t in tokens if t.get("kind") == "tag" and t.get("code")]


def _tag_name_counts(tokens: Iterable[Token]) -> Dict[str, int]:
    counts: Counter = Counter()
    for token in tokens:
        if token.get("kind") == "tag" and token.get("code"):
            counts["%s:%s" % (token.get("name", "?"), token.get("role", "?"))] += 1
    return dict(sorted(counts.items()))


def _fingerprint(rule_id: str, segment: QaSegment) -> str:
    raw_sig = [str(t.get("raw", "")) for t in segment.target_tokens if t.get("kind") == "tag"]
    payload = rule_id + "\x1f" + segment.target_text + "\x1f" + json.dumps(raw_sig, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Individual rules


def _rule_empty_target(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    if seg.source_text.strip() and not seg.target_text.strip():
        return [("empty_target", "Target is empty while the source contains text.", {})]
    return []


def _rule_same_as_source(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    src = seg.source_text.strip()
    tgt = seg.target_text.strip()
    if src and tgt and _has_letters(src) and _collapse_ws(src) == _collapse_ws(tgt):
        return [("untranslated_same_as_source", "Target text is identical to the source text.", {})]
    return []


def _rule_target_script(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    if not ctx["target_is_arabic"]:
        return []
    src_mask = _mask_protected(seg.source_text)
    tgt_mask = _mask_protected(seg.target_text)
    if not _has_letters(src_mask) or not _has_letters(tgt_mask):
        return []
    arabic = sum(1 for ch in tgt_mask if _is_arabic_letter(ch))
    latin = sum(1 for ch in tgt_mask if ch.isalpha() and ord(ch) < 128)
    if arabic == 0 and latin > 0:
        return [
            (
                "target_script",
                "Arabic target contains Latin letters but no Arabic-script letters.",
                {"latin_letters": latin},
            )
        ]
    return []


def _rule_tag_mismatch(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    src_sig = _code_raw_signature(seg.source_tokens)
    tgt_sig = _code_raw_signature(seg.target_tokens)
    # Tag position may legitimately change in the target (word order, grammar),
    # so compare occurrence counts per exact tag markup instead of sequence.
    # Missing, extra or duplicated tags are still mismatches, and container
    # nesting is enforced when an edit is saved.
    if Counter(src_sig) == Counter(tgt_sig):
        return []
    details = {
        "source_code_tags": len(src_sig),
        "target_code_tags": len(tgt_sig),
        "source_tags": _tag_name_counts(seg.source_tokens),
        "target_tags": _tag_name_counts(seg.target_tokens),
    }
    return [
        (
            "tag_mismatch",
            "Inline code tags do not match the source (source: %d, target: %d)."
            % (len(src_sig), len(tgt_sig)),
            details,
        )
    ]


def _rule_placeholder(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    src = _extract_placeholders(seg.source_text)
    tgt = _extract_placeholders(seg.target_text)
    if src == tgt:
        return []
    missing = src - tgt
    extra = tgt - src
    details: Dict[str, Any] = {}
    if missing:
        details["missing"] = [{"token": k, "count": v} for k, v in sorted(missing.items())]
    if extra:
        details["extra"] = [{"token": k, "count": v} for k, v in sorted(extra.items())]
    return [
        (
            "placeholder_mismatch",
            "Placeholders differ from the source (%d missing, %d extra)."
            % (sum(missing.values()), sum(extra.values())),
            details,
        )
    ]


def _rule_icu(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    if not ctx["icu_enabled"]:
        return []
    src_text = seg.source_text
    tgt_text = seg.target_text
    src_typed = has_typed_icu(src_text)
    tgt_typed = has_typed_icu(tgt_text)
    if not (src_typed or tgt_typed):
        return []
    src_valid = True
    try:
        parse_icu(src_text)
    except IcuParseError:
        src_valid = False
    if not src_valid:
        return [
            (
                "icu_source_invalid",
                "ICU MessageFormat in the source could not be parsed; ICU structure was not compared.",
                {},
            )
        ]
    try:
        parse_icu(tgt_text)
    except IcuParseError:
        return [
            (
                "icu_mismatch",
                "ICU MessageFormat in the target is invalid.",
                {"syntax_error": "target"},
            )
        ]
    require_arabic = ctx["target_is_arabic"] and ctx["require_arabic_plural_categories"]
    try:
        details = compare_icu(src_text, tgt_text, require_arabic)
    except IcuParseError:
        return [
            (
                "icu_mismatch",
                "ICU MessageFormat in the target is invalid.",
                {"syntax_error": "target"},
            )
        ]
    if not details:
        return []
    return [("icu_mismatch", "ICU MessageFormat structure differs from the source.", details)]


def _rule_numbers(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    issues: List[Tuple[str, str, Dict[str, Any]]] = []
    src = _extract_numbers(seg.source_text)
    tgt = _extract_numbers(seg.target_text)
    if src != tgt:
        missing = src - tgt
        extra = tgt - src
        details: Dict[str, Any] = {}
        if missing:
            details["missing"] = [{"value": k, "count": v} for k, v in sorted(missing.items())]
        if extra:
            details["extra"] = [{"value": k, "count": v} for k, v in sorted(extra.items())]
        issues.append(
            (
                "number_mismatch",
                "Numbers differ from the source (%d missing, %d extra)."
                % (sum(missing.values()), sum(extra.values())),
                details,
            )
        )
    if (
        ctx["target_is_arabic"]
        and ctx["profile"].get("numerals", "arabic-indic") == "arabic-indic"
    ):
        masked = _mask_protected(seg.target_text, include_braces=True)
        ascii_count = len(_ASCII_DIGITS_RE.findall(masked))
        if ascii_count:
            issues.append(
                (
                    "numeral_style",
                    "Target uses Western digits although the profile requests Arabic-Indic numerals.",
                    {"western_digit_count": ascii_count},
                )
            )
    return issues


def _rule_urls_emails(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    src_urls, src_emails = _extract_urls_emails(seg.source_text)
    tgt_urls, tgt_emails = _extract_urls_emails(seg.target_text)
    if src_urls == tgt_urls and src_emails == tgt_emails:
        return []
    missing = (src_urls - tgt_urls) + (src_emails - tgt_emails)
    extra = (tgt_urls - src_urls) + (tgt_emails - src_emails)
    return [
        (
            "url_email_mismatch",
            "URLs or e-mail addresses differ from the source (%d missing, %d extra)."
            % (sum(missing.values()), sum(extra.values())),
            {
                "missing": sum(missing.values()),
                "extra": sum(extra.values()),
            },
        )
    ]


def _rule_terminal_punctuation(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    src_char = _terminal_char(seg.source_text)
    if src_char not in _TERMINAL_ALLOWED:
        return []
    tgt_text = seg.target_text.rstrip()
    if not tgt_text:
        return []
    if src_char == "…":
        if tgt_text.endswith("…") or tgt_text.endswith("..."):
            return []
        return [
            (
                "terminal_punctuation",
                "Sentence-ending punctuation differs from the source.",
                {"source": "…"},
            )
        ]
    tgt_char = _terminal_char(seg.target_text)
    allowed = _TERMINAL_ALLOWED[src_char]
    if tgt_char in allowed:
        return []
    return [
        (
            "terminal_punctuation",
            "Sentence-ending punctuation differs from the source.",
            {"source": src_char, "target": tgt_char or ""},
        )
    ]


def _rule_arabic_punctuation(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    if not ctx["target_is_arabic"]:
        return []
    if ctx["profile"].get("punctuation", "arabic") != "arabic":
        return []
    masked = _mask_protected(seg.target_text, include_braces=True)
    # Mask numeric groups that contain ASCII commas (e.g. 1,000).
    masked = re.sub(r"(?<=\d),(?=\d)", " ", masked)
    counts = {
        "ascii_question": masked.count("?"),
        "ascii_semicolon": masked.count(";"),
        "ascii_comma": masked.count(","),
    }
    total = sum(counts.values())
    if not total:
        return []
    return [
        (
            "arabic_punctuation",
            "Arabic target contains ASCII punctuation (?, ; or ,) in prose.",
            counts,
        )
    ]


def _rule_bidi(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    if ctx["thresholds"].get("allow_bidi_controls", False):
        return []
    count = sum(1 for ch in seg.target_text if ord(ch) in BIDI_CONTROLS)
    if count:
        return [
            (
                "bidi_controls",
                "Target contains %d bidi control character(s), which are disabled for this project." % count,
                {"count": count},
            )
        ]
    return []


def _rule_length(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    src = seg.source_text.strip()
    tgt = seg.target_text.strip()
    if not src or not tgt or not _has_letters(src):
        return []
    thresholds = ctx["thresholds"]
    min_chars = int(thresholds.get("min_length_chars", 8))
    if len(src) < min_chars:
        return []
    ratio_min = float(thresholds.get("length_ratio_min", 0.15))
    ratio_max = float(thresholds.get("length_ratio_max", 2.5))
    ratio = len(tgt) / float(len(src))
    if ratio < ratio_min or ratio > ratio_max:
        return [
            (
                "length_ratio",
                "Target/source length ratio %.2f is outside the configured range (%.2f–%.2f)."
                % (ratio, ratio_min, ratio_max),
                {
                    "ratio": round(ratio, 3),
                    "source_chars": len(src),
                    "target_chars": len(tgt),
                },
            )
        ]
    return []


def _rule_terms(seg: QaSegment, ctx: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    """Deterministic term-base checks (approved-term usage, forbidden terms).

    Term entries are supplied by the service layer after project/client/domain
    scoping; this rule applies language-pair, approval and segment-content
    checks.  An empty target is reported by ``empty_target`` only.
    """
    entries = ctx.get("term_entries") or []
    if not entries or not seg.target_text.strip():
        return []
    source_locale = (seg.source_locale or ctx.get("project_source_locale") or "en").lower()
    target_locale = (seg.target_locale or ctx.get("project_target_locale") or "ar").lower()
    missing: List[Dict[str, Any]] = []
    forbidden: List[Dict[str, Any]] = []
    seen_missing: Set[Tuple[int, str, str]] = set()
    seen_forbidden: Set[Tuple[int, str, str]] = set()
    for entry in entries:
        if not entry.get("approved", True):
            continue
        if str(entry.get("source_locale", "en")).lower() != source_locale:
            continue
        if str(entry.get("target_locale", "ar")).lower() != target_locale:
            continue
        source_term = entry.get("source_term") or ""
        target_term = entry.get("target_term") or ""
        case_sensitive = bool(entry.get("case_sensitive", False))
        entry_id = int(entry.get("id", 0))
        if entry.get("forbidden"):
            if not target_term:
                continue
            matched = find_forbidden_term(seg.target_text, target_term, case_sensitive)
            if matched is not None:
                key = (entry_id, target_term, matched)
                if key not in seen_forbidden:
                    seen_forbidden.add(key)
                    forbidden.append(
                        {
                            "entry_id": entry_id,
                            "source_term": source_term,
                            "target_term": target_term,
                            "matched": matched,
                        }
                    )
            continue
        if not source_term or not target_term:
            continue
        if source_term_matches(seg.source_text, source_term, case_sensitive):
            if find_target_term(seg.target_text, target_term, case_sensitive) is None:
                key = (entry_id, source_term, target_term)
                if key not in seen_missing:
                    seen_missing.add(key)
                    missing.append(
                        {
                            "entry_id": entry_id,
                            "source_term": source_term,
                            "target_term": target_term,
                        }
                    )
    out: List[Tuple[str, str, Dict[str, Any]]] = []
    if missing:
        out.append(
            (
                "term_missing",
                "Approved terminology is missing from the target (%d term%s)."
                % (len(missing), "" if len(missing) == 1 else "s"),
                {"count": len(missing), "missing": missing},
            )
        )
    if forbidden:
        out.append(
            (
                "term_forbidden",
                "Target contains %d forbidden term%s."
                % (len(forbidden), "" if len(forbidden) == 1 else "s"),
                {"count": len(forbidden), "forbidden": forbidden},
            )
        )
    return out


SEGMENT_RULES = (
    _rule_empty_target,
    _rule_same_as_source,
    _rule_target_script,
    _rule_tag_mismatch,
    _rule_placeholder,
    _rule_icu,
    _rule_numbers,
    _rule_urls_emails,
    _rule_terminal_punctuation,
    _rule_arabic_punctuation,
    _rule_bidi,
    _rule_length,
    _rule_terms,
)


# ---------------------------------------------------------------------------
# Engine entry point


def run_qa(
    segments: Sequence[QaSegment],
    thresholds: Optional[Dict[str, Any]] = None,
    profile: Optional[Dict[str, Any]] = None,
    project_target_locale: Optional[str] = None,
    dismissals: Optional[Dict[Tuple[int, str, str], Dict[str, Any]]] = None,
    term_entries: Optional[Sequence[Dict[str, Any]]] = None,
    project_source_locale: Optional[str] = None,
) -> QaResult:
    thresholds = dict(thresholds or {})
    profile = dict(profile or {})
    dismissals = dismissals or {}
    issues: List[QaIssue] = []
    checked = 0
    skipped_locked = 0
    for seg in segments:
        if not seg.editable:
            skipped_locked += 1
            continue
        checked += 1
        target_locale = seg.target_locale or project_target_locale or "ar"
        ctx = {
            "thresholds": thresholds,
            "profile": profile,
            "target_is_arabic": str(target_locale).lower().startswith("ar"),
            "icu_enabled": bool(thresholds.get("icu_enabled", True)),
            "require_arabic_plural_categories": bool(
                thresholds.get("require_arabic_plural_categories", True)
            ),
            "term_entries": term_entries or [],
            "project_source_locale": project_source_locale or "en",
            "project_target_locale": project_target_locale or "ar",
        }
        for rule_fn in SEGMENT_RULES:
            for rule_id, message, details in rule_fn(seg, ctx):
                fp = _fingerprint(rule_id, seg)
                dismissal = dismissals.get((seg.db_id, rule_id, fp))
                sev = RULE_CATALOG[rule_id]["severity"]
                issues.append(
                    QaIssue(
                        segment_db_id=seg.db_id,
                        ordinal=seg.ordinal,
                        unit_id=seg.unit_id,
                        segment_id=seg.segment_id,
                        rule_id=rule_id,
                        severity=sev,
                        message=message,
                        details=details,
                        fingerprint=fp,
                        dismissed=dismissal is not None,
                        dismiss_reason=(dismissal or {}).get("reason"),
                        dismissed_at=(dismissal or {}).get("dismissed_at"),
                    )
                )

    _check_inconsistency(segments, issues, thresholds, dismissals)

    issues.sort(key=lambda i: (i.ordinal, RULE_ORDER.index(i.rule_id) if i.rule_id in RULE_ORDER else 999, i.fingerprint))
    return QaResult(issues=issues, summary=summarize(issues, checked, skipped_locked))


def _check_inconsistency(
    segments: Sequence[QaSegment],
    issues: List[QaIssue],
    thresholds: Dict[str, Any],
    dismissals: Dict[Tuple[int, str, str], Dict[str, Any]],
) -> None:
    min_chars = int(thresholds.get("inconsistency_min_chars", 3))
    groups: Dict[str, List[QaSegment]] = defaultdict(list)
    for seg in segments:
        if not seg.editable:
            continue
        src = _collapse_ws(seg.source_text)
        if len(src) < min_chars or not _has_letters(src):
            continue
        groups[src].append(seg)
    for src, group in groups.items():
        if len(group) < 2:
            continue
        variants: Dict[str, List[QaSegment]] = defaultdict(list)
        for seg in group:
            tgt = _collapse_ws(seg.target_text)
            if tgt:
                variants[tgt].append(seg)
        if len(variants) < 2:
            continue
        for seg in group:
            if not _collapse_ws(seg.target_text):
                continue
            fp = _fingerprint("inconsistency", seg)
            dismissal = dismissals.get((seg.db_id, "inconsistency", fp))
            issues.append(
                QaIssue(
                    segment_db_id=seg.db_id,
                    ordinal=seg.ordinal,
                    unit_id=seg.unit_id,
                    segment_id=seg.segment_id,
                    rule_id="inconsistency",
                    severity=RULE_CATALOG["inconsistency"]["severity"],
                    message="Identical source text has %d different translations in this document."
                    % len(variants),
                    details={
                        "source_group_size": len(group),
                        "distinct_targets": len(variants),
                    },
                    fingerprint=fp,
                    dismissed=dismissal is not None,
                    dismiss_reason=(dismissal or {}).get("reason"),
                    dismissed_at=(dismissal or {}).get("dismissed_at"),
                )
            )


def summarize(
    issues: Sequence[QaIssue], checked_segments: int, skipped_locked_segments: int
) -> Dict[str, Any]:
    open_issues = [i for i in issues if not i.dismissed]
    by_severity = Counter(i.severity for i in open_issues)
    dismissed_by_severity = Counter(i.severity for i in issues if i.dismissed)
    by_rule: Dict[str, Dict[str, Any]] = {}
    for rule_id in RULE_ORDER:
        meta = RULE_CATALOG[rule_id]
        rule_issues = [i for i in issues if i.rule_id == rule_id]
        if not rule_issues:
            continue
        by_rule[rule_id] = {
            "title": meta["title"],
            "severity": meta["severity"],
            "category": meta["category"],
            "open": sum(1 for i in rule_issues if not i.dismissed),
            "dismissed": sum(1 for i in rule_issues if i.dismissed),
        }
    return {
        "checked_segments": checked_segments,
        "skipped_locked_segments": skipped_locked_segments,
        "total_issues": len(issues),
        "open_issues": len(open_issues),
        "dismissed_issues": len(issues) - len(open_issues),
        "open_errors": by_severity.get("error", 0),
        "open_warnings": by_severity.get("warning", 0),
        "open_info": by_severity.get("info", 0),
        "dismissed_errors": dismissed_by_severity.get("error", 0),
        "dismissed_warnings": dismissed_by_severity.get("warning", 0),
        "dismissed_info": dismissed_by_severity.get("info", 0),
        "by_rule": by_rule,
    }


def rule_catalog() -> List[Dict[str, str]]:
    return [dict(id=rule_id, **RULE_CATALOG[rule_id]) for rule_id in RULE_ORDER]
