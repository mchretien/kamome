"""Setup wizard end to end, with fake Suwayomi and SMTP (no network)."""

from __future__ import annotations

import io
import zipfile
from html import unescape
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kamome.db.models import Setting
from kamome.web.i18n import translate
from tests.conftest import complete_setup, container, csrf, run_db
from tests.fakes import REPO, FakeMailer, FakeSuwayomi, make_extension
from tests.soft_authenticator import SoftAuthenticator

SMTP_FORM = {
    "smtp_host": "smtp.example.org",
    "smtp_port": "587",
    "smtp_security": "starttls",
    "smtp_username": "me@example.org",
    "smtp_password": "app-password-xyz",
    "smtp_from_address": "",
    "owner_email": "me@example.org",
    "max_attachment_mb": "24",
}


def post(client: TestClient, url: str, data: dict[str, Any] | None = None) -> Any:
    return client.post(
        url, data={**(data or {}), "csrf_token": csrf(client)}, follow_redirects=False
    )


def save_kindle(client: TestClient) -> None:
    response = post(
        client,
        "/onboarding/kindle",
        {"kindle_email": "reader@kindle.com", "kindle_profile": "KPW6"},
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/onboarding/smtp"


def setting(client: TestClient, key: str) -> Any:
    async def read(db: Any) -> Any:
        return await container(client).prefs.get(db, key)

    return run_db(client, read)


def test_wizard_requires_owner(client: TestClient) -> None:
    # No owner yet: /setup; an owner exists but no session: /login.
    for url in ("/onboarding/kindle", "/onboarding/sources", "/settings"):
        response = client.get(url, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith(("/setup", "/login"))


def test_home_redirects_to_wizard_until_completed(owner_client: TestClient) -> None:
    response = owner_client.get("/", follow_redirects=False)
    assert response.headers["location"] == "/onboarding"
    assert post(owner_client, "/onboarding/complete").headers["location"] == "/"
    assert owner_client.get("/", follow_redirects=False).status_code == 200


def test_kindle_step_validates(owner_client: TestClient) -> None:
    page = owner_client.get("/onboarding/kindle")
    assert "sendtokindle" in page.text
    assert 'value="KPW6" selected' in page.text or "KPW6" in page.text
    bad = post(
        owner_client,
        "/onboarding/kindle",
        {"kindle_email": "me@gmail.com", "kindle_profile": "KPW6"},
    )
    assert bad.status_code == 400
    assert 'aria-invalid="true"' in bad.text
    bad = post(
        owner_client,
        "/onboarding/kindle",
        {"kindle_email": "r@kindle.com", "kindle_profile": "NOPE"},
    )
    assert bad.status_code == 400
    save_kindle(owner_client)
    assert setting(owner_client, "kindle.email") == "reader@kindle.com"


def test_smtp_password_is_encrypted_and_never_echoed(owner_client: TestClient) -> None:
    response = post(owner_client, "/onboarding/smtp", SMTP_FORM)
    assert response.status_code == 303
    page = owner_client.get("/onboarding/smtp").text
    assert "app-password-xyz" not in page

    async def raw(db: Any) -> Setting | None:
        return await db.get(Setting, "smtp.password")

    row = run_db(owner_client, raw)
    assert row is not None and "app-password-xyz" not in row.value
    # Saving again with an empty password keeps the stored one.
    post(owner_client, "/onboarding/smtp", {**SMTP_FORM, "smtp_password": ""})
    assert setting(owner_client, "smtp.password") == "app-password-xyz"


def test_smtp_validation_errors_do_not_echo_password(owner_client: TestClient) -> None:
    response = post(owner_client, "/onboarding/smtp", {**SMTP_FORM, "smtp_port": "99999"})
    assert response.status_code == 400
    assert "app-password-xyz" not in response.text


def test_smtp_test_sends_epub_to_kindle(owner_client: TestClient, smtp_mailer: FakeMailer) -> None:
    missing = post(owner_client, "/onboarding/smtp/test", SMTP_FORM)
    assert "kindle" in missing.text.lower()
    assert smtp_mailer.sent == []

    save_kindle(owner_client)
    response = post(owner_client, "/onboarding/smtp/test", SMTP_FORM)
    assert response.status_code == 200
    assert len(smtp_mailer.sent) == 1
    message = smtp_mailer.sent[0]
    assert message["To"] == "reader@kindle.com"
    assert message["From"] == "me@example.org"
    (attachment,) = message.iter_attachments()
    data = attachment.get_content()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.read("mimetype") == b"application/epub+zip"
    assert smtp_mailer.configs[0].password == "app-password-xyz"


def test_smtp_test_reports_failure(owner_client: TestClient, smtp_mailer: FakeMailer) -> None:
    save_kindle(owner_client)
    smtp_mailer.fail = True
    response = post(owner_client, "/onboarding/smtp/test", SMTP_FORM)
    assert response.status_code == 200
    assert "app-password-xyz" not in response.text
    assert smtp_mailer.sent == []


def test_env_managed_fields_are_read_only(
    monkeypatch: pytest.MonkeyPatch, owner_client: TestClient
) -> None:
    monkeypatch.setenv("KAMOME_SMTP_HOST", "env-smtp.example.org")
    page = owner_client.get("/onboarding/smtp").text
    assert "env-smtp.example.org" in page
    assert 'name="smtp_host"' in page and "disabled" in page
    response = post(owner_client, "/onboarding/smtp", {**SMTP_FORM, "smtp_host": "ui.example.org"})
    assert response.status_code == 303
    assert setting(owner_client, "smtp.host") == "env-smtp.example.org"

    async def raw(db: Any) -> Setting | None:
        return await db.get(Setting, "smtp.host")

    assert run_db(owner_client, raw) is None


def test_sources_repo_and_extensions(owner_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    page = owner_client.get("/onboarding/sources")
    assert page.status_code == 200
    assert "v0.0.0-test" in page.text

    assert post(owner_client, "/onboarding/sources/repo", {"repo_url": "nope"}).status_code == 400
    response = post(owner_client, "/onboarding/sources/repo", {"repo_url": REPO})
    assert response.status_code == 200
    assert [s.index_url for s in suwayomi.stores] == [REPO]
    assert setting(owner_client, "sources.repo_url") == REPO

    listing = owner_client.get("/onboarding/sources/extensions", params={"lang": "fr"})
    assert "Beta Scans" in listing.text and "Alpha Comics" not in listing.text

    installed = post(owner_client, "/onboarding/sources/extensions/org.example.beta/install")
    assert installed.status_code == 200
    assert suwayomi.extensions["org.example.beta"].installed
    assert post(owner_client, "/onboarding/sources/extensions/x/explode").status_code == 200
    assert "Beta Scans" in owner_client.get("/onboarding/summary").text

    post(owner_client, "/onboarding/sources/flaresolverr", {"enabled": "on"})
    assert suwayomi.flaresolverr.enabled
    assert setting(owner_client, "sources.flaresolverr_enabled") is True

    post(owner_client, "/onboarding/sources/repo/remove")
    assert suwayomi.stores == []


EXT = "/onboarding/sources/extensions/org.example.alpha"


def test_install_recovers_from_a_stale_catalogue(
    owner_client: TestClient, suwayomi: FakeSuwayomi
) -> None:
    pkg = "org.example.alpha"
    suwayomi.extensions[pkg] = make_extension(pkg, "Alpha Comics")
    suwayomi.stale_extensions.add(pkg)
    row = post(owner_client, f"{EXT}/install").text
    assert suwayomi.extensions[pkg].installed
    assert f'hx-post="{EXT}/uninstall"' in row
    assert 'role="alert"' not in row


@pytest.mark.parametrize(
    ("install_error", "message"),
    [
        (None, "error.sources.install_failed"),
        ("suwayomi.timeout", "error.suwayomi.timeout"),
    ],
)
def test_failed_install_keeps_the_row_and_its_button(
    owner_client: TestClient, suwayomi: FakeSuwayomi, install_error: str | None, message: str
) -> None:
    pkg = "org.example.alpha"
    suwayomi.extensions[pkg] = make_extension(pkg, "Alpha Comics")
    suwayomi.broken_extensions.add(pkg)
    suwayomi.install_error = install_error
    response = post(owner_client, f"{EXT}/install")
    assert response.status_code == 200
    assert "Alpha Comics" in response.text
    assert 'id="ext-org-example-alpha"' in response.text
    assert f'hx-post="{EXT}/install"' in response.text
    assert unescape(response.text).count(translate("en", message)) == 1


def test_failed_uninstall_keeps_the_row_without_refreshing(
    owner_client: TestClient, suwayomi: FakeSuwayomi
) -> None:
    pkg = "org.example.alpha"
    suwayomi.extensions[pkg] = make_extension(pkg, "Alpha Comics", installed=True)
    suwayomi.broken_extensions.add(pkg)
    response = post(owner_client, f"{EXT}/uninstall")
    assert f'hx-post="{EXT}/uninstall"' in response.text
    assert translate("en", "error.suwayomi.graphql_error") in unescape(response.text)
    assert suwayomi.uninstall_calls == [pkg]
    assert suwayomi.fetch_calls == 0


def test_failed_install_of_an_unknown_extension(owner_client: TestClient) -> None:
    response = post(owner_client, f"{EXT}/install")
    assert response.status_code == 200
    assert "hx-post" not in response.text
    assert translate("en", "error.suwayomi.extension_not_found") in unescape(response.text)


def test_rejected_repo(owner_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    suwayomi.reject_repos = True
    response = post(owner_client, "/onboarding/sources/repo", {"repo_url": REPO})
    assert response.status_code == 400
    assert setting(owner_client, "sources.repo_url") == ""


def test_suwayomi_down_is_reported(owner_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    suwayomi.down = True
    assert owner_client.get("/onboarding/sources").status_code == 200
    assert owner_client.get("/onboarding/sources/extensions").status_code == 200
    assert owner_client.get("/onboarding/summary").status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "http://evil.example.org/x.png",
        "/api/v1/../../etc/passwd",
        "/api/graphql",
        "//evil.example.org/api/v1/manga/1/thumbnail",
    ],
)
def test_image_proxy_rejects_other_paths(owner_client: TestClient, path: str) -> None:
    assert owner_client.get("/img/suwayomi", params={"path": path}).status_code == 400


def test_real_mail_resolver_enables_magic_links(
    real_mail_client: TestClient, smtp_mailer: FakeMailer, authenticator: SoftAuthenticator
) -> None:
    client = real_mail_client
    complete_setup(client, authenticator)
    post(client, "/onboarding/smtp", SMTP_FORM)
    post(client, "/logout")
    assert "/auth/magic-link" in client.get("/login").text
    response = post(client, "/auth/magic-link")
    assert response.status_code == 200
    assert smtp_mailer.sent[-1]["To"] == "me@example.org"


GMAIL_FORM = {
    **SMTP_FORM,
    "smtp_host": "smtp.gmail.com",
    "smtp_username": "Kamome",
    "smtp_password": "abcd efgh ijkl mnop",
}


def test_gmail_username_must_be_an_address(
    owner_client: TestClient, smtp_mailer: FakeMailer
) -> None:
    save_kindle(owner_client)
    response = post(owner_client, "/onboarding/smtp", GMAIL_FORM)
    assert response.status_code == 400
    assert "prenom.nom@gmail.com" in response.text or "first.last@gmail.com" in response.text
    # The test send explains the same thing without contacting the server.
    tested = post(owner_client, "/onboarding/smtp/test", GMAIL_FORM)
    assert "gmail.com" in tested.text
    assert smtp_mailer.configs == []


def test_gmail_app_password_is_stored_without_spaces(
    owner_client: TestClient, smtp_mailer: FakeMailer
) -> None:
    save_kindle(owner_client)
    form = {**GMAIL_FORM, "smtp_username": "me@gmail.com"}
    assert post(owner_client, "/onboarding/smtp", form).status_code == 303
    assert setting(owner_client, "smtp.password") == "abcdefghijklmnop"
    post(owner_client, "/onboarding/smtp/test", form)
    assert smtp_mailer.configs[-1].password == "abcdefghijklmnop"
    assert smtp_mailer.sent[-1]["From"] == "me@gmail.com"


def test_kindle_guide_comes_before_the_form(owner_client: TestClient) -> None:
    page = owner_client.get("/onboarding/kindle").text
    assert page.index("sendtokindle") < page.index('name="kindle_email"')
