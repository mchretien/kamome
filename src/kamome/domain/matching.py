"""Title similarity used to suggest a MangaDex match (the owner confirms)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from difflib import SequenceMatcher


def fold_title(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()
    # Keep letters of every script: dropping them would make "BLUE HARBOR 学園"
    # (another title) look exactly like "BLUE HARBOR".
    return re.sub(r"[\W_]+", " ", plain).strip()


def similarity(a: str, b: str) -> float:
    fa, fb = fold_title(a), fold_title(b)
    if not fa or not fb:
        return 0.0
    if fa == fb:
        return 1.0
    return SequenceMatcher(None, fa, fb).ratio()


def best_similarity(title: str, candidates: Iterable[str]) -> float:
    return max((similarity(title, c) for c in candidates), default=0.0)
