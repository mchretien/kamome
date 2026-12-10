from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from kamome.config import InfraSettings, adopt_legacy_db, adopt_legacy_env


def make(**env: str) -> InfraSettings:
    return InfraSettings(**env)  # type: ignore[arg-type]


def test_defaults_are_local() -> None:
    s = make()
    assert s.public_url == "http://localhost:8080"
    assert s.rp_id == "localhost"
    assert s.origin == "http://localhost:8080"
    assert not s.is_https


def test_app_port_changes_local_url() -> None:
    assert make(APP_PORT="9000").public_url == "http://localhost:9000"


def test_domain_implies_https() -> None:
    s = make(DOMAIN="manga.example.org")
    assert s.public_url == "https://manga.example.org"
    assert s.rp_id == "manga.example.org"
    assert s.is_https


def test_public_url_wins_and_is_normalised() -> None:
    s = make(DOMAIN="ignored.example.org", PUBLIC_URL="https://books.example.org:8443/")
    assert s.public_url == "https://books.example.org:8443"
    assert s.rp_id == "books.example.org"
    assert s.origin == "https://books.example.org:8443"


def test_blank_values_are_ignored() -> None:
    s = make(DOMAIN="  ", PUBLIC_URL="", ACME_EMAIL="")
    assert s.domain is None
    assert s.public_url == "http://localhost:8080"


@pytest.mark.parametrize("bad", ["manga.example.org", "ftp://x.example.org", "https://"])
def test_invalid_public_url_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        make(PUBLIC_URL=bad)


def test_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOMAIN", "env.example.org")
    assert InfraSettings().public_url == "https://env.example.org"


def test_legacy_env_names_are_adopted_without_overriding() -> None:
    environ = {"MANGAFLOW_KCC_WORKERS": "2", "MANGAFLOW_PORT": "9000", "KAMOME_PORT": "8081"}
    adopt_legacy_env(environ)
    assert environ["KAMOME_KCC_WORKERS"] == "2"
    assert environ["KAMOME_PORT"] == "8081"


def test_existing_legacy_database_keeps_being_used(tmp_path: Path) -> None:
    settings = InfraSettings(KAMOME_DATA_DIR=tmp_path)  # type: ignore[call-arg]
    assert settings.db_path.name == "kamome.db"

    (tmp_path / "mangaflow.db").touch()
    assert settings.db_path.name == "mangaflow.db"
    (tmp_path / "kamome.db").touch()
    assert settings.db_path.name == "kamome.db"


def test_legacy_database_is_renamed_once(tmp_path: Path) -> None:
    assert adopt_legacy_db(tmp_path) == "none"
    (tmp_path / "mangaflow.db").write_bytes(b"data")
    (tmp_path / "mangaflow.db-wal").write_bytes(b"wal")
    assert adopt_legacy_db(tmp_path) == "renamed"
    assert (tmp_path / "kamome.db").read_bytes() == b"data"
    assert (tmp_path / "kamome.db-wal").read_bytes() == b"wal"
    assert not (tmp_path / "mangaflow.db").exists()
    assert adopt_legacy_db(tmp_path) == "none"
    (tmp_path / "mangaflow.db").write_bytes(b"old")  # two databases: touch neither
    assert adopt_legacy_db(tmp_path) == "both"
    assert (tmp_path / "kamome.db").read_bytes() == b"data"
