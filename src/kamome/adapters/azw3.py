"""EPUB -> AZW3, for copying books to a Kindle over USB.

A Kindle cannot open an EPUB copied over USB (only Send to Kindle converts
it). KCC builds native Kindle files with Amazon's kindlegen, which has no
Linux build and cannot be shipped, so the KCC EPUB is converted with
calibre's ``ebook-convert`` instead. The images are kept as KCC prepared them.

calibre keeps the cover, the right-to-left page order and the book type, but
leaves out two things kindlegen writes for a comic:

* the fixed-layout EXTH records (full-screen pages, panel view);
* the RESC record, a copy of the EPUB spine that tells the Kindle which page
  each part of the book is. Without it the Kindle counts "locations" from the
  amount of text, a few per image, instead of showing "page 12 of 213".

* the DATP record, where each page starts in the book's text;
* the "personal document" type (PDOC): calibre tags the book EBOK, which a
  Kindle may delete after going online when it was loaded over USB.

They are put back afterwards, from the package KCC wrote in the EPUB and the
page positions calibre's own parser reads in the converted book.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from kamome.logging_setup import get_logger

log = get_logger(__name__)

AZW3_MEDIA_TYPE = "application/vnd.amazon.ebook"

# EXTH record types (MobileRead wiki, "MOBI" page).
EXTH_FIXED_LAYOUT = 122
EXTH_ORIGINAL_RESOLUTION = 307
EXTH_RESOURCE_COUNT = 125
EXTH_DOC_TYPE = 501
PERSONAL_DOCUMENT = b"PDOC"

NULL_INDEX = 0xFFFFFFFF
# Record 0 fields (KF8 MOBI header) that hold record numbers: first non-text,
# first resource, FDST, FCIS, FLIS, NCX, fragment, skeleton, DATP, guide.
_INDEX_FIELDS = (0x50, 0x6C, 0xC0, 0xC8, 0xD0, 0xF4, 0xF8, 0xFC, 0x100, 0x104)
_FDST_FIELD = 0xC0
_DATP_FIELD = 0x100
_EOF_RECORD = b"\xe9\x8e\r\n"
_DATP_BLOCK = 16  # one absolute checkpoint every 16 page entries
_POSITIONS_SCRIPT = Path(__file__).with_name("_calibre_positions.py")
_POSITIONS_MARKER = "KAMOME-POSITIONS "
_SKELETON_FIELD = 0xFC

_RESOLUTION = re.compile(rb'name="original-resolution"\s+content="(\d+x\d+)"')
_OPF = "{http://www.idpf.org/2007/opf}"
_BASE32 = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
# Package metadata kindlegen copies into the RESC record.
_RESC_PROPERTIES = ("dcterms:modified", "rendition:spread", "rendition:layout")
_RESC_NAMES = ("cover", "ke-border-color", "ke-border-width")


class Azw3Error(RuntimeError):
    """The conversion failed; ``code`` is an i18n error key suffix."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _u32(data: bytes | bytearray, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "big")


def _records(book: bytes) -> list[bytes]:
    """The PDB records of a MOBI file."""
    if book[60:68] != b"BOOKMOBI":
        raise Azw3Error("azw3.invalid", "not a MOBI file")
    count = int.from_bytes(book[76:78], "big")
    if count < 2 or len(book) < 78 + 8 * count:
        raise Azw3Error("azw3.invalid", "truncated record table")
    offsets = [_u32(book, 78 + 8 * i) for i in range(count)] + [len(book)]
    if offsets != sorted(offsets) or offsets[0] < 78 + 8 * count:
        raise Azw3Error("azw3.invalid", "corrupt record table")
    return [book[offsets[i] : offsets[i + 1]] for i in range(count)]


def get_exth(book: bytes, kind: int) -> bytes | None:
    rec0 = _records(book)[0]
    exth_at = 16 + _u32(rec0, 20)
    if rec0[exth_at : exth_at + 4] != b"EXTH":
        return None
    pos = exth_at + 12
    for _ in range(_u32(rec0, exth_at + 8)):
        found, size = _u32(rec0, pos), _u32(rec0, pos + 4)
        if found == kind:
            return rec0[pos + 8 : pos + size]
        pos += max(size, 8)
    return None


def insert_record(book: bytes, index: int, data: bytes) -> bytes:
    """Insert a PDB record before record ``index``, renumbering the record 0
    fields that point at the records that move."""
    records = _records(book)
    if not 0 < index <= len(records):
        raise Azw3Error("azw3.invalid", "record index out of range")
    rec0 = bytearray(records[0])
    for field in _INDEX_FIELDS:
        value = _u32(rec0, field)
        if value != NULL_INDEX and value >= index:
            rec0[field : field + 4] = (value + 1).to_bytes(4, "big")
    records = [bytes(rec0), *records[1:index], data, *records[index:]]

    count = len(records)
    gap = book[78 + 8 * (count - 1) : _u32(book, 78)]  # padding before record 0
    header = bytearray(book[:78])
    header[68:72] = (2 * count - 1).to_bytes(4, "big")  # unique id seed
    header[76:78] = count.to_bytes(2, "big")
    table = bytearray()
    offset = 78 + 8 * count + len(gap)
    for i, record in enumerate(records):
        table += offset.to_bytes(4, "big") + (2 * i).to_bytes(4, "big")
        offset += len(record)
    return bytes(header) + bytes(table) + gap + b"".join(records)


def _base32(value: int) -> str:
    digits = ""
    while True:
        value, digit = divmod(value, 32)
        digits = _BASE32[digit] + digits
        if value == 0:
            return digits


def build_resc(opf: bytes) -> tuple[bytes, int] | None:
    """The RESC record kindlegen derives from the EPUB package: the fixed
    layout metadata and the spine, each page pointing at its skeleton (calibre
    writes one skeleton per spine item, in order). Returns the record and the
    number of pages, or None if the package has no spine."""
    try:
        package = ET.fromstring(opf)  # noqa: S314 - KCC's own output, local file
    except ET.ParseError:
        return None
    spine = package.find(f"{_OPF}spine")
    if spine is None:
        return None
    metas = []
    for meta in package.iter(f"{_OPF}meta"):
        prop, name = meta.get("property"), meta.get("name")
        if prop in _RESC_PROPERTIES:
            metas.append(f"<meta property={quoteattr(prop)}>{escape(meta.text or '')}</meta>")
        elif name in _RESC_NAMES:
            metas.append(
                f"<meta name={quoteattr(name)} content={quoteattr(meta.get('content', ''))}/>"
            )
    spine_attrs = "".join(
        f" {attr}={quoteattr(value)}"
        for attr in ("page-progression-direction", "toc")
        if (value := spine.get(attr))
    )
    pages = []
    for skelid, item in enumerate(spine.iter(f"{_OPF}itemref")):
        idref, linear = item.get("idref", ""), item.get("linear", "yes")
        attrs = f"idref={quoteattr(idref)} linear={quoteattr(linear)}"
        if properties := item.get("properties"):
            attrs += f" properties={quoteattr(properties)}"
        pages.append(f'<itemref {attrs} skelid="{skelid}"/>')
    if not pages:
        return None
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<metadata xmlns:opf="http://www.idpf.org/2007/opf" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns="http://www.idpf.org/2007/opf">'
        f"{''.join(metas)}</metadata><spine{spine_attrs}>{''.join(pages)}</spine>"
    ).encode()
    params = f"size={_base32(len(xml))}&version=1&type=1".encode()
    header = b"RESC" + (16).to_bytes(4, "big") + (1).to_bytes(4, "big")
    return header + len(params).to_bytes(4, "big") + params + xml, len(pages)


def skeleton_count(book: bytes) -> int | None:
    records = _records(book)
    index = _u32(records[0], _SKELETON_FIELD)
    if index >= len(records) or records[index][:4] != b"INDX":
        return None
    return _u32(records[index], 36)  # total entries


def add_page_map(book: bytes, opf: bytes) -> bytes:
    """Add the RESC record (and count it as a resource), placed after the last
    resource like kindlegen does. Left out when the pages do not match the
    book's skeletons: a wrong map is worse than none."""
    built = build_resc(opf)
    if built is None or any(r[:4] == b"RESC" for r in _records(book)):
        return book
    resc, pages = built
    skeletons = skeleton_count(book)
    fdst = _u32(_records(book)[0], _FDST_FIELD)
    if skeletons != pages or fdst == NULL_INDEX:
        log.warning("azw3.no_page_map", pages=pages, skeletons=skeletons)
        return book
    resources = get_exth(book, EXTH_RESOURCE_COUNT)
    if resources is not None:
        count = int.from_bytes(resources, "big") + 1
        book = set_exth(book, {EXTH_RESOURCE_COUNT: count.to_bytes(4, "big")})
    return insert_record(book, fdst, resc)


def set_exth(book: bytes, records: dict[int, bytes]) -> bytes:
    """Return ``book`` (a MOBI/AZW3 file) with the given EXTH records set.

    Existing records of the same types are replaced. Record 0 grows or
    shrinks, so the offsets of the following PDB records are shifted.
    """
    count = len(_records(book))
    table_end = 78 + 8 * count
    offsets = [_u32(book, 78 + 8 * i) for i in range(count)]
    start, end = offsets[0], offsets[1]
    rec0 = book[start:end]
    if rec0[16:20] != b"MOBI":
        raise Azw3Error("azw3.invalid", "no MOBI header")
    exth_at = 16 + _u32(rec0, 20)
    if rec0[exth_at : exth_at + 4] != b"EXTH":
        raise Azw3Error("azw3.invalid", "no EXTH header")
    old_len = _u32(rec0, exth_at + 4)
    old_end = exth_at + old_len + (-old_len) % 4

    items: list[tuple[int, bytes]] = []
    pos = exth_at + 12
    for _ in range(_u32(rec0, exth_at + 8)):
        kind, size = _u32(rec0, pos), _u32(rec0, pos + 4)
        if size < 8 or pos + size > old_end:
            raise Azw3Error("azw3.invalid", "corrupt EXTH record")
        if kind not in records:
            items.append((kind, rec0[pos + 8 : pos + size]))
        pos += size
    items += sorted(records.items())

    body = b"".join(
        kind.to_bytes(4, "big") + (len(value) + 8).to_bytes(4, "big") + value
        for kind, value in items
    )
    new_len = 12 + len(body)
    block = b"EXTH" + new_len.to_bytes(4, "big") + len(items).to_bytes(4, "big") + body
    block += b"\0" * ((-new_len) % 4)
    new_rec0 = bytearray(rec0[:exth_at] + block + rec0[old_end:])
    delta = len(new_rec0) - len(rec0)

    # The full title is stored after the EXTH block; its offset is in record 0.
    name_at = _u32(rec0, 84)
    if name_at >= old_end:
        new_rec0[84:88] = (name_at + delta).to_bytes(4, "big")

    table = bytearray(book[78:table_end])
    for i in range(1, count):
        table[8 * i : 8 * i + 4] = (offsets[i] + delta).to_bytes(4, "big")
    return book[:78] + bytes(table) + book[table_end:start] + bytes(new_rec0) + book[end:]


def set_field(book: bytes, offset: int, value: int) -> bytes:
    """Overwrite a 4-byte field of record 0 (same size, nothing moves)."""
    start = _u32(book, 78) + offset
    return book[:start] + value.to_bytes(4, "big") + book[start + 4 :]


def build_datp(starts: list[int]) -> bytes | None:
    """The DATP record kindlegen writes: where each page's content starts in
    the text, as 16-bit steps from one page to the next, with an absolute
    checkpoint every 16 steps. None if the positions cannot be encoded."""
    entries = [0] + [b - a for a, b in zip([0, *starts], starts, strict=False)]
    if not starts or any(not 0 <= step <= 0xFFFF for step in entries):
        return None
    checkpoints = [sum(entries[:i]) for i in range(0, len(entries), _DATP_BLOCK)]
    record = b"DATP" + (13).to_bytes(4, "big") + b"\x01\x04"
    record += len(entries).to_bytes(2, "big") + b"\x02" + sum(entries).to_bytes(4, "big")
    record += b"".join(c.to_bytes(4, "big") for c in checkpoints)
    record += b"".join(step.to_bytes(2, "big") for step in entries)
    return record + b"\0" * ((-len(record)) % 4)


def add_positions(book: bytes, starts: list[int]) -> bytes:
    """Add the DATP record after the other trailing records, before the end
    marker, and point record 0 at it."""
    records = _records(book)
    if _u32(records[0], _DATP_FIELD) != NULL_INDEX or any(r[:4] == b"DATP" for r in records):
        return book
    skeletons = skeleton_count(book)
    datp = build_datp(starts)
    if datp is None or skeletons != len(starts):
        log.warning("azw3.no_positions", pages=len(starts), skeletons=skeletons)
        return book
    index = len(records) - 1 if records[-1] == _EOF_RECORD else len(records)
    return set_field(insert_record(book, index, datp), _DATP_FIELD, index)


def parse_positions(output: str) -> list[int] | None:
    """Page starts printed by the calibre helper script, if complete."""
    for line in reversed(output.splitlines()):
        if line.startswith(_POSITIONS_MARKER):
            try:
                starts = json.loads(line.removeprefix(_POSITIONS_MARKER))["starts"]
            except (ValueError, KeyError, TypeError):
                return None
            if isinstance(starts, list) and starts and all(isinstance(s, int) for s in starts):
                return starts
            return None
    return None


def package_document(epub: Path) -> bytes | None:
    """The OPF file of an EPUB."""
    try:
        with zipfile.ZipFile(epub) as archive:
            for name in archive.namelist():
                if name.endswith(".opf"):
                    return archive.read(name)
    except (OSError, zipfile.BadZipFile):
        return None
    return None


def original_resolution(epub: Path) -> bytes | None:
    """The page size KCC wrote in the EPUB package ("1272x1696")."""
    opf = package_document(epub)
    match = _RESOLUTION.search(opf) if opf else None
    return match.group(1) if match else None


def _finish(converted: Path, epub: Path, target: Path, starts: list[int] | None) -> int:
    opf = package_document(epub) or b""
    records = {EXTH_FIXED_LAYOUT: b"true", EXTH_DOC_TYPE: PERSONAL_DOCUMENT}
    if match := _RESOLUTION.search(opf):
        records[EXTH_ORIGINAL_RESOLUTION] = match.group(1)
    patched = set_exth(converted.read_bytes(), records)
    if opf:
        patched = add_page_map(patched, opf)
    if starts:
        patched = add_positions(patched, starts)
    partial = target.with_name(target.name + ".part")
    partial.write_bytes(patched)
    partial.replace(target)
    return len(patched)


class Azw3Converter:
    def __init__(self, command: str = "ebook-convert", timeout: float = 600) -> None:
        self.command = command
        # calibre-debug ships next to ebook-convert.
        self.debug_command = (
            str(Path(command).with_name("calibre-debug")) if "/" in command else "calibre-debug"
        )
        self.timeout = timeout
        # calibre is memory hungry: one conversion at a time.
        self._slot = asyncio.Semaphore(1)

    @property
    def available(self) -> bool:
        return shutil.which(self.command) is not None

    async def convert(self, epub: Path, target: Path) -> Path:
        """Write ``target`` (.azw3) from ``epub``; atomic, so a half-written
        file is never served."""
        async with self._slot:
            with tempfile.TemporaryDirectory(prefix="kamome-azw3-") as tmp:
                out = Path(tmp) / "book.azw3"
                env = {**os.environ, "CALIBRE_CONFIG_DIRECTORY": str(Path(tmp) / "config")}
                code, _, stderr = await self._run(
                    env, self.command, str(epub), str(out), "--no-inline-toc"
                )
                if code != 0 or not out.is_file():
                    tail = stderr.strip().splitlines()[-1:]
                    raise Azw3Error("azw3.failed", " ".join(tail))
                starts = await self._positions(env, out)
                size = await asyncio.to_thread(_finish, out, epub, target, starts)
        log.info("azw3.converted", file=target.name, size=size, pages=len(starts or []))
        return target

    async def _positions(self, env: dict[str, str], book: Path) -> list[int] | None:
        """Page starts, read by calibre; without them the book is still
        valid, the Kindle just counts locations instead of pages."""
        try:
            code, stdout, _ = await self._run(
                env, self.debug_command, str(_POSITIONS_SCRIPT), str(book)
            )
        except Azw3Error as exc:
            log.warning("azw3.positions_failed", error=exc.detail)
            return None
        starts = parse_positions(stdout) if code == 0 else None
        if starts is None:
            log.warning("azw3.positions_failed", error=f"exit {code}")
        return starts

    async def _run(self, env: dict[str, str], *args: str) -> tuple[int, str, str]:
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except OSError as exc:
            raise Azw3Error("azw3.unavailable", str(exc)) from exc
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), self.timeout)
        except TimeoutError as exc:
            process.kill()
            await process.wait()
            raise Azw3Error("azw3.failed", "timeout") from exc
        return (
            process.returncode or 0,
            stdout.decode(errors="replace"),
            stderr.decode(errors="replace"),
        )
