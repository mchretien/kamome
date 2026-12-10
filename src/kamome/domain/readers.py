"""E-readers kamome prepares books for (pure): Kindle or Kobo, one at a time.

KCC sizes the pages for the chosen model. A Kobo book is the same EPUB under
a ``.kepub.epub`` name (KCC itself only changes the extension), which makes
the Kobo open it with its faster reader.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Final

from kamome.domain.kindle import DeviceProfile

KINDLE: Final = "kindle"
KOBO: Final = "kobo"
READERS: Final = (KINDLE, KOBO)
DEFAULT_READER: Final = KINDLE

# Kobo profiles from KCC (kindlecomicconverter/image.py, pinned commit),
# newest first. KCC's own label is kept in the comment where it differs.
KOBO_PROFILES: Final[tuple[DeviceProfile, ...]] = (
    DeviceProfile("KoLC", "Kobo Libra Colour", 1264, 1680),
    DeviceProfile("KoCC", "Kobo Clara Colour", 1072, 1448),
    DeviceProfile("KoC", "Kobo Clara HD / Clara 2E / Clara BW", 1072, 1448),
    DeviceProfile("KoL", "Kobo Libra H2O / Libra 2", 1264, 1680),
    DeviceProfile("KoS", "Kobo Sage", 1440, 1920),
    DeviceProfile("KoE", "Kobo Elipsa / Elipsa 2E", 1404, 1872),  # "Kobo Elipsa"
    DeviceProfile("KoF", "Kobo Forma", 1440, 1920),
    DeviceProfile("KoN", "Kobo Nia", 758, 1024),
    DeviceProfile("KoAO", "Kobo Aura ONE", 1404, 1872),
    DeviceProfile("KoAH2O", "Kobo Aura H2O", 1080, 1430),
    DeviceProfile("KoAHD", "Kobo Aura HD", 1080, 1440),
    DeviceProfile("KoA", "Kobo Aura", 758, 1024),
    DeviceProfile("KoGHD", "Kobo Glo HD", 1072, 1448),
    DeviceProfile("KoG", "Kobo Glo", 768, 1024),
    DeviceProfile("KoMT", "Kobo Mini / Touch", 600, 800),
)
DEFAULT_KOBO_PROFILE: Final = "KoC"
KOBO_PROFILE_CODES: Final = frozenset(p.code for p in KOBO_PROFILES)


def kobo_filename(epub_name: str) -> str:
    """'Saga - Tome 03.epub' -> 'Saga - Tome 03.kepub.epub'."""
    path = PurePosixPath(epub_name)
    stem = path.stem.removesuffix(".kepub")
    return f"{stem}.kepub.epub"
