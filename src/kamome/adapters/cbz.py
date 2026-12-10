"""CBZ handling: merge chapter archives into one volume, in reading order."""

from __future__ import annotations

import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from xml.sax.saxutils import escape

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".jxl"})
MAX_ENTRY_BYTES = 200 * 1024 * 1024  # a single page above this is not a page


class CbzError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class ComicInfo:
    series: str
    title: str
    number: str = ""
    volume: str = ""
    language: str = ""

    def to_xml(self) -> str:
        fields = {
            "Title": self.title,
            "Series": self.series,
            "Number": self.number,
            "Volume": self.volume,
            "LanguageISO": self.language,
            "Manga": "YesAndRightToLeft",
        }
        body = "".join(f"  <{k}>{escape(v)}</{k}>\n" for k, v in fields.items() if v)
        return f'<?xml version="1.0" encoding="utf-8"?>\n<ComicInfo>\n{body}</ComicInfo>\n'


def natural_key(name: str) -> list[object]:
    """'page2' < 'page10'; case-insensitive; directories respected."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def page_entries(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    pages = []
    for info in archive.infolist():
        path = PurePosixPath(info.filename)
        if info.is_dir() or path.name.startswith(".") or "__MACOSX" in path.parts:
            continue
        if path.suffix.lower() in IMAGE_EXTENSIONS:
            pages.append(info)
    return sorted(pages, key=lambda i: natural_key(i.filename))


def merge_cbz(inputs: Sequence[Path], output: Path, info: ComicInfo | None = None) -> int:
    """Write the pages of ``inputs`` (in order) into ``output``. Returns the page count.

    Pages are renamed cCCCC_pPPPP.ext so every reader keeps the order, and are
    stored without recompression (images are already compressed).
    """
    if not inputs:
        raise CbzError("cbz.no_input")
    total = 0
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as out:
            for chapter_index, source in enumerate(inputs, start=1):
                try:
                    archive = zipfile.ZipFile(source)
                except (zipfile.BadZipFile, OSError) as exc:
                    raise CbzError("cbz.bad_archive", source.name) from exc
                with archive:
                    pages = page_entries(archive)
                    if not pages:
                        raise CbzError("cbz.empty_chapter", source.name)
                    for page_index, page in enumerate(pages, start=1):
                        if page.file_size > MAX_ENTRY_BYTES:
                            raise CbzError("cbz.page_too_large", page.filename)
                        suffix = PurePosixPath(page.filename).suffix.lower()
                        name = f"c{chapter_index:04d}_p{page_index:04d}{suffix}"
                        out.writestr(name, archive.read(page))
                        total += 1
            if info is not None:
                out.writestr("ComicInfo.xml", info.to_xml(), compress_type=zipfile.ZIP_DEFLATED)
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return total
