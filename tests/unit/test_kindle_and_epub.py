from __future__ import annotations

import io
import zipfile

import pytest

from kamome.adapters.epub_sample import build_test_epub
from kamome.domain import kindle
from kamome.services.kindle_mail import kindle_message


@pytest.mark.parametrize(
    ("address", "ok"),
    [
        ("reader_42@kindle.com", True),
        ("Reader.Name@Kindle.com", True),
        (" reader@kindle.com ", True),
        ("reader@gmail.com", False),
        ("reader@kindle.com.evil.example", False),
        ("@kindle.com", False),
        ("reader@free.kindle.com", False),
    ],
)
def test_kindle_address(address: str, ok: bool) -> None:
    assert kindle.is_kindle_address(address) is ok


def test_default_profile_is_known() -> None:
    assert kindle.DEFAULT_PROFILE in kindle.PROFILE_CODES
    assert len(kindle.PROFILE_CODES) == len(kindle.KINDLE_PROFILES)


def test_attachment_limit_is_capped_by_amazon() -> None:
    assert kindle.attachment_limit_bytes(24) == 24 * 1024 * 1024
    assert kindle.attachment_limit_bytes(80) == 50 * 1024 * 1024


def test_test_epub_structure() -> None:
    data = build_test_epub(title="Hello & <you>", body="Body", lang="fr")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        assert names[0] == "mimetype"
        assert zf.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"
        assert "META-INF/container.xml" in names
        opf = zf.read("OEBPS/content.opf").decode()
        assert "Hello &amp; &lt;you&gt;" in opf
        assert 'xml:lang="fr"' in opf


def test_kindle_message_has_epub_attachment() -> None:
    message = kindle_message(
        sender="me@example.org", to="r@kindle.com", filename="a.epub", data=b"PK", subject="s"
    )
    attachments = list(message.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_content_type() == "application/epub+zip"
    assert attachments[0].get_filename() == "a.epub"
