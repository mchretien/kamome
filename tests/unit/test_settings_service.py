from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.adapters.crypto import SecretBox, load_or_create_key
from kamome.db.engine import create_engine, run_migrations, sessionmaker
from kamome.db.models import Setting
from kamome.services.settings import SettingsError, SettingsService


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncSession]:
    path = tmp_path / "t.db"
    run_migrations(path)
    engine = create_engine(path)
    async with sessionmaker(engine)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def box(tmp_path: Path) -> SecretBox:
    return SecretBox(load_or_create_key(tmp_path / "secret.key"))


async def test_defaults(box: SecretBox, db: AsyncSession) -> None:
    prefs = SettingsService(box, environ={})
    values = await prefs.all(db)
    assert values["kindle.profile"].value == "KPW6"
    assert values["mail.max_attachment_mb"].value == 24
    assert values["smtp.port"].source == "default"


async def test_set_and_read_back(box: SecretBox, db: AsyncSession) -> None:
    prefs = SettingsService(box, environ={})
    await prefs.set_many(db, {"smtp.host": " smtp.example.org ", "smtp.port": "465"})
    assert await prefs.get(db, "smtp.host") == "smtp.example.org"
    assert await prefs.get(db, "smtp.port") == 465


async def test_secret_is_encrypted_and_never_displayed(box: SecretBox, db: AsyncSession) -> None:
    prefs = SettingsService(box, environ={})
    await prefs.set_many(db, {"smtp.password": "app-password-123"})
    row = await db.get(Setting, "smtp.password")
    assert row is not None and row.is_secret
    assert "app-password-123" not in row.value
    resolved = (await prefs.all(db))["smtp.password"]
    assert resolved.value == "app-password-123"
    assert resolved.display == ""
    assert resolved.is_set


async def test_empty_secret_keeps_previous(box: SecretBox, db: AsyncSession) -> None:
    prefs = SettingsService(box, environ={})
    await prefs.set_many(db, {"smtp.password": "first"})
    await prefs.set_many(db, {"smtp.password": ""})
    assert await prefs.get(db, "smtp.password") == "first"


async def test_environment_wins_and_is_read_only(box: SecretBox, db: AsyncSession) -> None:
    prefs = SettingsService(box, environ={"KAMOME_SMTP_HOST": "env.example.org"})
    resolved = (await prefs.all(db))["smtp.host"]
    assert resolved.value == "env.example.org"
    assert resolved.managed_by_env
    with pytest.raises(SettingsError):
        await prefs.set_many(db, {"smtp.host": "ui.example.org"})


async def test_env_booleans_and_ints(box: SecretBox, db: AsyncSession) -> None:
    prefs = SettingsService(
        box,
        environ={"KAMOME_SOURCES_FLARESOLVERR_ENABLED": "yes", "KAMOME_SMTP_PORT": "2525"},
    )
    assert await prefs.get(db, "sources.flaresolverr_enabled") is True
    assert await prefs.get(db, "smtp.port") == 2525


async def test_lost_key_makes_secret_unset(tmp_path: Path, db: AsyncSession) -> None:
    await SettingsService(SecretBox(load_or_create_key(tmp_path / "a")), environ={}).set_many(
        db, {"smtp.password": "x"}
    )
    other = SettingsService(SecretBox(load_or_create_key(tmp_path / "b")), environ={})
    resolved = (await other.all(db))["smtp.password"]
    assert not resolved.is_set


async def test_unknown_key_and_bad_number(box: SecretBox, db: AsyncSession) -> None:
    prefs = SettingsService(box, environ={})
    with pytest.raises(SettingsError):
        await prefs.set_many(db, {"nope": 1})
    with pytest.raises(SettingsError):
        await prefs.set_many(db, {"smtp.port": "abc"})
    assert (await db.scalars(select(Setting))).all() == []
