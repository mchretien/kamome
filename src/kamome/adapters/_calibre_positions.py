# mypy: ignore-errors
# ruff: noqa: PTH123, T201 - plain script run by calibre's own Python
"""Run with ``calibre-debug``, not by kamome itself: prints where each page's
content starts in the KF8 text of an AZW3 file (the "positions" the Kindle
uses), read with calibre's own index parser."""

import json
import sys

from calibre.ebooks.mobi.reader.mobi6 import MobiReader
from calibre.ebooks.mobi.reader.mobi8 import Mobi8Reader
from calibre.utils.logging import Log

MARKER = "KAMOME-POSITIONS "


def main(path: str) -> None:
    log = Log(level=Log.ERROR)
    with open(path, "rb") as stream:
        mobi = MobiReader(stream, log)
    reader = Mobi8Reader(mobi, log)
    offset = mobi.kf8_boundary + 2 if mobi.kf8_type == "joint" else 1
    mobi.extract_text(offset=offset)
    reader.kf8_sections = mobi.sections[offset - 1 :]
    reader.read_indices()
    starts = {}
    for elem in reader.elems:
        known = starts.get(elem.file_number)
        starts[elem.file_number] = elem.insert_pos if known is None else min(known, elem.insert_pos)
    pages = [starts.get(file.file_number) for file in reader.files]
    print(MARKER + json.dumps({"skeletons": len(reader.files), "starts": pages}))


if __name__ == "__main__":
    main(sys.argv[-1])
