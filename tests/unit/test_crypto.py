from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from kamome.adapters.crypto import (
    InvalidToken,
    SecretBox,
    hash_token,
    load_or_create_key,
    new_token,
)


def test_key_is_created_once(tmp_path: Path) -> None:
    path = tmp_path / "secret.key"
    first = load_or_create_key(path)
    assert load_or_create_key(path) == first


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_key_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / "secret.key"
    load_or_create_key(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_secret_box_roundtrip(tmp_path: Path) -> None:
    box = SecretBox(load_or_create_key(tmp_path / "k"))
    token = box.encrypt("app-password")
    assert "app-password" not in token
    assert box.decrypt(token) == "app-password"
    assert "hidden" in repr(box)


def test_secret_box_rejects_other_key(tmp_path: Path) -> None:
    token = SecretBox(load_or_create_key(tmp_path / "a")).encrypt("x")
    with pytest.raises(InvalidToken):
        SecretBox(load_or_create_key(tmp_path / "b")).decrypt(token)


def test_tokens() -> None:
    a, b = new_token(), new_token()
    assert a != b and len(a) >= 43
    assert hash_token(a) == hash_token(a) != hash_token(b)
