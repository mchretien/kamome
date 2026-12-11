"""Search, manga page and MangaDex linking, with fake Suwayomi and MangaDex."""

from __future__ import annotations

import re
from typing import Any

from fastapi.testclient import TestClient

from kamome.adapters.suwayomi.models import Source
from tests.conftest import container, csrf, run_db
from tests.fakes import MD_ID, SOURCE, FakeMangaDex, FakeSuwayomi


def finish_onboarding(client: TestClient) -> None:
    client.post("/onboarding/complete", data={"csrf_token": csrf(client)})


def link(client: TestClient, value: str = MD_ID, q: str = "") -> Any:
    return client.post(
        "/manga/7/mangadex",
        data={"mangadex": value, "q": q, "csrf_token": csrf(client)},
        follow_redirects=False,
    )


def test_catalog_requires_owner(client: TestClient) -> None:
    for url in ("/search?q=x", "/search/source/1001?q=x", "/manga/7"):
        assert client.get(url, follow_redirects=False).status_code == 303


def test_home_is_the_search_page(owner_client: TestClient) -> None:
    finish_onboarding(owner_client)
    page = owner_client.get("/")
    assert 'action="/search"' in page.text


def test_search_lists_sources_and_parses_query(owner_client: TestClient) -> None:
    page = owner_client.get("/search", params={"q": "sample saga t2"})
    assert page.status_code == 200
    assert f'hx-get="/search/source/{SOURCE.id}?q=sample%20saga%20t2"' in page.text
    assert "/search/source/0?" in page.text  # local folder searched too
    assert page.text.index(f"/search/source/{SOURCE.id}") < page.text.index("/search/source/0?")
    assert 'data-source-list="#empty-main"' in page.text and 'id="empty-main"' in page.text
    assert "/static/js/search.js" in page.text


def test_search_without_title_explains(owner_client: TestClient) -> None:
    page = owner_client.get("/search", params={"q": "tome 3"})
    assert page.status_code == 200
    assert "/search/source/" not in page.text


def test_search_without_sources(owner_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    suwayomi.sources = []
    page = owner_client.get("/search", params={"q": "saga"})
    assert "/onboarding/sources" in page.text


def test_source_results_link_to_manga_with_query(owner_client: TestClient) -> None:
    partial = owner_client.get(f"/search/source/{SOURCE.id}", params={"q": "saga t2"})
    assert "Sample Saga" in partial.text and "Other Story" not in partial.text
    assert 'href="/manga/7?q=saga%20t2"' in partial.text
    assert "/img/suwayomi?path=/api/v1/manga/7/thumbnail" in partial.text.replace("%2F", "/")
    assert 'data-results="1"' in partial.text  # read by search.js to sort the sources


def test_source_results_errors(owner_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    assert (
        "search.bad_request" not in owner_client.get("/search/source/abc", params={"q": "x"}).text
    )
    suwayomi.down = True
    partial = owner_client.get(f"/search/source/{SOURCE.id}", params={"q": "saga"})
    assert partial.status_code == 200
    assert "Sample Saga" not in partial.text
    assert 'data-results="0"' in partial.text


def test_manga_page_without_link_is_flat(owner_client: TestClient, mangadex: FakeMangaDex) -> None:
    mangadex.titles.clear()  # no clear match: nothing is linked on its own
    page = owner_client.get("/manga/7")
    assert page.status_code == 200
    assert "Sample Saga" in page.text
    assert 'hx-get="/manga/7/mangadex/suggest?title=Sample%20Saga' in page.text
    assert "Extra: Omake" in page.text


def test_clear_match_is_linked_on_first_visit(owner_client: TestClient) -> None:
    page = owner_client.get("/manga/7").text
    assert f"mangadex.org/title/{MD_ID}" in page
    assert page.count('<span class="badge badge-ok">Complete</span>') == 3
    assert ("Choisi automatiquement" in page) or ("Picked automatically" in page)
    link(owner_client)  # "C'est celui-ci" confirms it: the notice goes away
    page = owner_client.get("/manga/7").text
    assert ("Choisi automatiquement" not in page) and ("Picked automatically" not in page)


def test_removed_link_stays_removed(owner_client: TestClient) -> None:
    owner_client.get("/manga/7")
    owner_client.post("/manga/7/mangadex/remove", data={"csrf_token": csrf(owner_client)})
    page = owner_client.get("/manga/7").text
    assert 'hx-get="/manga/7/mangadex/suggest?title=Sample%20Saga' in page
    assert f"mangadex.org/title/{MD_ID}" not in page


def test_mangadex_suggestions_partial(owner_client: TestClient) -> None:
    partial = owner_client.get("/manga/7/mangadex/suggest", params={"title": "Sample Saga"})
    assert MD_ID in partial.text
    assert partial.text.index("Sample Saga") < partial.text.index("Side Stories")


def test_link_groups_chapters_by_volume(owner_client: TestClient) -> None:
    response = link(owner_client, f"https://mangadex.org/title/{MD_ID}/sample-saga")
    assert response.status_code == 303
    page = owner_client.get("/manga/7").text
    assert f"mangadex.org/title/{MD_ID}" in page
    # Volumes 1-3 complete (chapters 1-9 present), chapter 10 not yet in a volume.
    assert page.count('<span class="badge badge-ok">Complete</span>') == 3
    assert "2 versions" in page or "2 versions" in page  # chapter 4 from two teams
    assert "Hors tome" in page or "No volume" in page


def test_query_preselects_volume(owner_client: TestClient) -> None:
    link(owner_client)
    page = owner_client.get("/manga/7", params={"q": "sample saga tome 2"}).text
    assert 'id="request-title"' in page
    assert "4, 5, 6" not in page  # volumes, not chapters, are listed
    assert ("Tomes : 2" in page) or ("Volumes: 2" in page)


def test_query_without_link_asks_for_mangadex(
    owner_client: TestClient, mangadex: FakeMangaDex
) -> None:
    mangadex.titles.clear()
    page = owner_client.get("/manga/7", params={"q": "sample saga t2"}).text
    assert 'id="request-title"' in page
    assert ("MangaDex" in page) and ("t2" in page)


def test_query_for_chapters(owner_client: TestClient) -> None:
    page = owner_client.get("/manga/7", params={"q": "saga ch 3-4, 50"}).text
    assert ("Chapitres : 3, 4" in page) or ("Chapters: 3, 4" in page)
    assert "ch50" in page


def test_bad_mangadex_link(owner_client: TestClient) -> None:
    response = link(owner_client, "not a link", q="saga t1")
    assert response.headers["location"] == "/manga/7?q=saga%20t1&md_error=mangadex.bad_id"
    page = owner_client.get(response.headers["location"]).text
    assert "mangadex.org/title/" in page  # the explanation shows the expected format


def test_md_error_param_is_whitelisted(owner_client: TestClient) -> None:
    page = owner_client.get("/manga/7", params={"md_error": "<script>"})
    assert "<script>" not in page.text


def test_unlink_and_refresh(owner_client: TestClient, mangadex: FakeMangaDex) -> None:
    link(owner_client)
    owner_client.get("/manga/7")
    owner_client.post("/manga/7/mangadex/refresh", data={"csrf_token": csrf(owner_client)})
    owner_client.get("/manga/7")
    assert mangadex.calls.count(f"aggregate:{MD_ID}:fr") == 2
    owner_client.post("/manga/7/mangadex/remove", data={"csrf_token": csrf(owner_client)})

    async def read(db: Any) -> Any:
        return await container(owner_client).mangadex.get_link(db, 7)

    assert run_db(owner_client, read) is None


def test_mangadex_down_keeps_page_usable(owner_client: TestClient, mangadex: FakeMangaDex) -> None:
    link(owner_client)
    mangadex.down = True
    owner_client.post("/manga/7/mangadex/refresh", data={"csrf_token": csrf(owner_client)})
    page = owner_client.get("/manga/7")
    assert page.status_code == 200
    assert "Extra: Omake" in page.text
    assert "MangaDex" in page.text


def test_refresh_chapters(owner_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    response = owner_client.post(
        "/manga/7/refresh?q=x", data={"csrf_token": csrf(owner_client)}, follow_redirects=False
    )
    assert response.headers["location"] == "/manga/7?q=x"
    assert suwayomi.refresh_calls == 1


def test_unknown_manga(owner_client: TestClient) -> None:
    assert owner_client.get("/manga/999").status_code == 502


def test_local_source_label(owner_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    suwayomi.sources = [
        Source(id="0", name="Local source", display_name="Local source", lang="x", icon_url="")
    ]
    page = owner_client.get("/search", params={"q": "saga"}).text
    assert ("Dossier local" in page) or ("Local folder" in page)


def test_searches_and_opened_mangas_are_offered_again(owner_client: TestClient) -> None:
    finish_onboarding(owner_client)
    assert "Recent searches" not in owner_client.get("/search").text
    owner_client.get("/search", params={"q": "sample saga t2"})
    owner_client.get("/search", params={"q": "  Sample   Saga T2 "})  # same search
    owner_client.get("/search", params={"q": "tome 3"})  # no title: not kept
    owner_client.get("/manga/7")

    for page in (owner_client.get("/search").text, owner_client.get("/").text):
        assert page.count('href="/search?q=Sample%20Saga%20T2"') == 1
        assert "tome%203" not in page
        assert 'href="/manga/7"' in page and "Sample Saga" in page
    options = owner_client.get("/history/suggest").text
    assert options.count("<option") == 1 and 'value="Sample Saga T2"' in options
    assert 'list="search-history"' in owner_client.get("/library").text  # top search field

    response = owner_client.post(
        "/history/clear",
        data={"csrf_token": csrf(owner_client), "next": "/"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/"
    landing = owner_client.get("/search").text
    assert "Recent searches" not in landing and "Recently opened" not in landing


def manual(client: TestClient, volume: str, first: str, last: str, q: str = "") -> Any:
    return client.post(
        "/manga/7/volumes/manual",
        data={"volume": volume, "first": first, "last": last, "q": q, "csrf_token": csrf(client)},
        follow_redirects=False,
    )


def test_manual_volume_places_loose_chapters(owner_client: TestClient) -> None:
    link(owner_client)
    page = owner_client.get("/manga/7").text
    assert 'id="manual-volumes"' in page
    assert page.count('<span class="badge badge-ok">') == 3  # chapter 10 is loose

    response = manual(owner_client, "4", "10", "10", q="saga")
    assert response.status_code == 303
    assert response.headers["location"] == "/manga/7?q=saga#manual-volumes"
    page = owner_client.get("/manga/7").text
    assert page.count('<span class="badge badge-ok">') == 4  # volume 4 = chapter 10, complete
    assert ("à la main" in page) or ("by hand" in page)
    assert ("chapitres 10 à 10" in page) or ("chapters 10 to 10" in page)

    owner_client.post(
        "/manga/7/volumes/manual/remove", data={"volume": "4", "csrf_token": csrf(owner_client)}
    )
    page = owner_client.get("/manga/7").text
    assert page.count('<span class="badge badge-ok">') == 3


def test_manual_volume_errors_are_shown(owner_client: TestClient) -> None:
    response = manual(owner_client, "2", "9", "3")
    assert response.headers["location"] == (
        "/manga/7?ov_error=overrides.order&ov_volume=2&ov_first=9&ov_last=3#manual-volumes"
    )
    page = owner_client.get(response.headers["location"]).text
    assert ("inférieur ou égal" in page) or ("lower than or equal" in page)
    # What was typed comes back, so only the wrong field needs fixing.
    assert typed(page) == {"volume": "2", "first": "9", "last": "3"}
    assert "<script>" not in owner_client.get("/manga/7", params={"ov_error": "<script>"}).text


def typed(page: str) -> dict[str, str]:
    """Values prefilled in the manual-volume form."""
    form = page.split('action="/manga/7/volumes/manual"', 1)[1].split("</form>", 1)[0]
    return dict(re.findall(r'name="(volume|first|last)"[^>]*value="([^"]*)"', form))


def test_manual_volume_echo_is_numbers_only(owner_client: TestClient) -> None:
    params = {"ov_error": "overrides.invalid", "ov_volume": '"><b>x', "ov_first": "4,5"}
    page = owner_client.get("/manga/7", params=params).text
    assert "<b>x" not in page
    assert typed(page) == {"volume": "", "first": "4,5", "last": ""}
    # Without an error, nothing is prefilled.
    page = owner_client.get("/manga/7", params={"ov_volume": "12"}).text
    assert typed(page) == {"volume": "", "first": "", "last": ""}


def test_manual_volume_requires_owner(client: TestClient) -> None:
    response = client.post("/manga/7/volumes/manual", data={"volume": "1"}, follow_redirects=False)
    assert response.status_code in (303, 403)
