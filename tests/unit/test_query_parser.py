"""Exhaustive tests for the search-bar parser (FR + EN)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from kamome.domain.query import NumberRange, ParsedQuery, parse_query


def r(a: str, b: str | None = None) -> NumberRange:
    return NumberRange(Decimal(a), Decimal(b if b is not None else a))


CASES: list[tuple[str, ParsedQuery]] = [
    # Title only
    ("blue harbor", ParsedQuery("blue harbor")),
    ("  Blue   Harbor  ", ParsedQuery("Blue Harbor")),
    ("Kaiju No. 8", ParsedQuery("Kaiju No. 8")),
    ("Mob Psycho 100", ParsedQuery("Mob Psycho 100")),
    ("20th Century Boys", ParsedQuery("20th Century Boys")),
    ("Vinland Saga", ParsedQuery("Vinland Saga")),
    ("Paper Kite", ParsedQuery("Paper Kite")),
    ("L'Attaque des Titans", ParsedQuery("L'Attaque des Titans")),
    ("Re:Zero", ParsedQuery("Re:Zero")),
    ("", ParsedQuery("")),
    # Volumes, FR
    ("blue harbor t3", ParsedQuery("blue harbor", volumes=(r("3"),))),
    ("blue harbor T03", ParsedQuery("blue harbor", volumes=(r("3"),))),
    ("blue harbor t.3", ParsedQuery("blue harbor", volumes=(r("3"),))),
    ("blue harbor t 3", ParsedQuery("blue harbor", volumes=(r("3"),))),
    ("blue harbor tome 1", ParsedQuery("blue harbor", volumes=(r("1"),))),
    ("blue harbor tome1", ParsedQuery("blue harbor", volumes=(r("1"),))),
    ("blue harbor tome 1-3", ParsedQuery("blue harbor", volumes=(r("1", "3"),))),
    ("blue harbor tomes 1 - 3", ParsedQuery("blue harbor", volumes=(r("1", "3"),))),
    ("blue harbor tomes 1 à 3", ParsedQuery("blue harbor", volumes=(r("1", "3"),))),
    ("blue harbor tomes de 1 à 3", ParsedQuery("blue harbor", volumes=(r("1", "3"),))),
    ("blue harbor tomes 1 au 3", ParsedQuery("blue harbor", volumes=(r("1", "3"),))),
    ("blue harbor tomes 1,4,7", ParsedQuery("blue harbor", volumes=(r("1"), r("4"), r("7")))),
    ("blue harbor tomes 1, 4 et 7", ParsedQuery("blue harbor", volumes=(r("1"), r("4"), r("7")))),
    ("blue harbor tomes 1-3,5", ParsedQuery("blue harbor", volumes=(r("1", "3"), r("5")))),
    ("blue harbor tome n°5", ParsedQuery("blue harbor", volumes=(r("5"),))),
    ("blue harbor tome 3-1", ParsedQuery("blue harbor", volumes=(r("1", "3"),))),
    ("blue harbor tomes 2,1,2", ParsedQuery("blue harbor", volumes=(r("1"), r("2")))),
    ("blue harbor tomes 1-3,2-5", ParsedQuery("blue harbor", volumes=(r("1", "5"),))),
    ("tome 3 de blue harbor", ParsedQuery("blue harbor", volumes=(r("3"),))),
    ("vol 12", ParsedQuery("", volumes=(r("12"),))),
    # Volumes, EN
    ("blue harbor vol 12", ParsedQuery("blue harbor", volumes=(r("12"),))),
    ("blue harbor vol. 12", ParsedQuery("blue harbor", volumes=(r("12"),))),
    ("blue harbor Vol.12", ParsedQuery("blue harbor", volumes=(r("12"),))),
    ("blue harbor v12", ParsedQuery("blue harbor", volumes=(r("12"),))),
    ("blue harbor volume 2", ParsedQuery("blue harbor", volumes=(r("2"),))),
    ("blue harbor volumes 1 to 3", ParsedQuery("blue harbor", volumes=(r("1", "3"),))),
    ("blue harbor volumes 1 and 4", ParsedQuery("blue harbor", volumes=(r("1"), r("4")))),
    ("blue harbor vols 1 & 4", ParsedQuery("blue harbor", volumes=(r("1"), r("4")))),
    ("blue harbor volume #2", ParsedQuery("blue harbor", volumes=(r("2"),))),
    ("volume 3 of iron lantern", ParsedQuery("iron lantern", volumes=(r("3"),))),
    ("blue harbor - vol 3", ParsedQuery("blue harbor", volumes=(r("3"),))),
    ("blue harbor: tome 3", ParsedQuery("blue harbor", volumes=(r("3"),))),
    # Chapters, FR
    ("blue harbor ch 1170", ParsedQuery("blue harbor", chapters=(r("1170"),))),
    ("blue harbor ch1170", ParsedQuery("blue harbor", chapters=(r("1170"),))),
    ("blue harbor ch. 1170", ParsedQuery("blue harbor", chapters=(r("1170"),))),
    ("blue harbor c1170", ParsedQuery("blue harbor", chapters=(r("1170"),))),
    ("blue harbor chap 1170", ParsedQuery("blue harbor", chapters=(r("1170"),))),
    ("blue harbor chapitre 1043.5", ParsedQuery("blue harbor", chapters=(r("1043.5"),))),
    ("chapitre 1170-1172", ParsedQuery("", chapters=(r("1170", "1172"),))),
    (
        "blue harbor chapitres 1170 à 1172",
        ParsedQuery("blue harbor", chapters=(r("1170", "1172"),)),
    ),
    (
        "blue harbor chapitres 1, 3 et 5",
        ParsedQuery("blue harbor", chapters=(r("1"), r("3"), r("5"))),
    ),
    # Chapters, EN
    ("blue harbor chapter 1170", ParsedQuery("blue harbor", chapters=(r("1170"),))),
    ("blue harbor chapters 10-12", ParsedQuery("blue harbor", chapters=(r("10", "12"),))),
    ("blue harbor chapters 10 through 12", ParsedQuery("blue harbor", chapters=(r("10", "12"),))),
    ("blue harbor chapter 10..12", ParsedQuery("blue harbor", chapters=(r("10", "12"),))),
    ("chapter 5 of iron lantern", ParsedQuery("iron lantern", chapters=(r("5"),))),
    # Latest chapter
    ("iron lantern dernier chapitre", ParsedQuery("iron lantern", latest_chapter=True)),
    ("iron lantern Dernier Chapitre", ParsedQuery("iron lantern", latest_chapter=True)),
    ("iron lantern latest chapter", ParsedQuery("iron lantern", latest_chapter=True)),
    ("iron lantern last chapter", ParsedQuery("iron lantern", latest_chapter=True)),
    ("iron lantern chapitre le plus récent", ParsedQuery("iron lantern", latest_chapter=True)),
    ("The Last of the Wizards", ParsedQuery("The Last of the Wizards")),
    ("Le Dernier Vœu", ParsedQuery("Le Dernier Vœu")),
    # Both kinds
    ("blue harbor t3 ch 25", ParsedQuery("blue harbor", volumes=(r("3"),), chapters=(r("25"),))),
    # Keywords inside words are not keywords
    ("Tokyo Ghoul", ParsedQuery("Tokyo Ghoul")),
    ("Chihayafuru", ParsedQuery("Chihayafuru")),
    ("Volcano 3x", ParsedQuery("Volcano 3x")),
    ("Gantz t3x", ParsedQuery("Gantz t3x")),
    # Accents and case in keywords
    ("blue harbor TOME 2", ParsedQuery("blue harbor", volumes=(r("2"),))),
    ("blue harbor CHAPÎTRE 2", ParsedQuery("blue harbor", chapters=(r("2"),))),
    ("Des Mots tome 2", ParsedQuery("Des Mots", volumes=(r("2"),))),
    ("Dr. Stone t2", ParsedQuery("Dr. Stone", volumes=(r("2"),))),
]


@pytest.mark.parametrize(("text", "expected"), CASES, ids=[c[0] or "<empty>" for c in CASES])
def test_parse(text: str, expected: ParsedQuery) -> None:
    assert parse_query(text) == expected


def test_kind() -> None:
    assert parse_query("iron lantern").kind is None
    assert parse_query("iron lantern t1").kind == "volume"
    assert parse_query("iron lantern ch 3").kind == "chapter"
    assert parse_query("iron lantern dernier chapitre").kind == "chapter"
    assert parse_query("iron lantern t1 ch 3").kind == "volume"


def test_wants() -> None:
    q = parse_query("x chapitres 10-12, 20")
    assert q.wants_chapter(Decimal("10.5"))
    assert q.wants_chapter(Decimal(20))
    assert not q.wants_chapter(Decimal(13))
    assert parse_query("x t2-3").wants_volume(Decimal(3))


def test_range_str() -> None:
    assert str(r("1", "3")) == "1-3"
    assert str(r("1043.5")) == "1043.5"


def test_long_input_is_bounded() -> None:
    assert len(parse_query("a" * 5000).title) <= 200
