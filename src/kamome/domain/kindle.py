"""Kindle-related rules (pure): addresses, KCC device profiles, size routing limits."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

KINDLE_ADDRESS = re.compile(r"^[A-Za-z0-9._%+\-]+@kindle\.com$", re.IGNORECASE)

# Amazon accepts up to 50 MB per Send-to-Kindle e-mail; providers cap lower.
# Gmail's SMTP server advertises SIZE 35882577 (encoded message), which fits a
# ~25 MB attachment once base64 adds its 4/3 overhead, hence the 24 MB default.
# The SMTP adapter also checks the server's advertised SIZE before sending.
AMAZON_MAX_MB: Final = 50
DEFAULT_MAX_ATTACHMENT_MB: Final = 24


def is_kindle_address(value: str) -> bool:
    return bool(KINDLE_ADDRESS.fullmatch(value.strip()))


@dataclass(frozen=True, slots=True)
class DeviceProfile:
    code: str  # KCC ``--profile`` value
    label: str
    width: int
    height: int


# Kindle profiles from KCC (kindlecomicconverter/image.py, pinned commit).
# Labels describe the hardware; KCC's own label is kept in the comment.
KINDLE_PROFILES: Final[tuple[DeviceProfile, ...]] = (
    DeviceProfile("KPW6", "Kindle Paperwhite (2024, 12th gen)", 1272, 1696),  # "Paperwhite 6"
    DeviceProfile("KCS", "Kindle Colorsoft", 1272, 1696),
    DeviceProfile("KPW5", "Kindle Paperwhite 5 / Signature Edition (2021)", 1236, 1648),
    DeviceProfile("K11", "Kindle (11th gen, 2022 / 2024)", 1072, 1448),
    DeviceProfile("KO", "Kindle Oasis 2 / 3", 1264, 1680),
    DeviceProfile("KPW34", "Kindle Paperwhite 3 / 4 / Oasis 1", 1072, 1448),
    DeviceProfile("KV", "Kindle Voyage", 1072, 1448),
    DeviceProfile("K810", "Kindle 8 / 10", 600, 800),
    DeviceProfile("KPW", "Kindle Paperwhite 1 / 2", 758, 1024),
    DeviceProfile("KS", "Kindle Scribe 1 / 2", 1860, 2480),
    DeviceProfile("KS3", "Kindle Scribe 3", 1986, 2648),
    DeviceProfile("KSCS", "Kindle Scribe Colorsoft", 1986, 2648),
)
DEFAULT_PROFILE: Final = "KPW6"
PROFILE_CODES: Final = frozenset(p.code for p in KINDLE_PROFILES)


def attachment_limit_bytes(max_attachment_mb: int) -> int:
    """Largest file we try to e-mail, capped by Amazon's own limit."""
    return min(max_attachment_mb, AMAZON_MAX_MB) * 1024 * 1024
