"""Search normalization used only for queries and in-memory matching.

Stored source/target text is never modified.  Normalization removes Arabic
diacritics/tatweel and unifies common alef/ya/ta-marbuta variants so a query
without diacritics can find text written with them.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional

_ARABIC_DIACRITICS_RE = re.compile(
    "[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]"
)
_ALEF_VARIANTS = str.maketrans(
    {
        "\u0622": "\u0627",  # آ -> ا
        "\u0623": "\u0627",  # أ -> ا
        "\u0625": "\u0627",  # إ -> ا
        "\u0671": "\u0627",  # ٱ -> ا
        "\u0649": "\u064a",  # ى -> ي
        "\u0626": "\u064a",  # ئ -> ي
        "\u0624": "\u0648",  # ؤ -> و
        "\u0629": "\u0647",  # ة -> ه
    }
)


def normalize_search(text: Optional[str]) -> str:
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text)
    value = _ARABIC_DIACRITICS_RE.sub("", value)
    value = value.translate(_ALEF_VARIANTS)
    value = value.casefold()
    value = re.sub(r"\s+", " ", value)
    return value.strip()
