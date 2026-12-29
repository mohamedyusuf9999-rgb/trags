"""Deterministic text matching helpers (no models, no network).

Used by translation-memory lookup, term QA and RAG retrieval.  Normalization
is applied only to copies used for matching; stored text is never modified.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .config import MAX_LOCALE_SCOPE_CHARS
from .search import normalize_search

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_WS_RE = re.compile(r"\s+")

# English inflectional suffixes tolerated on the last word of a source term.
_EN_SUFFIXES = ("s", "es", "ed", "d", "ing")
# Arabic suffix variants appended to a target term stem.
_AR_SUFFIXES = ("ات", "ين", "ون", "ان", "تين", "تان", "ها", "هم", "كم", "نا", "ه", "ة")


def collapse_ws(text: str) -> str:
    return _WS_RE.sub(" ", (text or "").strip())


def normalize_match_text(text: Optional[str]) -> str:
    """Normalize text for exact/fuzzy comparison only."""
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text).lower()
    value = normalize_search(value)
    value = value.replace("\u0640", "")
    return collapse_ws(value)


def tokenize(text: Optional[str], lower: bool = True) -> List[str]:
    if not text:
        return []
    value = unicodedata.normalize("NFKC", text)
    if lower:
        value = value.lower()
    value = normalize_search(value)
    return _TOKEN_RE.findall(value)


def _has_arabic(text: str) -> bool:
    for ch in text:
        cp = ord(ch)
        if 0x0600 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F or 0x08A0 <= cp <= 0x08FF:
            return True
    return False


def _has_latin(text: str) -> bool:
    return any(("a" <= ch.lower() <= "z") for ch in text)


def _latin_token_match(token: str, term_token: str) -> bool:
    if token == term_token:
        return True
    if len(term_token) < 3 or not token.startswith(term_token):
        # e.g. "manage" -> "managing"/"managed"/"manages": drop a silent
        # final 'e' before a vowel suffix.
        if term_token.endswith("e") and len(term_token) >= 4 and token.startswith(term_token[:-1]):
            if token[len(term_token) - 1 :] in ("ing", "ed", "es"):
                return True
        return False
    rest = token[len(term_token) :]
    if rest in _EN_SUFFIXES:
        return True
    return False


def source_term_matches(
    source_text: str, source_term: str, case_sensitive: bool = False
) -> bool:
    """Return True when the source segment mentions the term (with simple inflection)."""
    if not source_text or not source_term:
        return False
    if _has_arabic(source_term) and not _has_latin(source_term):
        needle = normalize_match_text(source_term)
        return bool(needle) and needle in normalize_match_text(source_text)
    term_tokens = tokenize(source_term, lower=not case_sensitive)
    if not term_tokens:
        return False
    text_tokens = tokenize(source_text, lower=not case_sensitive)
    if not text_tokens:
        return False
    n = len(term_tokens)
    for i in range(0, len(text_tokens) - n + 1):
        ok = True
        for j in range(n):
            tok = text_tokens[i + j]
            term_tok = term_tokens[j]
            if j == n - 1:
                matched = _latin_token_match(tok, term_tok) if _has_latin(term_tok) else tok == term_tok
            else:
                matched = tok == term_tok
            if not matched:
                ok = False
                break
        if ok:
            return True
    return False


def target_term_variants(term: str, case_sensitive: bool = False) -> List[str]:
    """Deterministic surface variants accepted for an Arabic/English target term."""
    if not term:
        return []
    base = normalize_match_text(term) if not case_sensitive else collapse_ws(unicodedata.normalize("NFKC", term))
    if not base:
        return []
    variants: List[str] = []

    def add(value: str) -> None:
        value = collapse_ws(value)
        if value and value not in variants:
            variants.append(value)

    roots = [base]
    if _has_arabic(base) and base.startswith("ال") and len(base) > 3:
        roots.append(base[2:])
    for root in list(roots):
        add(root)
        if _has_arabic(root):
            if not root.startswith("ال"):
                add("ال" + root)
            stem = root[:-1] if root.endswith(("ة", "ه")) and len(root) > 2 else root
            for suffix in _AR_SUFFIXES:
                candidate = stem + suffix
                add(candidate)
                if not candidate.startswith("ال"):
                    add("ال" + candidate)
        else:
            # English target terms: plural / simple inflection.
            for suffix in ("s", "es", "ed", "ing"):
                add(root + suffix)
    return variants


def _contains_with_boundary(haystack: str, needle: str, latin: bool) -> bool:
    if not needle:
        return False
    if not latin:
        return needle in haystack
    pattern = r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])"
    return re.search(pattern, haystack) is not None


def find_target_term(target_text: str, term: str, case_sensitive: bool = False) -> Optional[str]:
    """Return the matched target-term variant found in target_text, or None."""
    if not target_text or not term:
        return None
    if case_sensitive:
        haystack = collapse_ws(unicodedata.normalize("NFKC", target_text))
    else:
        haystack = normalize_match_text(target_text)
    for variant in target_term_variants(term, case_sensitive=case_sensitive):
        if _contains_with_boundary(haystack, variant, _has_latin(variant)):
            return variant
    return None


def find_forbidden_term(target_text: str, forbidden_term: str, case_sensitive: bool = False) -> Optional[str]:
    """Forbidden terms match the same surface variants as approved terms."""
    return find_target_term(target_text, forbidden_term, case_sensitive=case_sensitive)


# ---------------------------------------------------------------------------
# Translation-memory similarity


def fuzzy_similarity(query_norm: str, candidate_norm: str) -> float:
    """Combined sequence + token similarity in [0, 1] (deterministic)."""
    if not query_norm or not candidate_norm:
        return 0.0
    if query_norm == candidate_norm:
        return 1.0
    seq = difflib.SequenceMatcher(None, query_norm, candidate_norm).ratio()
    q_tokens = set(tokenize(query_norm))
    c_tokens = set(tokenize(candidate_norm))
    if q_tokens or c_tokens:
        union = q_tokens | c_tokens
        jaccard = len(q_tokens & c_tokens) / float(len(union)) if union else 0.0
    else:
        jaccard = 0.0
    return round(0.6 * seq + 0.4 * jaccard, 4)


def lexical_overlap(query_text: str, document_text: str) -> float:
    """Fraction of distinct query tokens present in the document (0..1)."""
    q_tokens = set(tokenize(query_text))
    if not q_tokens:
        return 0.0
    d_tokens = set(tokenize(document_text))
    if not d_tokens:
        return 0.0
    return round(len(q_tokens & d_tokens) / float(len(q_tokens)), 4)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / ((na ** 0.5) * (nb ** 0.5))


def scope_matches(
    entry_client: str,
    entry_domain: str,
    entry_project_id: Optional[int],
    project_id: Optional[int],
    client: str,
    domain: str,
) -> bool:
    """Scoping rule: project NULL = shared; empty client/domain = wildcard."""
    if entry_project_id is not None and entry_project_id != project_id:
        return False
    if entry_client and entry_client != (client or ""):
        return False
    if entry_domain and entry_domain != (domain or ""):
        return False
    return True


def apply_clean(value: Optional[str], max_len: int = MAX_LOCALE_SCOPE_CHARS) -> str:
    """Trim a scope-like string field (client/domain) and cap its length."""
    if value is None:
        return ""
    return str(value).strip()[:max_len]
