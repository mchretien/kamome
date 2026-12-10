"""AuthService rules that depend on time (injected clock)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.db.engine import create_engine, run_migrations, sessionmaker
from kamome.services.auth import (
    SCOPE_OWNER,
    SETUP_CODE_MAX_FAILURES,
    AuthError,
    AuthService,
)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def service(clock: Clock) -> AuthService:
    return AuthService(rp_id="localhost", origin="http://localhost:8080", clock=clock)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncSession]:
    path = tmp_path / "t.db"
    run_migrations(path)
    engine = create_engine(path)
    async with sessionmaker(engine)() as session:
        yield session
    await engine.dispose()


async def test_code_expires_after_30_minutes(
    service: AuthService, clock: Clock, db: AsyncSession
) -> None:
    issued = await service.issue_setup_code(db)
    clock.now += timedelta(minutes=30, seconds=1)
    with pytest.raises(AuthError, match=r"setup\.code_expired"):
        await service.verify_setup_code(db, issued.code)


async def test_new_code_revokes_previous(service: AuthService, db: AsyncSession) -> None:
    old = await service.issue_setup_code(db)
    new = await service.issue_setup_code(db)
    with pytest.raises(AuthError, match=r"setup\.code_invalid"):
        await service.verify_setup_code(db, old.code)
    await service.verify_setup_code(db, new.code)


async def test_code_is_burned_after_too_many_failures(
    service: AuthService, db: AsyncSession
) -> None:
    issued = await service.issue_setup_code(db)
    for _ in range(SETUP_CODE_MAX_FAILURES):
        with pytest.raises(AuthError):
            await service.verify_setup_code(db, "AAAA-AAAA")
    with pytest.raises(AuthError, match=r"setup\.no_code"):
        await service.verify_setup_code(db, issued.code)


async def test_code_accepts_lowercase_and_spaces(service: AuthService, db: AsyncSession) -> None:
    issued = await service.issue_setup_code(db)
    await service.verify_setup_code(db, f"  {issued.code.lower().replace('-', ' ')} ")


async def test_session_expiry(service: AuthService, clock: Clock, db: AsyncSession) -> None:
    token = await service.create_session(db, scope=SCOPE_OWNER)
    assert (await service.get_session(db, token)) is not None
    clock.now += timedelta(days=31)
    assert (await service.get_session(db, token)) is None
    assert (await service.get_session(db, "forged")) is None


async def test_magic_link_single_use_and_ttl(
    service: AuthService, clock: Clock, db: AsyncSession
) -> None:
    token = await service.create_magic_link(db)
    assert await service.peek_magic_link(db, token)
    await service.consume_magic_link(db, token)
    with pytest.raises(AuthError):
        await service.consume_magic_link(db, token)

    late = await service.create_magic_link(db)
    clock.now += timedelta(minutes=16)
    with pytest.raises(AuthError):
        await service.consume_magic_link(db, late)


async def test_magic_link_stored_hashed(service: AuthService, db: AsyncSession) -> None:
    from sqlalchemy import select

    from kamome.db.models import MagicLink

    token = await service.create_magic_link(db)
    stored = (await db.scalars(select(MagicLink.token_hash))).all()
    assert token not in stored and len(stored) == 1


async def test_ensure_setup_code_only_without_owner(service: AuthService, db: AsyncSession) -> None:
    assert await service.ensure_setup_code(db) is not None
