"""Which chapters a subscription should deliver (pure, no I/O)."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from kamome.domain.volumes import (
    ChapterEntry,
    SourceChapter,
    canonical,
    entries_from,
    split_volume_items,
)

MIN_INTERVAL_MINUTES = 15
MAX_INTERVAL_MINUTES = 7 * 24 * 60
DEFAULT_INTERVAL_MINUTES = 60
MAX_CATCH_UP = 50
# More new chapters than this in one check is not a normal release (a source
# renumbered its list, a new team uploaded a backlog...): nothing is sent
# automatically, the owner is told and can prepare them from the manga page.
BURST_LIMIT = 25


class StartMode(StrEnum):
    NEXT = "next"  # only chapters released from now on
    CATCH_UP = "catch_up"  # also the N latest chapters already out


def chapter_key(number: Decimal) -> str:
    return str(canonical(number))


@dataclass(frozen=True, slots=True)
class Triage:
    """A chapter list split for a subscription.

    deliverable: numbered chapters, oldest first, one entry per number.
    other_keys: items never delivered one by one (whole volumes, chapters
    without a number); they are only recorded as seen.
    """

    deliverable: tuple[ChapterEntry, ...]
    other_keys: frozenset[str]

    def keys(self) -> set[str]:
        numbered = {chapter_key(e.number) for e in self.deliverable if e.number is not None}
        return numbered | set(self.other_keys)


def triage(chapters: Iterable[SourceChapter]) -> Triage:
    packaged, regular = split_volume_items(chapters)
    others = {f"v:{n}" for n in packaged}
    deliverable: list[ChapterEntry] = []
    for entry in entries_from(regular):
        if entry.number is None:
            others.update(f"id:{c.id}" for c in entry.variants)
        else:
            deliverable.append(entry)
    return Triage(tuple(deliverable), frozenset(others))


def new_chapters(listing: Triage, seen: Collection[str]) -> list[ChapterEntry]:
    """Numbered chapters not handled yet, oldest first."""
    return [
        e for e in listing.deliverable if e.number is not None and chapter_key(e.number) not in seen
    ]


def initial_split(
    listing: Triage, mode: StartMode, catch_up: int
) -> tuple[list[ChapterEntry], set[str]]:
    """At subscription time: (chapters to deliver now, keys to mark as seen)."""
    count = max(0, min(catch_up, MAX_CATCH_UP)) if mode is StartMode.CATCH_UP else 0
    deliver = list(listing.deliverable[-count:]) if count else []
    delivered = {chapter_key(e.number) for e in deliver if e.number is not None}
    return deliver, listing.keys() - delivered


def clamp_interval(minutes: int) -> int:
    return max(MIN_INTERVAL_MINUTES, min(MAX_INTERVAL_MINUTES, minutes))


def next_check(now: datetime, interval_minutes: int) -> datetime:
    return now + timedelta(minutes=clamp_interval(interval_minutes))
