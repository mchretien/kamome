"""Chapter -> volume mapping (pure, no I/O).

MangaDex's ``aggregate`` gives the volume structure; Suwayomi gives the
chapters actually available from the source. They are matched on the
chapter *number* (never the name). Anything that cannot be matched with
certainty goes to the "loose" group ("Hors tome"): no mapping is invented.

The owner can also define a volume by hand ("volume 39 = chapters 401-410"),
for when MangaDex lags behind: those ranges win over MangaDex.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from kamome.domain.query import ParsedQuery


def canonical(value: Decimal) -> Decimal:
    """1.50 -> 1.5, 10 -> 10 (not 1E+1)."""
    normalized = value.normalize()
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > 0:
        return normalized.quantize(Decimal(1))
    return normalized


def parse_number(raw: str | None) -> Decimal | None:
    """MangaDex keys are strings: '12', '1043.5', 'none', sometimes junk."""
    if raw is None:
        return None
    text = raw.strip()
    if not text or text.lower() == "none":
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0:
        return None
    return canonical(value)


def source_number(value: float) -> Decimal | None:
    """Suwayomi stores chapterNumber as a float, -1 when unknown."""
    if value < 0 or math.isnan(value):
        return None
    return canonical(Decimal(repr(round(value, 4))))


# ---------------------------------------------------------------- inputs
@dataclass(frozen=True, slots=True)
class Aggregate:
    """MangaDex aggregate reduced to what matters: volume key -> chapter keys."""

    volumes: Mapping[str, Sequence[str]]
    chapter_numbers_reset: bool = False
    # (volume key, chapter key) -> number of uploads; used to settle chapters
    # that different translations place in different volumes.
    counts: Mapping[tuple[str, str], int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SourceChapter:
    id: int
    number: float
    name: str
    scanlator: str = ""
    upload_date: int = 0
    downloaded: bool = False


# ---------------------------------------------------------------- mapping
@dataclass(frozen=True, slots=True)
class VolumeMap:
    chapter_to_volume: Mapping[Decimal, Decimal]
    volume_chapters: Mapping[Decimal, frozenset[Decimal]]
    ambiguous: frozenset[Decimal] = frozenset()
    unvolumed: frozenset[Decimal] = frozenset()
    unnumbered_per_volume: Mapping[Decimal, int] = field(default_factory=dict)
    reliable: bool = True
    manual: frozenset[Decimal] = frozenset()  # volumes defined by the owner


def _vote(votes: Mapping[Decimal, int]) -> Decimal | None:
    """The volume with strictly the most uploads, or None on a tie."""
    ranked = sorted(votes.items(), key=lambda kv: kv[1], reverse=True)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]


def build_volume_map(aggregate: Aggregate, *, vote: bool = False) -> VolumeMap:
    """vote=False: a chapter listed in several volumes is ambiguous.
    vote=True (all-languages aggregate): the volume most translations use wins."""
    candidates: dict[Decimal, dict[Decimal, int]] = defaultdict(lambda: defaultdict(int))
    unvolumed: set[Decimal] = set()
    unnumbered: dict[Decimal, int] = defaultdict(int)
    for vol_key, chapter_keys in aggregate.volumes.items():
        volume = parse_number(vol_key)
        for ch_key in chapter_keys:
            chapter = parse_number(ch_key)
            if chapter is None:
                if volume is not None:
                    unnumbered[volume] += 1
            elif volume is None:
                unvolumed.add(chapter)
            else:
                candidates[chapter][volume] += aggregate.counts.get((vol_key, ch_key), 1)

    if aggregate.chapter_numbers_reset:
        # Numbers restart in each volume: a number alone cannot identify a chapter.
        return VolumeMap({}, {}, reliable=False)

    mapping: dict[Decimal, Decimal] = {}
    ambiguous: set[Decimal] = set()
    for chapter, votes in candidates.items():
        chosen = next(iter(votes)) if len(votes) == 1 else (_vote(votes) if vote else None)
        if chosen is None:
            ambiguous.add(chapter)
        else:
            mapping[chapter] = chosen
    return _assemble(mapping, ambiguous, unvolumed, dict(unnumbered))


def _assemble(
    mapping: Mapping[Decimal, Decimal],
    ambiguous: set[Decimal],
    unvolumed: set[Decimal],
    unnumbered: Mapping[Decimal, int],
) -> VolumeMap:
    by_volume: dict[Decimal, set[Decimal]] = defaultdict(set)
    for chapter, volume in mapping.items():
        by_volume[volume].add(chapter)
    for volume in unnumbered:
        by_volume.setdefault(volume, set())
    return VolumeMap(
        chapter_to_volume=dict(mapping),
        volume_chapters={v: frozenset(chs) for v, chs in by_volume.items()},
        ambiguous=frozenset(ambiguous - set(mapping)),
        unvolumed=frozenset(unvolumed - set(mapping) - ambiguous),
        unnumbered_per_volume=dict(unnumbered),
    )


def _monotonic(mapping: Mapping[Decimal, Decimal]) -> set[Decimal]:
    """Chapters to keep so that volumes never go backwards as chapter numbers
    grow (longest non-decreasing run); the others are outliers."""
    chapters = sorted(mapping)
    tails: list[Decimal] = []  # smallest last volume of a run of each length
    tail_index: list[int] = []
    previous: list[int] = [-1] * len(chapters)
    for i, chapter in enumerate(chapters):
        volume = mapping[chapter]
        pos = bisect_right(tails, volume)
        previous[i] = tail_index[pos - 1] if pos else -1
        if pos == len(tails):
            tails.append(volume)
            tail_index.append(i)
        else:
            tails[pos], tail_index[pos] = volume, i
    keep: set[Decimal] = set()
    i = tail_index[-1] if tail_index else -1
    while i >= 0:
        keep.add(chapters[i])
        i = previous[i]
    return keep


def fill_volume_map(primary: VolumeMap, fallback: VolumeMap) -> VolumeMap:
    """Complete the per-language map with the all-languages one.

    Languages the reader cares about win; the all-languages majority only
    places chapters they leave out (licensed series often have few chapters
    in French or English on MangaDex). Outliers that would make volumes go
    backwards are set aside as ambiguous rather than guessed.
    """
    if not primary.reliable or not fallback.reliable:
        return VolumeMap({}, {}, reliable=False)
    mapping = dict(primary.chapter_to_volume)
    for chapter, volume in fallback.chapter_to_volume.items():
        mapping.setdefault(chapter, volume)
    keep = _monotonic(mapping)
    outliers = set(mapping) - keep
    mapping = {ch: vol for ch, vol in mapping.items() if ch in keep}
    ambiguous = set(primary.ambiguous | fallback.ambiguous) | outliers
    unvolumed = set(primary.unvolumed | fallback.unvolumed)
    unnumbered = dict(fallback.unnumbered_per_volume)
    for volume, count in primary.unnumbered_per_volume.items():
        unnumbered[volume] = max(unnumbered.get(volume, 0), count)
    return _assemble(mapping, ambiguous, unvolumed, unnumbered)


def merge_volume_maps(maps: Sequence[VolumeMap]) -> VolumeMap:
    """Combine per-language maps: a chapter is placed only if every language that
    places it agrees on the volume; any disagreement makes it ambiguous."""
    if not maps:
        return VolumeMap({}, {})
    if not all(m.reliable for m in maps):
        return VolumeMap({}, {}, reliable=False)
    votes: dict[Decimal, set[Decimal]] = defaultdict(set)
    for vmap in maps:
        for chapter, volume in vmap.chapter_to_volume.items():
            votes[chapter].add(volume)
    mapping = {ch: next(iter(vols)) for ch, vols in votes.items() if len(vols) == 1}
    ambiguous = {ch for ch, vols in votes.items() if len(vols) > 1}
    for vmap in maps:  # ambiguous everywhere it appears, never placed anywhere
        ambiguous |= {ch for ch in vmap.ambiguous if ch not in votes}
    unvolumed = set().union(*(m.unvolumed for m in maps)) - set(mapping) - ambiguous
    unnumbered: dict[Decimal, int] = {}
    for vmap in maps:
        for volume, count in vmap.unnumbered_per_volume.items():
            unnumbered[volume] = max(unnumbered.get(volume, 0), count)
    return _assemble(mapping, ambiguous, unvolumed, unnumbered)


# ---------------------------------------------------------------- manual volumes
MAX_RANGE_SPAN = 1000  # chapters; guards against typos like 401-41000


@dataclass(frozen=True, slots=True)
class VolumeRange:
    """A volume defined by hand: chapters ``first`` to ``last``, both included."""

    volume: Decimal
    first: Decimal
    last: Decimal

    def __contains__(self, chapter: object) -> bool:
        return isinstance(chapter, Decimal) and self.first <= chapter <= self.last


def range_problem(new: VolumeRange, existing: Iterable[VolumeRange]) -> str | None:
    """Why ``new`` cannot be saved next to ``existing`` (same volume = replaced)."""
    if new.first > new.last:
        return "order"
    if new.last - new.first > MAX_RANGE_SPAN:
        return "too_long"
    for other in existing:
        if other.volume != new.volume and new.first <= other.last and other.first <= new.last:
            return "overlap"
    return None


def apply_overrides(
    vmap: VolumeMap | None,
    ranges: Sequence[VolumeRange],
    source_numbers: Iterable[Decimal] = (),
) -> VolumeMap | None:
    """Put the owner's ranges on top of the MangaDex map.

    A manual volume holds exactly its range: every whole number in it, plus
    the decimal chapters (5.5) that MangaDex or the source know in it.
    Chapters MangaDex puts in a redefined volume but outside its range become
    ambiguous. Works without MangaDex too (no link, numbers reset, outage).
    """
    if not ranges:
        return vmap
    base = vmap if vmap is not None and vmap.reliable else VolumeMap({}, {})
    manual = frozenset(r.volume for r in ranges)

    def claimed(chapter: Decimal) -> bool:
        return any(chapter in r for r in ranges)

    known = set(base.chapter_to_volume) | base.ambiguous | base.unvolumed | set(source_numbers)
    mapping: dict[Decimal, Decimal] = {}
    ambiguous = {ch for ch in base.ambiguous if not claimed(ch)}
    for chapter, volume in base.chapter_to_volume.items():
        if claimed(chapter):
            continue
        if volume in manual:
            ambiguous.add(chapter)
        else:
            mapping[chapter] = volume
    for r in ranges:
        whole = {Decimal(n) for n in range(math.ceil(r.first), math.floor(r.last) + 1)}
        for chapter in whole | {n for n in known if n in r}:
            mapping[chapter] = r.volume
    unvolumed = {ch for ch in base.unvolumed if not claimed(ch)}
    unnumbered = {v: n for v, n in base.unnumbered_per_volume.items() if v not in manual}
    return replace(_assemble(mapping, ambiguous, unvolumed, unnumbered), manual=manual)


_LANG_ALIASES = {"es-419": "es-la", "pt-br": "pt-br", "zh-hans": "zh", "zh-hant": "zh-hk"}


def mangadex_language(source_lang: str | None) -> str | None:
    """Suwayomi source language -> MangaDex translatedLanguage code (or None)."""
    if not source_lang:
        return None
    code = source_lang.strip().lower()
    if code in _LANG_ALIASES:
        return _LANG_ALIASES[code]
    base = code.split("-")[0]
    return base if len(base) == 2 and base.isalpha() else None


def mapping_languages(source_lang: str | None) -> list[str]:
    """Languages whose aggregates are combined: the source's, then English."""
    langs = [mangadex_language(source_lang), "en"]
    return [lang for i, lang in enumerate(langs) if lang and lang not in langs[:i]]


# ---------------------------------------------------------------- grouping
class VolumeStatus(StrEnum):
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    UNAVAILABLE = "unavailable"


class LooseReason(StrEnum):
    NO_NUMBER = "no_number"  # Suwayomi has no chapter number
    NOT_IN_VOLUME = "not_in_volume"  # MangaDex knows it, without a volume yet
    UNKNOWN = "unknown"  # MangaDex does not list this number
    AMBIGUOUS = "ambiguous"  # MangaDex lists it in several volumes
    NOT_LINKED = "not_linked"  # no MangaDex link / numbers reset per volume


@dataclass(frozen=True, slots=True)
class ChapterEntry:
    """One chapter number, possibly offered by several scanlators."""

    number: Decimal | None
    variants: tuple[SourceChapter, ...]

    @property
    def preferred(self) -> SourceChapter:
        """Downloaded first, then the most recent upload, then the newest id."""
        return max(self.variants, key=lambda c: (c.downloaded, c.upload_date, c.id))

    @property
    def label(self) -> str:
        return str(self.number) if self.number is not None else self.variants[0].name


@dataclass(frozen=True, slots=True)
class VolumeGroup:
    number: Decimal
    chapters: tuple[ChapterEntry, ...]
    missing: tuple[Decimal, ...]
    unnumbered_extras: int = 0
    # Chapter ranges next to this volume that MangaDex assigns to no volume:
    # they may belong to it, so it cannot be called complete.
    unsure: tuple[tuple[Decimal, Decimal], ...] = ()
    # The source offers the whole volume as one item ("Volume 5").
    packaged: ChapterEntry | None = None
    manual: bool = False  # defined by the owner, not by MangaDex

    @property
    def items(self) -> tuple[ChapterEntry, ...]:
        """What to download to build this volume, in reading order."""
        return (self.packaged,) if self.packaged is not None else self.chapters

    @property
    def status(self) -> VolumeStatus:
        if self.packaged is not None:
            return VolumeStatus.COMPLETE
        if not self.chapters:
            return VolumeStatus.UNAVAILABLE
        if self.missing or self.unsure:
            return VolumeStatus.INCOMPLETE
        return VolumeStatus.COMPLETE

    @property
    def unsure_labels(self) -> list[str]:
        return [f"{a}" if a == b else f"{a}-{b}" for a, b in self.unsure]


@dataclass(frozen=True, slots=True)
class LooseChapter:
    entry: ChapterEntry
    reason: LooseReason


@dataclass(frozen=True, slots=True)
class MangaVolumes:
    volumes: tuple[VolumeGroup, ...]
    loose: tuple[LooseChapter, ...]
    mapped: bool

    def chapters(self) -> list[ChapterEntry]:
        entries = [e for v in self.volumes for e in v.chapters] + [lc.entry for lc in self.loose]
        return sorted(entries, key=_entry_order)

    def volume(self, number: Decimal) -> VolumeGroup | None:
        return next((v for v in self.volumes if v.number == number), None)


def _entry_order(entry: ChapterEntry) -> tuple[int, Decimal, int]:
    if entry.number is None:
        return (1, Decimal(0), entry.variants[0].id)
    return (0, entry.number, 0)


def entries_from(chapters: Iterable[SourceChapter]) -> list[ChapterEntry]:
    by_number: dict[Decimal, list[SourceChapter]] = defaultdict(list)
    unnumbered: list[ChapterEntry] = []
    for chapter in chapters:
        number = source_number(chapter.number)
        if number is None:
            unnumbered.append(ChapterEntry(None, (chapter,)))
        else:
            by_number[number].append(chapter)
    numbered = [
        ChapterEntry(n, tuple(sorted(cs, key=lambda c: c.id))) for n, cs in by_number.items()
    ]
    return sorted(numbered + unnumbered, key=_entry_order)


# "Volume 5", "Vol. 5", "Tome 05 - Title": a whole volume offered as one
# item. Names that also mention a chapter ("Vol.5 Ch.40") are chapters.
_VOLUME_ITEM = re.compile(
    r"^\s*(?:volume|vol\.?|tome)\s*(\d+(?:[.,]\d+)?)(?![\d.,])", re.IGNORECASE
)
_MENTIONS_CHAPTER = re.compile(
    r"\b(?:ch|chap|chapter|chapitre|cap[ií]tulo)\b\.?\s*\d", re.IGNORECASE
)


def volume_item_number(name: str) -> Decimal | None:
    match = _VOLUME_ITEM.match(name)
    if match is None or _MENTIONS_CHAPTER.search(name):
        return None
    return parse_number(match.group(1).replace(",", "."))


def split_volume_items(
    chapters: Iterable[SourceChapter],
) -> tuple[dict[Decimal, ChapterEntry], list[SourceChapter]]:
    """Separate whole-volume items from real chapters."""
    by_volume: dict[Decimal, list[SourceChapter]] = defaultdict(list)
    regular: list[SourceChapter] = []
    for chapter in chapters:
        number = volume_item_number(chapter.name)
        if number is None:
            regular.append(chapter)
        else:
            by_volume[number].append(chapter)
    packaged = {
        n: ChapterEntry(None, tuple(sorted(cs, key=lambda c: c.id))) for n, cs in by_volume.items()
    }
    return packaged, regular


def _packaged_only(packaged: Mapping[Decimal, ChapterEntry]) -> tuple[VolumeGroup, ...]:
    return tuple(VolumeGroup(n, (), (), packaged=packaged[n]) for n in sorted(packaged))


def group_by_volume(chapters: Iterable[SourceChapter], vmap: VolumeMap | None) -> MangaVolumes:
    packaged, regular = split_volume_items(chapters)
    entries = entries_from(regular)
    if vmap is None or not vmap.reliable:
        loose = tuple(
            LooseChapter(e, LooseReason.NO_NUMBER if e.number is None else LooseReason.NOT_LINKED)
            for e in entries
        )
        return MangaVolumes(volumes=_packaged_only(packaged), loose=loose, mapped=False)

    in_volume: dict[Decimal, list[ChapterEntry]] = defaultdict(list)
    loose_list: list[LooseChapter] = []
    for entry in entries:
        if entry.number is None:
            loose_list.append(LooseChapter(entry, LooseReason.NO_NUMBER))
        elif entry.number in vmap.chapter_to_volume:
            in_volume[vmap.chapter_to_volume[entry.number]].append(entry)
        elif entry.number in vmap.ambiguous:
            loose_list.append(LooseChapter(entry, LooseReason.AMBIGUOUS))
        elif entry.number in vmap.unvolumed:
            loose_list.append(LooseChapter(entry, LooseReason.NOT_IN_VOLUME))
        else:
            loose_list.append(LooseChapter(entry, LooseReason.UNKNOWN))

    unsure = boundary_gaps(vmap)
    volumes = []
    for number in sorted(set(vmap.volume_chapters) | set(packaged)):
        present = in_volume.get(number, [])
        whole = packaged.get(number)
        have = {e.number for e in present}
        expected = vmap.volume_chapters.get(number, frozenset())
        missing = () if whole else tuple(sorted(n for n in expected if n not in have))
        volumes.append(
            VolumeGroup(
                number=number,
                chapters=tuple(present),
                missing=missing,
                unnumbered_extras=vmap.unnumbered_per_volume.get(number, 0),
                unsure=() if whole else tuple(unsure.get(number, ())),
                packaged=whole,
                manual=number in vmap.manual,
            )
        )
    return MangaVolumes(volumes=tuple(volumes), loose=tuple(loose_list), mapped=True)


def boundary_gaps(vmap: VolumeMap) -> dict[Decimal, list[tuple[Decimal, Decimal]]]:
    """Whole chapter numbers between two consecutive volumes (or before the
    first one) that no volume claims. Both neighbours are flagged: the
    missing chapters may belong to either."""
    bounds = [
        (volume, min(chs), max(chs)) for volume, chs in sorted(vmap.volume_chapters.items()) if chs
    ]
    gaps: dict[Decimal, list[tuple[Decimal, Decimal]]] = defaultdict(list)
    previous_end = Decimal(0)
    previous_volume: Decimal | None = None
    for volume, start, end in bounds:
        holes = [
            Decimal(n)
            for n in range(math.floor(previous_end) + 1, math.ceil(start))
            if Decimal(n) not in vmap.chapter_to_volume
        ]
        if holes:
            span = (holes[0], holes[-1])
            gaps[volume].append(span)
            if previous_volume is not None:
                gaps[previous_volume].append(span)
        previous_end, previous_volume = max(previous_end, end), volume
    return gaps


# ---------------------------------------------------------------- selection
@dataclass(frozen=True, slots=True)
class Selection:
    """What a parsed query points at on a given manga page."""

    volumes: tuple[Decimal, ...] = ()
    chapters: tuple[Decimal, ...] = ()
    not_found: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.volumes and not self.chapters


def select(manga: MangaVolumes, query: ParsedQuery) -> Selection:
    available = {e.number for e in manga.chapters() if e.number is not None}
    known_volumes = {v.number for v in manga.volumes}
    volumes = tuple(sorted(v for v in known_volumes if query.wants_volume(v)))
    chapters = sorted(n for n in available if query.wants_chapter(n))
    if query.latest_chapter and available:
        chapters.append(max(available))
    not_found = [
        f"t{r}" for r in query.volumes if not any(r.start <= v <= r.end for v in known_volumes)
    ] + [f"ch{r}" for r in query.chapters if not any(r.start <= n <= r.end for n in available)]
    return Selection(
        volumes=volumes, chapters=tuple(sorted(set(chapters))), not_found=tuple(not_found)
    )


def chapters_for_labels(
    chapters: Iterable[SourceChapter], labels: Sequence[str]
) -> list[int] | None:
    """Suwayomi chapter ids for the chapters a job was made of, found again by
    their label ("12", "10.5", or the item's name for a whole volume or an
    unnumbered chapter), in the same order. None if one cannot be found.

    Used to build a book again later: the ids stored back then may no longer
    exist (refreshed chapter list, new Suwayomi database)."""
    packaged, regular = split_volume_items(chapters)
    by_label: dict[str, ChapterEntry] = {}
    for entry in entries_from(regular):
        if entry.number is not None:
            by_label[str(entry.number)] = entry
    named = [e for e in entries_from(regular) if e.number is None] + list(packaged.values())
    for entry in named:
        for variant in entry.variants:
            by_label.setdefault(variant.name, entry)
    ids: list[int] = []
    for label in labels:
        number = parse_number(label)
        found = by_label.get(str(number)) if number is not None else None
        found = found or by_label.get(label)
        if found is None:
            return None
        ids.append(found.preferred.id)
    return ids
