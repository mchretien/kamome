"""Preferences page, language-aware search, PWA files and navigation."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import container, csrf, run_db
from tests.fakes import SOURCE, FakeSuwayomi
from tests.integration.test_catalog_flow import finish_onboarding


def save(client: TestClient, **fields: Any) -> Any:
    data = {"csrf_token": csrf(client), "interval": "60", "keep_hours": "6", **fields}
    return client.post("/settings/preferences", data=data, follow_redirects=False)


def setting(client: TestClient, key: str) -> Any:
    return run_db(client, lambda db: container(client).prefs.get(db, key))


def test_preferences_require_owner(client: TestClient) -> None:
    assert client.get("/settings/preferences", follow_redirects=False).status_code == 303


def test_preferences_save_and_validate(owner_client: TestClient) -> None:
    owner_client.get("/lang/fr", follow_redirects=False)
    page = owner_client.get("/settings/preferences")
    assert "Langue préférée des chapitres" in page.text and '<option value="fr"' in page.text
    response = save(
        owner_client, preferred_lang="fr", interval="120", keep_hours="30"
    )  # notice box left unticked
    assert response.headers["location"] == "/settings/preferences?saved=1"
    assert setting(owner_client, "chapters.preferred_lang") == "fr"
    assert setting(owner_client, "subscriptions.interval_minutes") == 120
    assert setting(owner_client, "library.keep_hours") == 30
    assert setting(owner_client, "notify.kindle_sent") is False
    save(owner_client, notify_kindle_sent="1", interval="120")
    assert setting(owner_client, "notify.kindle_sent") is True
    bad = save(owner_client, preferred_lang="??", interval="1", keep_hours="0")
    assert bad.status_code == 200
    assert "Code de langue invalide" in bad.text and "Entre 15 minutes et 7 jours" in bad.text
    assert "Nombre d&#39;heures invalide" in bad.text
    assert setting(owner_client, "subscriptions.interval_minutes") == 120
    hub = owner_client.get("/settings")
    assert 'href="/settings/preferences"' in hub.text and "profil KPW6" in hub.text


def test_search_puts_preferred_language_first(
    owner_client: TestClient, suwayomi: FakeSuwayomi
) -> None:
    english = replace(SOURCE, id="2002", name="Other", display_name="Other (EN)", lang="en")
    suwayomi.sources.append(english)
    page = owner_client.get("/search", params={"q": "sample"})
    assert 'hx-get="/search/source/2002' in page.text and "other languages" not in page.text
    save(owner_client, preferred_lang="fr")
    page = owner_client.get("/search", params={"q": "sample"})
    assert "Sources in languages other than FR (1)" in page.text
    assert 'hx-trigger="toggle once from:closest details"' in page.text
    assert f'hx-get="/search/source/{SOURCE.id}?q=sample" hx-trigger="load"' in page.text


def test_pwa_files(client: TestClient) -> None:
    manifest = client.get("/manifest.webmanifest")
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    data = manifest.json()
    assert data["start_url"] == "/" and data["display"] == "standalone"
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    worker = client.get("/sw.js")
    assert worker.headers["content-type"].startswith("text/javascript")
    assert "__VERSION__" not in worker.text and "kamome-" in worker.text
    assert client.get("/static/offline.html").status_code == 200
    page = client.get("/login")
    assert 'rel="manifest"' in page.text and "js/pwa.js" in page.text


def test_navigation_marks_current_page(owner_client: TestClient) -> None:
    page = owner_client.get("/library")
    assert 'href="/library" class="nav-link" aria-current="page"' in page.text
    assert 'href="/library" class="tab-link" aria-current="page"' in page.text
    assert 'href="/search" class="nav-link" aria-current' not in page.text


def test_home_dashboard_and_search_landing(owner_client: TestClient) -> None:
    finish_onboarding(owner_client)
    home = owner_client.get("/")
    assert 'action="/search"' in home.text
    assert 'href="/" class="tab-link" aria-current="page"' in home.text
    landing = owner_client.get("/search")
    assert landing.status_code == 200
    assert "/search/source/" not in landing.text
    assert 'href="/search?q=' in landing.text  # clickable examples
    active = owner_client.get("/home/active")
    assert active.status_code == 200 and 'id="home-active"' in active.text


def test_theme_cookie_is_applied(owner_client: TestClient) -> None:
    response = owner_client.get("/theme/dark?next=/settings/preferences", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/preferences"
    assert "km_theme=dark" in response.headers["set-cookie"]
    assert 'data-theme="dark"' in owner_client.get("/settings").text
    owner_client.get("/theme/purple")
    assert 'data-theme="dark"' in owner_client.get("/settings").text  # unknown mode ignored


def test_theme_toggle_switches_to_the_other_theme_and_comes_back(
    owner_client: TestClient,
) -> None:
    page = owner_client.get("/search", params={"q": "saga t2"}).text
    back = "/search%3Fq%3Dsaga%2Bt2"
    assert f'href="/theme/dark?next={back}"' in page  # no choice saved yet: light by default
    response = owner_client.get(f"/theme/dark?next={back}", follow_redirects=False)
    assert response.headers["location"] == "/search?q=saga+t2"
    assert f'href="/theme/light?next={back}"' in owner_client.get("/search?q=saga+t2").text


def test_theme_toggle_is_offered_before_login(client: TestClient) -> None:
    page = client.get("/login")
    assert f'href="/theme/dark?next={page.url.path}"' in page.text
