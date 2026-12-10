from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from kamome.web.routes.pages import safe_next


def test_healthz(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_pages_render_in_browser_language(client: TestClient) -> None:
    response = client.get("/setup", headers={"Accept-Language": "fr-FR,fr;q=0.9"})
    assert response.status_code == 200
    assert '<html lang="fr"' in response.text
    assert "Configuration initiale" in response.text


def test_language_cookie_overrides_browser(client: TestClient) -> None:
    response = client.get("/lang/en?next=/setup", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/setup"
    assert "km_lang=en" in response.headers["set-cookie"]
    page = client.get("/setup", headers={"Accept-Language": "fr"})
    assert '<html lang="en"' in page.text


def test_unknown_page_is_404(client: TestClient) -> None:
    response = client.get("/nope", headers={"Accept": "text/html"})
    assert response.status_code == 404
    assert "Page not found." in response.text


def test_security_headers(client: TestClient) -> None:
    headers = client.get("/setup").headers
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert "strict-transport-security" not in headers  # plain http locally


def test_static_htmx_is_vendored(client: TestClient) -> None:
    response = client.get("/static/vendor/htmx.min.js")
    assert response.status_code == 200
    assert "htmx" in response.text[:200]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (None, "/"),
        ("/library", "/library"),
        ("//evil.example", "/"),
        ("https://evil.example", "/"),
        ("/\\evil.example", "/"),
    ],
)
def test_safe_next(target: str | None, expected: str) -> None:
    assert safe_next(target) == expected
