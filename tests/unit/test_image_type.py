from __future__ import annotations

import pytest

from kamome.web.routes.images import image_type

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 16
WEBP = b"RIFF\0\0\0\0WEBPVP8 " + b"\0" * 8


@pytest.mark.parametrize(
    ("content_type", "body", "expected"),
    [
        ("image/jpeg", JPEG, "image/jpeg"),
        ("image/png; charset=binary", b"", "image/png"),
        ("application/octet-stream", JPEG, "image/jpeg"),
        ("", WEBP, "image/webp"),
        ("binary/octet-stream", b"\x89PNG\r\n\x1a\n....", "image/png"),
        ("", b"\0\0\0\x1cftypavif", "image/avif"),
        ("text/html", b"<html>blocked</html>", None),
        ("image/svg+xml", b"<svg onload=alert(1)>", None),
        ("", b"", None),
    ],
)
def test_image_type(content_type: str, body: bytes, expected: str | None) -> None:
    assert image_type(content_type, body) == expected
