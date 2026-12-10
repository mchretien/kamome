"""Shared fixtures. Tests never touch the network."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.config import InfraSettings
from kamome.db.engine import run_migrations
from kamome.services.mail import MailResolver, OwnerMail, no_mail
from kamome.web.app import create_app
from kamome.web.deps import AppContainer
from kamome.web.security import CSRF_COOKIE
from tests.fakes import (
    FakeDropbox,
    FakeKcc,
    FakeMailer,
    FakeMangaDex,
    FakeSuwayomi,
    seeded_mangadex,
    seeded_suwayomi,
)
from tests.soft_authenticator import SoftAuthenticator


@pytest.fixture
def settings(tmp_path: Path) -> InfraSettings:
    return InfraSettings(KAMOME_DATA_DIR=tmp_path)  # type: ignore[call-arg]


def _offline_http(request: httpx.Request) -> httpx.Response:
    """Outgoing HTTP made by the app in tests (FlareSolverr health probe)."""
    if request.url.path == "/health":
        return httpx.Response(200, json={"status": "ok"})
    return httpx.Response(404)


@pytest.fixture
def mailer() -> FakeMailer:
    return FakeMailer()


@pytest.fixture
def suwayomi() -> FakeSuwayomi:
    return seeded_suwayomi()


@pytest.fixture
def mangadex() -> FakeMangaDex:
    return seeded_mangadex()


@pytest.fixture
def smtp_mailer() -> FakeMailer:
    """Mailer used by the SMTP adapter factory (Kindle test sends)."""
    return FakeMailer()


@pytest.fixture
def kcc() -> FakeKcc:
    return FakeKcc()


@pytest.fixture
def dropbox() -> FakeDropbox:
    return FakeDropbox()


@pytest.fixture
def make_client(
    settings: InfraSettings,
    suwayomi: FakeSuwayomi,
    mangadex: FakeMangaDex,
    smtp_mailer: FakeMailer,
    kcc: FakeKcc,
    dropbox: FakeDropbox,
) -> Callable[[MailResolver | None], TestClient]:
    def build(resolve_mail: MailResolver | None) -> TestClient:
        run_migrations(settings.db_path)
        app = create_app(
            settings,
            resolve_mail=resolve_mail,
            suwayomi=suwayomi,
            mangadex=mangadex,
            mailer_factory=smtp_mailer.factory,
            sync_suwayomi=False,
            http_transport=httpx.MockTransport(_offline_http),
            converter=kcc,
            start_worker=False,  # tests run jobs explicitly with the pipeline
            dropbox=dropbox,
        )
        return TestClient(app, base_url="http://localhost:8080")

    return build


@pytest.fixture
def client(make_client: Callable[[MailResolver | None], TestClient]) -> Iterator[TestClient]:
    with make_client(no_mail) as test_client:
        yield test_client


@pytest.fixture
def mail_client(
    make_client: Callable[[MailResolver | None], TestClient], mailer: FakeMailer
) -> Iterator[TestClient]:
    async def resolve(_db: AsyncSession) -> OwnerMail | None:
        return OwnerMail(mailer=mailer, sender="kamome@example.org", owner_address="me@example.org")

    with make_client(resolve) as test_client:
        yield test_client


@pytest.fixture
def real_mail_client(
    make_client: Callable[[MailResolver | None], TestClient],
) -> Iterator[TestClient]:
    """Uses the real settings-based mail resolver (with the fake SMTP factory)."""
    with make_client(None) as test_client:
        yield test_client


# ----------------------------------------------------------------- helpers
def container(client: TestClient) -> AppContainer:
    app_container: AppContainer = client.app.state.container  # type: ignore[attr-defined]
    return app_container


def run_db[T](client: TestClient, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Run ``fn(db_session)`` on the app's event loop."""

    async def runner() -> T:
        async with container(client).sessions() as db:
            return await fn(db)

    return client.portal.call(runner)  # type: ignore[union-attr]


def csrf(client: TestClient) -> str:
    if CSRF_COOKIE not in client.cookies:
        client.get("/healthz")
    return client.cookies[CSRF_COOKIE]


def post_json(client: TestClient, url: str, body: Any | None = None) -> Any:
    return client.post(url, json=body, headers={"X-CSRF-Token": csrf(client)})


def issue_code(client: TestClient) -> str:
    issued = run_db(client, container(client).auth.issue_setup_code)
    return issued.code


def complete_setup(client: TestClient, authenticator: SoftAuthenticator, name: str = "PC") -> None:
    """Setup code + first passkey: leaves the client signed in as owner."""
    code = issue_code(client)
    response = client.post(
        "/setup", data={"code": code, "csrf_token": csrf(client)}, follow_redirects=False
    )
    assert response.status_code == 303, response.text
    options = post_json(client, "/auth/register/options").json()
    response = post_json(
        client, "/auth/register/verify", {"credential": authenticator.create(options), "name": name}
    )
    assert response.status_code == 200, response.text


@pytest.fixture
def authenticator() -> SoftAuthenticator:
    return SoftAuthenticator()


@pytest.fixture
def owner_client(client: TestClient, authenticator: SoftAuthenticator) -> TestClient:
    complete_setup(client, authenticator)
    return client
