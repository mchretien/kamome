"""Book titles, file names and size-based routing."""

from __future__ import annotations

from decimal import Decimal

import pytest

from kamome.domain.delivery import (
    Kind,
    book_title,
    dedupe_key,
    number_label,
    route,
    safe_filename,
)

MB = 1024 * 1024


@pytest.mark.parametrize(
    ("number", "label"), [("3", "03"), ("12", "12"), ("105", "105"), ("2.5", "02.5")]
)
def test_number_label(number: str, label: str) -> None:
    assert number_label(Decimal(number)) == label


def test_book_titles() -> None:
    assert book_title("Sample Saga", Kind.VOLUME, Decimal(3)) == "Sample Saga - Tome 03"
    assert book_title("Sample Saga", Kind.CHAPTER, Decimal(12)) == "Sample Saga - Chapitre 12"
    assert book_title(" Saga ", Kind.CHAPTER, Decimal("10.5")) == "Saga - Chapitre 10.5"
    assert book_title("Saga", Kind.VOLUME, Decimal(1), "en") == "Saga - Volume 01"
    assert book_title("Saga", Kind.CHAPTER, Decimal(1), "xx") == "Saga - Chapitre 1"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Saga: Part 1 / Tome 02", "Saga Part 1 Tome 02"),
        ('a<b>c"d|e?f*g\\h', "a b c d e f g h"),
        ("  ..hidden..  ", "hidden"),
        ("", "book"),
        ("...", "book"),
        ("Épisode spécial", "Épisode spécial"),
    ],
)
def test_safe_filename(text: str, expected: str) -> None:
    assert safe_filename(text) == expected


def test_safe_filename_is_bounded() -> None:
    assert len(safe_filename("x" * 500)) == 120
    assert "/" not in safe_filename("../../etc/passwd")


def test_dedupe_key() -> None:
    assert dedupe_key(7, Kind.VOLUME, Decimal(2)) == "7:volume:2"


def test_routing_rules() -> None:
    small, big, limit = 2 * MB, 30 * MB, 24 * MB
    chapter = route(Kind.CHAPTER, small, limit)
    assert chapter.email and chapter.email_possible and chapter.library
    volume = route(Kind.VOLUME, small, limit)
    assert not volume.email and volume.email_possible and volume.library
    for kind in Kind:
        too_big = route(kind, big, limit)
        assert not too_big.email and not too_big.email_possible and too_big.library
    assert route(Kind.CHAPTER, limit, limit).email  # the limit itself fits
    assert not route(Kind.CHAPTER, 0, limit).email_possible
