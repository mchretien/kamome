"""End-to-end authentication flows through the HTTP API (soft authenticator)."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from kamome.services import ratelimit
from kamome.web.security import SESSION_COOKIE
from tests.conftest import (
    complete_setup,
    container,
    csrf,
    issue_code,
    post_json,
    run_db,
)
from tests.fakes import FakeMailer
from tests.soft_authenticator import SoftAuthenticator


def login(client: TestClient, authenticator: SoftAuthenticator, next_path: str = "/") -> object:
    options = post_json(client, "/auth/login/options").json()
    return post_json(
        client, "/auth/login/verify", {"credential": authenticator.get(options), "next": next_path}
    )


# ------------------------------------------------------------------ setup
def test_fresh_instance_redirects_to_setup(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/setup"
    assert client.get("/login", follow_redirects=False).headers["location"] == "/setup"


def test_setup_code_is_issued_at_startup(client: TestClient) -> None:
    from sqlalchemy import func, select

    from kamome.db.models import SetupCode

    async def pending(db):  # type: ignore[no-untyped-def]
        return await db.scalar(
            select(func.count()).select_from(SetupCode).where(SetupCode.revoked_at.is_(None))
        )

    assert run_db(client, pending) == 1


def test_wrong_setup_code_is_rejected(client: TestClient) -> None:
    issue_code(client)
    response = client.post("/setup", data={"code": "AAAA-AAAA", "csrf_token": csrf(client)})
    assert response.status_code == 400
    assert SESSION_COOKIE not in client.cookies


def test_setup_requires_csrf(client: TestClient) -> None:
    code = issue_code(client)
    response = client.post("/setup", data={"code": code}, follow_redirects=False)
    assert response.status_code == 403


def test_cross_origin_post_is_rejected(client: TestClient) -> None:
    code = issue_code(client)
    response = client.post(
        "/setup",
        data={"code": code, "csrf_token": csrf(client)},
        headers={"Origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_setup_code_is_rate_limited(client: TestClient) -> None:
    issue_code(client)
    statuses = [
        client.post("/setup", data={"code": "AAAA-AAAA", "csrf_token": csrf(client)}).status_code
        for _ in range(ratelimit.SETUP_CODE.limit + 1)
    ]
    assert statuses[-1] == 429
    assert set(statuses[:-1]) == {400}


def test_full_setup_then_home(client: TestClient, authenticator: SoftAuthenticator) -> None:
    complete_setup(client, authenticator, name="Desktop")
    # Signed in; the setup wizard comes first until it has been completed.
    assert client.get("/", follow_redirects=False).headers["location"] == "/onboarding"
    assert client.get("/settings/security").status_code == 200
    page = client.get("/settings")
    assert page.status_code == 200
    assert "/logout" in page.text
    # Setup is closed once a passkey exists.
    assert client.get("/setup", follow_redirects=False).headers["location"] == "/login"


def test_setup_code_cannot_be_reused(client: TestClient, authenticator: SoftAuthenticator) -> None:
    code = issue_code(client)
    first = client.post(
        "/setup", data={"code": code, "csrf_token": csrf(client)}, follow_redirects=False
    )
    assert first.status_code == 303
    client.cookies.delete(SESSION_COOKIE)
    second = client.post("/setup", data={"code": code, "csrf_token": csrf(client)})
    assert second.status_code == 400


def test_registration_needs_a_session(client: TestClient) -> None:
    response = post_json(client, "/auth/register/options")
    assert response.status_code == 401


# ------------------------------------------------------------------ login
def test_logout_then_passkey_login(
    owner_client: TestClient, authenticator: SoftAuthenticator
) -> None:
    response = owner_client.post(
        "/logout", data={"csrf_token": csrf(owner_client)}, follow_redirects=False
    )
    assert response.headers["location"] == "/login"
    redirect = owner_client.get("/", follow_redirects=False)
    assert redirect.headers["location"] == "/login?next=/"

    result = login(owner_client, authenticator, next_path="/settings/security")
    assert result.status_code == 200  # type: ignore[attr-defined]
    assert result.json()["redirect"] == "/settings/security"  # type: ignore[attr-defined]
    assert owner_client.get("/settings/security").status_code == 200


def test_login_rejects_open_redirect(
    owner_client: TestClient, authenticator: SoftAuthenticator
) -> None:
    result = login(owner_client, authenticator, next_path="//evil.example/")
    assert result.json()["redirect"] == "/"  # type: ignore[attr-defined]


def test_login_with_unknown_passkey_fails(owner_client: TestClient) -> None:
    stranger = SoftAuthenticator()
    result = login(owner_client, stranger)
    assert result.status_code == 401  # type: ignore[attr-defined]
    assert result.json()["error"] == "webauthn.unknown_passkey"  # type: ignore[attr-defined]


def test_login_from_wrong_origin_fails(
    owner_client: TestClient, authenticator: SoftAuthenticator
) -> None:
    options = post_json(owner_client, "/auth/login/options").json()
    credential = authenticator.get(options, origin="https://phishing.example")
    result = post_json(owner_client, "/auth/login/verify", {"credential": credential})
    assert result.status_code == 401


def test_challenge_is_single_use(
    owner_client: TestClient, authenticator: SoftAuthenticator
) -> None:
    options = post_json(owner_client, "/auth/login/options").json()
    credential = authenticator.get(options)
    assert (
        post_json(owner_client, "/auth/login/verify", {"credential": credential}).status_code == 200
    )
    replay = post_json(owner_client, "/auth/login/verify", {"credential": credential})
    assert replay.status_code == 401


# --------------------------------------------------------------- passkeys
def test_add_and_revoke_second_passkey(owner_client: TestClient) -> None:
    phone = SoftAuthenticator()
    options = post_json(owner_client, "/auth/register/options").json()
    assert len(options["excludeCredentials"]) == 1
    verify = post_json(
        owner_client,
        "/auth/register/verify",
        {"credential": phone.create(options), "name": "Phone"},
    )
    assert verify.json()["redirect"] == "/settings/security"

    page = owner_client.get("/settings/security")
    assert "Phone" in page.text
    ids = [int(i) for i in re.findall(r"/passkeys/(\d+)/revoke", page.text)]
    assert len(ids) == 2

    headers = {"X-CSRF-Token": csrf(owner_client), "HX-Request": "true"}
    revoked = owner_client.post(f"/settings/security/passkeys/{max(ids)}/revoke", headers=headers)
    assert revoked.status_code == 200
    assert "Phone" not in revoked.text


def test_last_passkey_cannot_be_revoked(owner_client: TestClient) -> None:
    passkeys = run_db(owner_client, container(owner_client).auth.list_passkeys)
    headers = {"X-CSRF-Token": csrf(owner_client), "HX-Request": "true"}
    response = owner_client.post(
        f"/settings/security/passkeys/{passkeys[0].id}/revoke", headers=headers
    )
    assert response.status_code == 400
    assert len(run_db(owner_client, container(owner_client).auth.list_passkeys)) == 1


def test_rename_passkey(owner_client: TestClient) -> None:
    passkeys = run_db(owner_client, container(owner_client).auth.list_passkeys)
    response = owner_client.post(
        f"/settings/security/passkeys/{passkeys[0].id}/rename",
        data={"name": "Laptop", "csrf_token": csrf(owner_client)},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "Laptop" in response.text


def test_htmx_request_gets_hx_redirect_when_logged_out(client: TestClient) -> None:
    response = client.get("/settings/security", headers={"HX-Request": "true"})
    assert response.status_code == 204
    assert response.headers["HX-Redirect"] == "/setup"


# ------------------------------------------------------------- magic links
def _magic_token(mailer: FakeMailer) -> str:
    body = mailer.sent[-1].get_content()
    match = re.search(r"/auth/magic/([A-Za-z0-9_-]+)", body)
    assert match is not None
    return match.group(1)


def test_magic_link_unavailable_without_smtp(owner_client: TestClient) -> None:
    owner_client.post("/logout", data={"csrf_token": csrf(owner_client)})
    assert "/auth/magic-link" not in owner_client.get("/login").text
    response = owner_client.post("/auth/magic-link", data={"csrf_token": csrf(owner_client)})
    assert response.status_code == 400


def test_magic_link_flow(
    mail_client: TestClient, mailer: FakeMailer, authenticator: SoftAuthenticator
) -> None:
    complete_setup(mail_client, authenticator)
    mail_client.post("/logout", data={"csrf_token": csrf(mail_client)})
    assert "/auth/magic-link" in mail_client.get("/login").text

    response = mail_client.post("/auth/magic-link", data={"csrf_token": csrf(mail_client)})
    assert response.status_code == 200
    assert len(mailer.sent) == 1
    assert mailer.sent[0]["To"] == "me@example.org"
    token = _magic_token(mailer)

    # GET only shows a confirmation page (mail scanners must not consume the link).
    landing = mail_client.get(f"/auth/magic/{token}")
    assert landing.status_code == 200
    assert f'action="/auth/magic/{token}"' in landing.text

    consumed = mail_client.post(
        f"/auth/magic/{token}", data={"csrf_token": csrf(mail_client)}, follow_redirects=False
    )
    assert consumed.status_code == 303
    assert mail_client.get("/settings/security").status_code == 200

    again = mail_client.post(f"/auth/magic/{token}", data={"csrf_token": csrf(mail_client)})
    assert again.status_code == 400


def test_magic_link_smtp_failure_is_reported(
    mail_client: TestClient, mailer: FakeMailer, authenticator: SoftAuthenticator
) -> None:
    complete_setup(mail_client, authenticator)
    mail_client.post("/logout", data={"csrf_token": csrf(mail_client)})
    mailer.fail = True
    response = mail_client.post("/auth/magic-link", data={"csrf_token": csrf(mail_client)})
    assert response.status_code == 502
    assert mailer.sent == []


def test_magic_link_request_is_rate_limited(
    mail_client: TestClient, authenticator: SoftAuthenticator
) -> None:
    complete_setup(mail_client, authenticator)
    statuses = [
        mail_client.post("/auth/magic-link", data={"csrf_token": csrf(mail_client)}).status_code
        for _ in range(ratelimit.MAGIC_REQUEST.limit + 1)
    ]
    assert statuses[-1] == 429


# ------------------------------------------------------------------ reset
def test_reset_revokes_everything(owner_client: TestClient) -> None:
    auth = container(owner_client).auth
    issued = run_db(owner_client, auth.reset)
    assert issued.code
    assert run_db(owner_client, auth.list_passkeys) == []
    response = owner_client.get("/", follow_redirects=False)
    assert response.headers["location"] == "/setup"
