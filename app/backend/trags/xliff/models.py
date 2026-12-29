"""Data structures returned by the lossless XLIFF parser."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .tokens import Token, tokens_to_text

Path = Tuple[int, ...]


@dataclass
class ParsedSegment:
    ordinal: int
    unit_ordinal: int
    unit_id: str
    segment_id: str
    locked: bool
    editable: bool
    vendor_status: Optional[str]
    source_locale: Optional[str]
    target_locale: Optional[str]
    source_tokens: List[Token]
    target_tokens: List[Token]
    target_present: bool
    target_container_path: Optional[Path]
    target_self_closing: bool = False
    create_target_after_path: Optional[Path] = None
    create_target_qualname: str = "target"

    @property
    def source_text(self) -> str:
        return tokens_to_text(self.source_tokens)

    @property
    def target_text(self) -> str:
        return tokens_to_text(self.target_tokens)

    @property
    def has_target_content(self) -> bool:
        for token in self.target_tokens:
            if token.get("kind") == "tag":
                return True
            text = token.get("text", "")
            if text.strip():
                return True
        return False

    @property
    def source_has_text(self) -> bool:
        return bool(self.source_text.strip())

    @property
    def imported_status(self) -> str:
        return "pre_translated" if self.has_target_content else "untranslated"

    def display_key(self) -> str:
        return "%s / %s" % (self.unit_id, self.segment_id)


@dataclass
class ParsedFile:
    xliff_major: int
    xliff_version: str
    format_label: str
    vendor: str
    root_version: Optional[str]
    source_locale: Optional[str]
    target_locale: Optional[str]
    original: Optional[str]
    datatype: Optional[str]
    segments: List[ParsedSegment] = field(default_factory=list)
    unit_count: int = 0
    locked_unit_count: int = 0
    editable_unit_count: int = 0


# Friendly labels used in the UI and reports.
FORMAT_LABELS = {
    ("standard", 1): "XLIFF 1.2",
    ("sdl", 1): "SDL XLIFF 1.2",
    ("memoq", 1): "memoQ XLIFF 1.2",
    ("memsource", 1): "Memsource XLIFF 1.2",
    ("standard", 2): "XLIFF 2.x",
}
