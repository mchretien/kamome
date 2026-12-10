"""Deterministic parser for the free-text search bar (FR + EN, no AI).

    "blue harbor"                     -> title only
    "blue harbor t3"                  -> volume 3
    "blue harbor tome 1-3"            -> volumes 1..3
    "blue harbor tomes 1,4,7"         -> volumes 1, 4, 7
    "blue harbor ch 1170"             -> chapter 1170
    "chapitre 1170-1172"              -> chapters 1170..1172, no title
    "vol 12"                          -> volume 12, no title
    "iron lantern dernier chapitre"   -> latest chapter

Numbers are only understood after a keyword (tome, vol, t, ch, chapitre...),
so titles containing numbers ("Kaiju No. 8", "Mob Psycho 100") are kept intact.
A comma separates list items; decimals use a dot (chapter 1043.5).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

MAX_TITLE = 200


@dataclass(frozen=True, slots=True)
class NumberRange:
    start: Decimal
    end: Decimal

    def __contains__(self, value: object) -> bool:
        return isinstance(value, Decimal) and self.start <= value <= self.end

    def __str__(self) -> str:
        return str(self.start) if self.start == self.end else f"{self.start}-{self.end}"


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    title: str
    volumes: tuple[NumberRange, ...] = ()
    chapters: tuple[NumberRange, ...] = ()
    latest_chapter: bool = False

    @property
    def kind(self) -> str | None:
        """'volume', 'chapter' or None (title only). Volumes win if both appear."""
        if self.volumes:
            return "volume"
        if self.chapters or self.latest_chapter:
            return "chapter"
        return None

    def wants_volume(self, number: Decimal) -> bool:
        return any(number in r for r in self.volumes)

    def wants_chapter(self, number: Decimal) -> bool:
        return any(number in r for r in self.chapters)


_NUM = r"\d+(?:\.\d+)?"
_RANGE_SEP = r"\s*(?:-|\u2013|\u2014|\.\.|~|\ba\b|\bau\b|\bto\b|\bthrough\b)\s*"
_LIST_SEP = r"\s*(?:,|;|&|\+|/|\bet\b|\band\b)\s*"
_ITEM = rf"{_NUM}(?:{_RANGE_SEP}{_NUM})?"
_LIST = rf"(?:(?:de|from)\s+)?{_ITEM}(?:{_LIST_SEP}{_ITEM})*"
_NUMBER_SIGN = r"(?:n[o°]\.?\s*|#\s*)?"
_VOLUME_KW = r"tomes?|volumes?|vols?\.?|t\.?|v\.?"
_CHAPTER_KW = r"chapitres?|chapters?|chaps?\.?|ch\.?|c\.?"

_CLAUSE = re.compile(
    rf"(?<![a-z0-9])(?:(?P<vol>{_VOLUME_KW})|(?P<ch>{_CHAPTER_KW}))\s*{_NUMBER_SIGN}"
    rf"(?P<list>{_LIST})(?![a-z0-9]|\.\d)"
)
_LATEST = re.compile(
    r"(?<![a-z0-9])(?:(?:dernier|nouveau)s?\s+(?:chapitres?|chap|ch)"
    r"|(?:chapitres?|chap|ch)\s+(?:le\s+plus\s+recent|recent)"
    r"|(?:latest|last|newest|new)\s+(?:chapters?|chap|ch))(?![a-z0-9])"
)
_ITEM_RE = re.compile(rf"(?P<a>{_NUM})(?:{_RANGE_SEP}(?P<b>{_NUM}))?")
# "tome 3 de blue harbor", "chapter 5 of iron lantern": the connector belongs to the clause.
_CONNECTOR = re.compile(r"\s+(?:de|du|des|d'|of)(?=\s)")
_EDGE_PUNCT = " \t-\u2013\u2014:;,./|_+&#"


def _fold(text: str) -> str:
    """Lowercase, accent-free copy with the same length as ``text``."""
    out = []
    for ch in text:
        base = unicodedata.normalize("NFD", ch)[0].lower()
        out.append(base[0] if base else ch)
    return "".join(out)


def _ranges(raw_list: str) -> list[NumberRange]:
    found: list[NumberRange] = []
    for match in _ITEM_RE.finditer(raw_list):
        a = Decimal(match["a"])
        b = Decimal(match["b"]) if match["b"] else a
        found.append(NumberRange(min(a, b), max(a, b)))
    return found


def parse_ranges(text: str) -> tuple[NumberRange, ...]:
    """A bare list such as "1-13, 20, 25 a 27" (the volume picker)."""
    return _merge(_ranges(_fold(text[:MAX_TITLE])))


def _merge(ranges: list[NumberRange]) -> tuple[NumberRange, ...]:
    """Sort and merge overlapping ranges; keeps the result stable for tests and URLs."""
    merged: list[NumberRange] = []
    for r in sorted(ranges, key=lambda x: (x.start, x.end)):
        if merged and r.start <= merged[-1].end:
            last = merged.pop()
            merged.append(NumberRange(last.start, max(last.end, r.end)))
        else:
            merged.append(r)
    return tuple(merged)


def _clean_title(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(_EDGE_PUNCT)[:MAX_TITLE]


def parse_query(text: str) -> ParsedQuery:
    raw = unicodedata.normalize("NFC", text or "")[:500]
    folded = _fold(raw)
    keep = [True] * len(raw)
    volumes: list[NumberRange] = []
    chapters: list[NumberRange] = []

    latest = False
    for match in _LATEST.finditer(folded):
        latest = True
        keep[match.start() : match.end()] = [False] * (match.end() - match.start())

    masked = "".join(c if k else " " for c, k in zip(folded, keep, strict=True))
    for match in _CLAUSE.finditer(masked):
        target = volumes if match["vol"] else chapters
        target.extend(_ranges(match["list"]))
        end = match.end()
        connector = _CONNECTOR.match(masked, end)
        leading = not "".join(
            c for c, k in zip(raw[: match.start()], keep, strict=False) if k
        ).strip()
        if connector and leading:  # only "tome 3 de <title>", never "<title> de ..."
            end = connector.end()
        keep[match.start() : end] = [False] * (end - match.start())

    title = _clean_title("".join(c if k else " " for c, k in zip(raw, keep, strict=True)))
    return ParsedQuery(
        title=title,
        volumes=_merge(volumes),
        chapters=_merge(chapters),
        latest_chapter=latest and not chapters,
    )
