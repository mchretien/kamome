"""Merging chapter CBZ files into one volume."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from kamome.adapters.cbz import CbzError, ComicInfo, merge_cbz, natural_key
from tests.fakes import PNG_1PX


def write_cbz(path: Path, names: list[str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, PNG_1PX if not name.endswith("/") else b"")
    return path


def test_natural_order() -> None:
    names = ["p10.jpg", "p2.jpg", "p1.jpg", "P3.jpg"]
    assert sorted(names, key=natural_key) == ["p1.jpg", "p2.jpg", "P3.jpg", "p10.jpg"]


def test_merge_keeps_reading_order(tmp_path: Path) -> None:
    first = write_cbz(tmp_path / "a.cbz", ["10.png", "2.png", "1.png"])
    second = write_cbz(
        tmp_path / "b.cbz",
        ["sub/", "sub/01.jpg", "__MACOSX/._01.jpg", ".hidden.png", "notes.txt", "sub/02.webp"],
    )
    out = tmp_path / "out" / "volume.cbz"
    info = ComicInfo(series="Saga & Co", title="Saga - Tome 01", volume="1", language="fr")
    assert merge_cbz([first, second], out, info) == 5
    with zipfile.ZipFile(out) as archive:
        names = archive.namelist()
        xml = archive.read("ComicInfo.xml").decode()
        stored = archive.getinfo("c0001_p0001.png").compress_type
    assert names == [
        "c0001_p0001.png",
        "c0001_p0002.png",
        "c0001_p0003.png",
        "c0002_p0001.jpg",
        "c0002_p0002.webp",
        "ComicInfo.xml",
    ]
    assert stored == zipfile.ZIP_STORED
    assert "<Series>Saga &amp; Co</Series>" in xml
    assert "<Manga>YesAndRightToLeft</Manga>" in xml
    assert "<Number>" not in xml  # empty fields are left out


def test_merge_without_input(tmp_path: Path) -> None:
    with pytest.raises(CbzError) as err:
        merge_cbz([], tmp_path / "x.cbz")
    assert err.value.code == "cbz.no_input"


def test_bad_archive_leaves_nothing(tmp_path: Path) -> None:
    good = write_cbz(tmp_path / "a.cbz", ["1.png"])
    bad = tmp_path / "b.cbz"
    bad.write_bytes(b"not a zip")
    out = tmp_path / "out.cbz"
    with pytest.raises(CbzError) as err:
        merge_cbz([good, bad], out)
    assert err.value.code == "cbz.bad_archive"
    assert not out.exists()


def test_chapter_without_images(tmp_path: Path) -> None:
    empty = write_cbz(tmp_path / "a.cbz", ["readme.txt"])
    with pytest.raises(CbzError) as err:
        merge_cbz([empty], tmp_path / "out.cbz")
    assert err.value.code == "cbz.empty_chapter"
