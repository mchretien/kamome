"""Chapter -> volume mapping on synthetic aggregates (no real titles)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from kamome.domain.query import parse_query
from kamome.domain.volumes import (
    Aggregate,
    LooseReason,
    SourceChapter,
    VolumeRange,
    VolumeStatus,
    apply_overrides,
    build_volume_map,
    canonical,
    chapters_for_labels,
    group_by_volume,
    mangadex_language,
    mapping_languages,
    merge_volume_maps,
    parse_number,
    range_problem,
    select,
    source_number,
)

D = Decimal

AGG = Aggregate(
    volumes={
        "1": ["1", "2", "3"],
        "2": ["4", "5", "5.5", "6"],
        "3": ["7", "8", "none"],
        "none": ["9", "10"],
    }
)


def ch(cid: int, number: float, *, scan: str = "", up: int = 0, dl: bool = False) -> SourceChapter:
    return SourceChapter(
        id=cid,
        number=number,
        name=f"Chapter {number}",
        scanlator=scan,
        upload_date=up,
        downloaded=dl,
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("12", D(12)),
        ("1043.5", D("1043.5")),
        ("01", D(1)),
        ("10.50", D("10.5")),
        ("none", None),
        ("", None),
        (None, None),
        ("10a", None),
        ("-1", None),
        ("NaN", None),
    ],
)
def test_parse_number(raw: str | None, expected: Decimal | None) -> None:
    assert parse_number(raw) == expected


def test_source_number_handles_floats() -> None:
    assert source_number(1043.5) == D("1043.5")
    assert source_number(10.0) == D(10)
    assert str(source_number(10.0)) == "10"
    assert source_number(0.1 + 0.2) == D("0.3")
    assert source_number(-1.0) is None
    assert str(canonical(D("100"))) == "100"


def test_complete_incomplete_unavailable() -> None:
    chapters = [ch(1, 1), ch(2, 2), ch(3, 3), ch(4, 4), ch(5, 6), ch(6, 5.5)]
    result = group_by_volume(chapters, build_volume_map(AGG))
    assert result.mapped
    v1, v2, v3 = result.volumes
    assert v1.status is VolumeStatus.COMPLETE
    assert v2.status is VolumeStatus.INCOMPLETE
    assert v2.missing == (D(5),)
    assert [e.number for e in v2.chapters] == [D(4), D("5.5"), D(6)]
    assert v3.status is VolumeStatus.UNAVAILABLE
    assert v3.missing == (D(7), D(8))
    assert v3.unnumbered_extras == 1


def test_loose_reasons() -> None:
    chapters = [ch(1, 9), ch(2, 42), ch(3, -1)]
    result = group_by_volume(chapters, build_volume_map(AGG))
    reasons = {(lc.entry.number, lc.reason) for lc in result.loose}
    assert reasons == {
        (D(9), LooseReason.NOT_IN_VOLUME),
        (D(42), LooseReason.UNKNOWN),
        (None, LooseReason.NO_NUMBER),
    }


def test_chapter_in_two_volumes_is_ambiguous() -> None:
    agg = Aggregate(volumes={"1": ["1", "2"], "2": ["2", "3"]})
    result = group_by_volume([ch(1, 2)], build_volume_map(agg))
    assert result.loose[0].reason is LooseReason.AMBIGUOUS
    assert all(D(2) not in v.missing for v in result.volumes)


def test_none_volume_does_not_override_a_real_volume() -> None:
    agg = Aggregate(volumes={"1": ["1"], "none": ["1", "2"]})
    vmap = build_volume_map(agg)
    assert vmap.chapter_to_volume == {D(1): D(1)}
    assert vmap.unvolumed == {D(2)}


def test_numbers_reset_per_volume_is_not_mapped() -> None:
    agg = Aggregate(volumes={"1": ["1", "2"], "2": ["1", "2"]}, chapter_numbers_reset=True)
    result = group_by_volume([ch(1, 1)], build_volume_map(agg))
    assert not result.mapped
    assert result.loose[0].reason is LooseReason.NOT_LINKED


def test_without_link_everything_is_loose() -> None:
    result = group_by_volume([ch(1, 1), ch(2, 2)], None)
    assert not result.mapped
    assert result.volumes == ()
    assert {lc.reason for lc in result.loose} == {LooseReason.NOT_LINKED}


def test_duplicates_are_grouped_and_preferred_variant_chosen() -> None:
    chapters = [
        ch(1, 4, scan="A", up=100),
        ch(2, 4, scan="B", up=200),
        ch(3, 4, scan="C", up=50, dl=True),
    ]
    result = group_by_volume(chapters, build_volume_map(AGG))
    entry = result.volume(D(2)).chapters[0]  # type: ignore[union-attr]
    assert len(entry.variants) == 3
    assert entry.preferred.id == 3  # downloaded wins
    entry_no_dl = group_by_volume(chapters[:2], build_volume_map(AGG)).volume(D(2)).chapters[0]  # type: ignore[union-attr]
    assert entry_no_dl.preferred.id == 2  # most recent upload


def test_volume_keys_sort_numerically_and_junk_is_ignored() -> None:
    agg = Aggregate(volumes={"10": ["20"], "2": ["3"], "1": ["1"], "x": ["99"]})
    vmap = build_volume_map(agg)
    result = group_by_volume([], vmap)
    assert [v.number for v in result.volumes] == [D(1), D(2), D(10)]
    assert D(99) in vmap.unvolumed


def test_empty_aggregate() -> None:
    result = group_by_volume([ch(1, 1)], build_volume_map(Aggregate(volumes={})))
    assert result.mapped and result.volumes == ()
    assert result.loose[0].reason is LooseReason.UNKNOWN


def test_selection_from_query() -> None:
    chapters = [ch(i, n) for i, n in enumerate([1, 2, 3, 4, 5.5, 6, 9], start=1)]
    manga = group_by_volume(chapters, build_volume_map(AGG))
    assert select(manga, parse_query("x tomes 1-2")).volumes == (D(1), D(2))
    assert select(manga, parse_query("x ch 5-6")).chapters == (D("5.5"), D(6))
    assert select(manga, parse_query("x dernier chapitre")).chapters == (D(9),)
    missing = select(manga, parse_query("x t9 ch 50"))
    assert missing.empty
    assert missing.not_found == ("t9", "ch50")
    assert select(manga, parse_query("x")).empty


def test_merge_keeps_agreement_and_flags_conflicts() -> None:
    fr = build_volume_map(Aggregate(volumes={"1": ["1", "2"], "2": ["3"]}))
    en = build_volume_map(Aggregate(volumes={"1": ["1"], "2": ["2", "3", "4"], "none": ["5"]}))
    merged = merge_volume_maps([fr, en])
    assert merged.chapter_to_volume == {D(1): D(1), D(3): D(2), D(4): D(2)}
    assert merged.ambiguous == {D(2)}
    assert merged.unvolumed == {D(5)}
    assert merged.volume_chapters[D(2)] == {D(3), D(4)}


def test_merge_resolves_a_chapter_ambiguous_in_one_language_only() -> None:
    noisy = build_volume_map(Aggregate(volumes={"30": ["258"], "28": ["258"]}))
    clean = build_volume_map(Aggregate(volumes={"30": ["258"]}))
    assert merge_volume_maps([noisy, clean]).chapter_to_volume == {D(258): D(30)}
    assert merge_volume_maps([noisy]).ambiguous == {D(258)}


def test_merge_edge_cases() -> None:
    assert merge_volume_maps([]).chapter_to_volume == {}
    reset = build_volume_map(Aggregate(volumes={"1": ["1"]}, chapter_numbers_reset=True))
    assert not merge_volume_maps([reset]).reliable


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("fr", "fr"),
        ("EN", "en"),
        ("pt-BR", "pt-br"),
        ("es-419", "es-la"),
        ("zh-Hans", "zh"),
        ("localsourcelang", None),
        ("all", None),
        ("", None),
        (None, None),
    ],
)
def test_mangadex_language(lang: str | None, expected: str | None) -> None:
    assert mangadex_language(lang) == expected


def test_mapping_languages() -> None:
    assert mapping_languages("fr") == ["fr", "en"]
    assert mapping_languages("en") == ["en"]
    assert mapping_languages("localsourcelang") == ["en"]


# ------------------------------------------------- all-languages majority vote
def test_vote_settles_disputed_chapters() -> None:
    from kamome.domain.volumes import build_volume_map

    agg = Aggregate(
        volumes={"1": ["1", "2", "3"], "2": ["3", "4"]},
        counts={("1", "3"): 4, ("2", "3"): 1},
    )
    assert D(3) in build_volume_map(agg).ambiguous  # without voting: ambiguous
    voted = build_volume_map(agg, vote=True)
    assert voted.chapter_to_volume[D(3)] == D(1)
    tie = Aggregate(volumes={"1": ["3"], "2": ["3"]})
    assert D(3) in build_volume_map(tie, vote=True).ambiguous


def test_fill_completes_sparse_language_maps() -> None:
    from kamome.domain.volumes import fill_volume_map

    sparse = build_volume_map(Aggregate(volumes={"1": ["1", "2"], "9": ["90"]}))
    full = build_volume_map(
        Aggregate(
            volumes={str(v): [str(c) for c in range(v * 10 - 9, v * 10 + 1)] for v in range(1, 10)}
        ),
        vote=True,
    )
    vmap = fill_volume_map(sparse, full)
    assert vmap.chapter_to_volume[D(8)] == D(1)
    assert vmap.chapter_to_volume[D(55)] == D(6)
    assert len(vmap.chapter_to_volume) == 90


def test_fill_sets_aside_outliers() -> None:
    from kamome.domain.volumes import fill_volume_map

    primary = build_volume_map(Aggregate(volumes={"5": ["2"]}))  # obviously wrong
    fallback = build_volume_map(
        Aggregate(volumes={"1": ["1", "2", "3"], "2": ["4", "5", "6"]}), vote=True
    )
    vmap = fill_volume_map(primary, fallback)
    assert D(2) in vmap.ambiguous and D(2) not in vmap.chapter_to_volume
    assert vmap.chapter_to_volume[D(5)] == D(2)


def test_volume_is_not_complete_when_its_end_is_unknown() -> None:
    agg = Aggregate(volumes={"1": ["1", "2", "3", "4"], "99": ["1000"], "none": ["1001"]})
    chapters = [ch(i, float(i)) for i in (1, 2, 3, 4, 1000)]
    result = group_by_volume(chapters, build_volume_map(agg))
    first, last = result.volume(D(1)), result.volume(D(99))
    assert first is not None and last is not None
    assert first.unsure == ((D(5), D(999)),) and last.unsure == ((D(5), D(999)),)
    assert first.status is VolumeStatus.INCOMPLETE and first.unsure_labels == ["5-999"]


def test_volume_with_known_boundaries_is_complete() -> None:
    result = group_by_volume([ch(i, float(i)) for i in range(1, 9)], build_volume_map(AGG))
    assert result.volume(D(1)).status is VolumeStatus.COMPLETE  # type: ignore[union-attr]
    assert result.volume(D(1)).unsure == ()  # type: ignore[union-attr]


# ------------------------------------------------------ whole-volume items
@pytest.mark.parametrize(
    ("name", "number"),
    [
        ("Volume 5", D(5)),
        ("Vol. 12", D(12)),
        ("vol 3", D(3)),
        ("Tome 07 - Le titre", D(7)),
        ("Volume 2,5", D("2.5")),
        ("Vol.5 Ch.40", None),
        ("Volume 3 Chapitre 21", None),
        ("Chapitre 5", None),
        ("Volumes", None),
        ("Tomato 3", None),
    ],
)
def test_volume_item_names(name: str, number: Decimal | None) -> None:
    from kamome.domain.volumes import volume_item_number

    assert volume_item_number(name) == number


def test_whole_volume_items_become_complete_volumes() -> None:
    items = [SourceChapter(id=100 + v, number=float(v), name=f"Volume {v}") for v in (1, 2)] + [
        SourceChapter(id=i, number=float(i), name=f"Chapitre {i}") for i in (9, 10)
    ]
    result = group_by_volume(items, build_volume_map(AGG))
    first = result.volume(D(1))
    assert first is not None and first.packaged is not None
    assert first.status is VolumeStatus.COMPLETE and first.missing == ()
    assert [e.preferred.id for e in first.items] == [101]
    assert {e.number for e in result.chapters()} == {D(9), D(10)}  # not chapters 1 and 2
    unlinked = group_by_volume(items, None)
    assert [v.number for v in unlinked.volumes] == [D(1), D(2)]
    assert not unlinked.mapped


# ---------------------------------------------------------------- manual volumes
# MangaDex lags behind: chapters 9-14 exist but only 11 has a volume (4).
LAGGING = Aggregate(
    volumes={
        "1": ["1", "2", "3", "4"],
        "2": ["5", "6", "7", "8"],
        "4": ["11"],
        "none": ["9", "10", "11", "12", "12.5", "13", "14"],
    }
)


def test_lagging_mangadex_leaves_chapters_loose() -> None:
    vmap = build_volume_map(LAGGING, vote=True)
    grouped = group_by_volume([ch(i, i) for i in range(1, 15)], vmap)
    assert grouped.volume(D(3)) is None
    assert {lc.entry.number for lc in grouped.loose} == {D(n) for n in (9, 10, 12, 13, 14)}


def test_manual_ranges_win_over_mangadex() -> None:
    vmap = build_volume_map(LAGGING, vote=True)
    ranges = [VolumeRange(D(3), D(9), D(11)), VolumeRange(D(4), D(12), D(14))]
    source = [ch(i, i) for i in range(1, 15)] + [ch(99, 12.5)]
    fixed = apply_overrides(vmap, ranges, [D("12.5")])
    assert fixed is not None and fixed.manual == {D(3), D(4)}
    grouped = group_by_volume(source, fixed)
    v3, v4 = grouped.volume(D(3)), grouped.volume(D(4))
    assert v3 is not None and v4 is not None
    assert [e.number for e in v3.chapters] == [D(9), D(10), D(11)]  # 11 moved from 4 to 3
    assert [e.number for e in v4.chapters] == [D(12), D("12.5"), D(13), D(14)]
    assert v3.manual and v4.manual and v3.status is VolumeStatus.COMPLETE
    v1 = grouped.volume(D(1))
    assert v1 is not None and not v1.manual  # MangaDex volumes untouched
    assert not grouped.loose


def test_manual_range_reports_missing_chapters() -> None:
    fixed = apply_overrides(None, [VolumeRange(D(1), D(1), D(4))])
    grouped = group_by_volume([ch(1, 1), ch(2, 2), ch(4, 4), ch(5, 5)], fixed)
    v1 = grouped.volume(D(1))
    assert v1 is not None and v1.missing == (D(3),)
    assert v1.status is VolumeStatus.INCOMPLETE
    assert grouped.mapped  # works without any MangaDex link
    assert [(lc.entry.number, lc.reason) for lc in grouped.loose] == [(D(5), LooseReason.UNKNOWN)]


def test_redefined_volume_drops_mangadex_chapters_outside_its_range() -> None:
    vmap = build_volume_map(AGG)  # volume 2 = 4, 5, 5.5, 6 on MangaDex
    fixed = apply_overrides(vmap, [VolumeRange(D(2), D(4), D(5))])
    assert fixed is not None
    assert fixed.volume_chapters[D(2)] == {D(4), D(5)}
    assert {D("5.5"), D(6)} <= fixed.ambiguous


def test_manual_ranges_replace_an_unreliable_map() -> None:
    reset = build_volume_map(Aggregate(volumes={"1": ["1", "2"]}, chapter_numbers_reset=True))
    assert not reset.reliable
    fixed = apply_overrides(reset, [VolumeRange(D(1), D(1), D(2))])
    assert fixed is not None and fixed.reliable
    assert fixed.chapter_to_volume == {D(1): D(1), D(2): D(1)}


def test_no_manual_range_keeps_the_map() -> None:
    vmap = build_volume_map(AGG)
    assert apply_overrides(vmap, []) is vmap
    assert apply_overrides(None, []) is None


@pytest.mark.parametrize(
    ("new", "problem"),
    [
        (VolumeRange(D(3), D(10), D(9)), "order"),
        (VolumeRange(D(3), D(1), D(5000)), "too_long"),
        (VolumeRange(D(3), D(14), D(20)), "overlap"),
        (VolumeRange(D(4), D(12), D(18)), None),  # same volume: replaced
        (VolumeRange(D(3), D(15), D(15)), None),
    ],
)
def test_range_problem(new: VolumeRange, problem: str | None) -> None:
    assert range_problem(new, [VolumeRange(D(4), D(12), D(14))]) == problem


def test_chapters_are_found_again_by_their_labels() -> None:
    chapters = [
        SourceChapter(id=101, number=1.0, name="Chapter 1"),
        SourceChapter(id=102, number=2.0, name="Chapter 2", scanlator="A", upload_date=1),
        SourceChapter(id=103, number=2.0, name="Chapter 2", scanlator="B", upload_date=9),
        SourceChapter(id=104, number=10.5, name="Chapter 10.5"),
        SourceChapter(id=105, number=-1.0, name="Extra: Omake"),
        SourceChapter(id=106, number=5.0, name="Tome 05"),
    ]
    # Same order as asked; the preferred variant among scanlators.
    assert chapters_for_labels(chapters, ["2", "1"]) == [103, 101]
    assert chapters_for_labels(chapters, ["10.50", "Extra: Omake"]) == [104, 105]
    assert chapters_for_labels(chapters, ["Tome 05"]) == [106]  # a whole-volume item
    assert chapters_for_labels(chapters, ["1", "3"]) is None  # chapter 3 is gone
    assert chapters_for_labels(chapters, []) == []
