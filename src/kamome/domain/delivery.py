"""Delivery rules (pure): book titles, file names and size-based routing."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class Kind(StrEnum):
    CHAPTER = "chapter"
    VOLUME = "volume"


class Channel(StrEnum):
    EMAIL = "email"  # Send-to-Kindle
    LIBRARY = "library"  # downloadable from the web UI
    DROPBOX = "dropbox"  # put in the Kobo's Dropbox folder


_WORDS = {
    "fr": {Kind.CHAPTER: "Chapitre", Kind.VOLUME: "Tome"},
    "en": {Kind.CHAPTER: "Chapter", Kind.VOLUME: "Volume"},
}


def number_label(number: Decimal) -> str:
    """Volumes are zero-padded to 2 digits (Tome 03); decimals kept (12.5)."""
    text = str(number)
    whole, _, frac = text.partition(".")
    return whole.zfill(2) + (f".{frac}" if frac else "")


def book_title(series: str, kind: Kind, number: Decimal, lang: str = "fr") -> str:
    """'Série - Tome 03' or 'Série - Chapitre 12'."""
    word = _WORDS.get(lang, _WORDS["fr"])[kind]
    shown = number_label(number) if kind is Kind.VOLUME else str(number)
    return f"{series.strip()} - {word} {shown}"


_UNSAFE = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')


def safe_filename(text: str, max_length: int = 120) -> str:
    """A file name that works on Linux, Windows and phones (no path parts)."""
    name = unicodedata.normalize("NFC", text)
    name = _UNSAFE.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:max_length].rstrip(" .") or "book"


def dedupe_key(manga_id: int, kind: Kind, number: Decimal) -> str:
    return f"{manga_id}:{kind.value}:{number}"


@dataclass(frozen=True, slots=True)
class Routing:
    email: bool  # send to the Kindle automatically
    email_possible: bool  # small enough for e-mail (offered as a button)
    library: bool = True  # always kept downloadable


def route(kind: Kind, size_bytes: int, threshold_bytes: int) -> Routing:
    """Chapter under the threshold: e-mail + library. Volume: library, e-mail
    offered if small enough. Anything over the threshold: library only."""
    fits = 0 < size_bytes <= threshold_bytes
    return Routing(email=fits and kind is Kind.CHAPTER, email_possible=fits)
