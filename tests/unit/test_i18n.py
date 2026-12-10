from __future__ import annotations

import pytest

from kamome.web.i18n import SUPPORTED, messages, negotiate, translate


@pytest.mark.parametrize(
    ("cookie", "header", "expected"),
    [
        (None, None, "en"),
        (None, "fr-FR,fr;q=0.9,en;q=0.8", "fr"),
        (None, "de-DE,de;q=0.9,fr;q=0.5", "fr"),
        (None, "en;q=0.3,fr;q=0.7", "fr"),
        (None, "fr;q=0,en", "en"),
        (None, "de, es", "en"),
        (None, "fr;q=abc,en;q=0.5", "en"),
        ("en", "fr-FR", "en"),
        ("FR", None, "fr"),
        ("xx", "fr", "fr"),
    ],
)
def test_negotiate(cookie: str | None, header: str | None, expected: str) -> None:
    assert negotiate(cookie, header) == expected


def test_catalogues_have_identical_keys() -> None:
    keys = {lang: set(messages(lang)) for lang in SUPPORTED}
    assert keys["fr"] == keys["en"]


def test_missing_key_falls_back_to_key() -> None:
    assert translate("fr", "does.not.exist") == "does.not.exist"
