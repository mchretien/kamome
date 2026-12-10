"""Patching of calibre's AZW3 output: fixed-layout EXTH records and the RESC
page map kindlegen writes for comics."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from kamome.adapters.azw3 import (
    EXTH_FIXED_LAYOUT,
    EXTH_ORIGINAL_RESOLUTION,
    NULL_INDEX,
    Azw3Error,
    add_page_map,
    add_positions,
    build_datp,
    build_resc,
    get_exth,
    insert_record,
    original_resolution,
    parse_positions,
    set_exth,
)

MOBI_HEADER_LEN = 264
INDEX_FIELDS = (0x50, 0x6C, 0xC0, 0xC8, 0xD0, 0xF4, 0xF8, 0xFC, 0x100, 0x104)


def _u32(n: int) -> bytes:
    return n.to_bytes(4, "big")


def build_mobi(
    records: list[tuple[int, bytes]],
    title: bytes = b"Sample Saga - Tome 01",
    extra: tuple[bytes, ...] = (b"first content record",),
    fields: dict[int, int] | None = None,
) -> bytes:
    body = b"".join(_u32(kind) + _u32(len(value) + 8) + value for kind, value in records)
    exth_len = 12 + len(body)
    exth = b"EXTH" + _u32(exth_len) + _u32(len(records)) + body + b"\0" * ((-exth_len) % 4)
    header = bytearray(16 + MOBI_HEADER_LEN)
    header[16:20] = b"MOBI"
    header[20:24] = _u32(MOBI_HEADER_LEN)
    header[0x80:0x84] = _u32(0x50)  # EXTH present
    name_at = len(header) + len(exth)
    header[84:88] = _u32(name_at)
    header[88:92] = _u32(len(title))
    for offset in INDEX_FIELDS:
        header[offset : offset + 4] = _u32((fields or {}).get(offset, NULL_INDEX))
    rec0 = bytes(header) + exth + title + b"\0" * ((-len(title)) % 4 + 4)
    recs = [rec0, *extra]
    start = 78 + 8 * len(recs) + 2
    pdb = bytearray(78)
    pdb[60:68] = b"BOOKMOBI"
    pdb[76:78] = len(recs).to_bytes(2, "big")
    table = b""
    for i, rec in enumerate(recs):
        table += _u32(start) + _u32(2 * i)
        start += len(rec)
    return bytes(pdb) + table + b"\0\0" + b"".join(recs)


def records_of(book: bytes) -> list[bytes]:
    count = int.from_bytes(book[76:78], "big")
    offsets = [int.from_bytes(book[78 + 8 * i : 82 + 8 * i], "big") for i in range(count)]
    return [book[a:b] for a, b in zip(offsets, [*offsets[1:], len(book)], strict=True)]


def field(book: bytes, offset: int) -> int:
    return int.from_bytes(records_of(book)[0][offset : offset + 4], "big")


def read(book: bytes) -> tuple[dict[int, bytes], bytes, bytes]:
    start = int.from_bytes(book[78:82], "big")
    second = int.from_bytes(book[86:90], "big")
    rec0 = book[start:second]
    exth_at = 16 + int.from_bytes(rec0[20:24], "big")
    found: dict[int, bytes] = {}
    pos = exth_at + 12
    for _ in range(int.from_bytes(rec0[exth_at + 8 : exth_at + 12], "big")):
        kind = int.from_bytes(rec0[pos : pos + 4], "big")
        size = int.from_bytes(rec0[pos + 4 : pos + 8], "big")
        found[kind] = rec0[pos + 8 : pos + size]
        pos += size
    name_at = int.from_bytes(rec0[84:88], "big")
    name_len = int.from_bytes(rec0[88:92], "big")
    return found, rec0[name_at : name_at + name_len], book[second:]


OPF = b"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:title>Sample Saga - Tome 01</dc:title>
<meta name="cover" content="cover"/>
<meta name="book-type" content="comic"/>
<meta property="rendition:layout">pre-paginated</meta>
</metadata>
<spine page-progression-direction="rtl" toc="ncx">
<itemref idref="page-1" linear="yes" properties="page-spread-right"/>
<itemref idref="page-2" properties="page-spread-left"/>
</spine>
</package>"""


def skeleton_index(total: int) -> bytes:
    return b"INDX" + bytes(32) + _u32(total) + bytes(8)


def test_fixed_layout_records_are_added_without_breaking_the_book() -> None:
    book = build_mobi([(501, b"EBOK"), (527, b"rtl")])
    patched = set_exth(book, {EXTH_FIXED_LAYOUT: b"true", EXTH_ORIGINAL_RESOLUTION: b"1272x1696"})
    records, title, rest = read(patched)
    assert records == {501: b"EBOK", 527: b"rtl", 122: b"true", 307: b"1272x1696"}
    assert title == b"Sample Saga - Tome 01"
    assert rest == b"first content record"


def test_existing_records_are_replaced_and_patching_is_idempotent() -> None:
    book = build_mobi([(122, b"false"), (525, b"horizontal-rl")])
    once = set_exth(book, {EXTH_FIXED_LAYOUT: b"true"})
    assert read(once)[0] == {525: b"horizontal-rl", 122: b"true"}
    assert set_exth(once, {EXTH_FIXED_LAYOUT: b"true"}) == once


@pytest.mark.parametrize("data", [b"", b"x" * 200, bytes(78) + b"BOOKMOBI"])
def test_non_mobi_input_is_rejected(data: bytes) -> None:
    with pytest.raises(Azw3Error):
        set_exth(data, {EXTH_FIXED_LAYOUT: b"true"})


def test_original_resolution_is_read_from_the_kcc_package(tmp_path: Path) -> None:
    epub = tmp_path / "book.epub"
    with zipfile.ZipFile(epub, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "OEBPS/content.opf",
            '<metadata><meta name="original-resolution" content="1264x1680"/></metadata>',
        )
    assert original_resolution(epub) == b"1264x1680"
    assert original_resolution(tmp_path / "missing.epub") is None


def test_resc_lists_every_page_with_its_skeleton() -> None:
    built = build_resc(OPF)
    assert built is not None
    record, pages = built
    assert pages == 2
    assert record.startswith(b"RESC" + _u32(16) + _u32(1))
    params_len = int.from_bytes(record[12:16], "big")
    params = record[16 : 16 + params_len].decode()
    xml = record[16 + params_len :]
    assert int(params.split("&")[0].removeprefix("size="), 32) == len(xml)
    assert params.endswith("&version=1&type=1")
    assert b'<meta property="rendition:layout">pre-paginated</meta>' in xml
    assert b'<meta name="cover" content="cover"/>' in xml
    assert b"book-type" not in xml
    assert b'<spine page-progression-direction="rtl" toc="ncx">' in xml
    assert (
        b'<itemref idref="page-1" linear="yes" properties="page-spread-right" skelid="0"/>'
        b'<itemref idref="page-2" linear="yes" properties="page-spread-left" skelid="1"/>'
    ) in xml
    assert build_resc(b"<package/>") is None
    assert build_resc(b"not xml") is None


def test_inserted_record_moves_the_records_after_it() -> None:
    book = build_mobi(
        [(125, _u32(1))],
        extra=(b"text", b"image", b"FDST....", b"FLIS....", b"\xe9\x8e\r\n"),
        fields={0x6C: 2, 0xC0: 3, 0xD0: 4, 0xFC: 1},
    )
    patched = insert_record(book, 3, b"RESC new")
    assert [r[:4] for r in records_of(patched)[1:]] == [
        b"text",
        b"imag",
        b"RESC",
        b"FDST",
        b"FLIS",
        b"\xe9\x8e\r\n",
    ]
    assert (field(patched, 0x6C), field(patched, 0xC0), field(patched, 0xD0)) == (2, 4, 5)
    assert field(patched, 0xFC) == 1
    assert field(patched, 0x104) == NULL_INDEX
    assert int.from_bytes(patched[68:72], "big") == 2 * 7 - 1
    assert read(patched)[1] == b"Sample Saga - Tome 01"


def test_page_map_is_added_only_when_pages_match_the_skeletons() -> None:
    def book(skeletons: int) -> bytes:
        return build_mobi(
            [(125, _u32(1)), (122, b"true")],
            extra=(b"text", skeleton_index(skeletons), b"image", b"FDST....", b"\xe9\x8e\r\n"),
            fields={0x6C: 3, 0xC0: 4, 0xFC: 2},
        )

    patched = add_page_map(book(2), OPF)
    recs = records_of(patched)
    assert recs[4][:4] == b"RESC" and recs[5][:4] == b"FDST"
    assert field(patched, 0xC0) == 5
    assert get_exth(patched, 125) == _u32(2)
    assert get_exth(patched, 122) == b"true"
    assert add_page_map(patched, OPF) == patched  # already there
    assert add_page_map(book(3), OPF) == book(3)  # mismatch: left out


def test_datp_matches_kindlegen_layout() -> None:
    # Page starts of a KCC book as kindlegen encodes them (values from a real file).
    starts = [346 + 590 * i for i in range(20)]
    record = build_datp(starts)
    assert record is not None
    assert record[:13] == b"DATP" + _u32(13) + b"\x01\x04" + (21).to_bytes(2, "big") + b"\x02"
    entries = [0, 346] + [590] * 19
    assert int.from_bytes(record[13:17], "big") == sum(entries) == starts[-1]
    checkpoints = [int.from_bytes(record[17 + 4 * k : 21 + 4 * k], "big") for k in range(2)]
    assert checkpoints == [0, sum(entries[:16])]
    steps = record[25 : 25 + 2 * 21]
    assert [int.from_bytes(steps[i : i + 2], "big") for i in range(0, 42, 2)] == entries
    assert len(record) % 4 == 0
    assert build_datp([]) is None
    assert build_datp([10, 5]) is None  # going backwards
    assert build_datp([0x10000 + 5]) is None  # step too big for 16 bits


def test_positions_record_goes_before_the_end_marker() -> None:
    book = build_mobi(
        [(125, _u32(1))],
        extra=(b"text", skeleton_index(2), b"image", b"FDST....", b"FCIS....", b"\xe9\x8e\r\n"),
        fields={0x6C: 3, 0xC0: 4, 0xC8: 5, 0xFC: 2},
    )
    patched = add_positions(book, [300, 900])
    recs = records_of(patched)
    assert [r[:4] for r in recs[4:]] == [b"FDST", b"FCIS", b"DATP", b"\xe9\x8e\r\n"]
    assert field(patched, 0x100) == 6
    assert (field(patched, 0xC0), field(patched, 0xC8)) == (4, 5)
    assert add_positions(patched, [300, 900]) == patched
    assert add_positions(book, [300]) == book  # one page short: left out


def test_positions_are_read_from_the_helper_output() -> None:
    noise = "calibre warning\n"
    assert parse_positions(noise + 'KAMOME-POSITIONS {"skeletons": 2, "starts": [3, 9]}\n') == [
        3,
        9,
    ]
    assert parse_positions('KAMOME-POSITIONS {"starts": [3, null]}') is None
    assert parse_positions("KAMOME-POSITIONS not json") is None
    assert parse_positions(noise) is None
