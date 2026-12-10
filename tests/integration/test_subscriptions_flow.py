"""Subscribing from the manga page and managing subscriptions."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from kamome.db.models import Job, Subscription
from tests.conftest import csrf, run_db
from tests.fakes import LOCAL, FakeSuwayomi
from tests.integration.test_pipeline_flow import fr_client  # noqa: F401 - fixture


def post(client: TestClient, url: str, **fields: Any) -> Any:
    return client.post(url, data={"csrf_token": csrf(client), **fields}, follow_redirects=False)


def subs(client: TestClient) -> list[Subscription]:
    async def load(db: Any) -> list[Subscription]:
        return list((await db.scalars(select(Subscription))).all())

    return run_db(client, load)


def jobs(client: TestClient) -> list[Job]:
    async def load(db: Any) -> list[Job]:
        return list((await db.scalars(select(Job).order_by(Job.id))).all())

    return run_db(client, load)


def test_subscription_pages_require_owner(client: TestClient) -> None:
    assert client.get("/subscriptions", follow_redirects=False).status_code == 303
    assert post(client, "/manga/7/subscribe").status_code == 303
    assert subs(client) == []


def test_subscribe_with_catch_up_and_manage(fr_client: TestClient) -> None:  # noqa: F811
    page = fr_client.get("/manga/7")
    assert 'action="/manga/7/subscribe"' in page.text
    response = post(fr_client, "/manga/7/subscribe", mode="catch_up", catch_up="2")
    assert response.headers["location"] == "/manga/7"
    [sub] = subs(fr_client)
    assert [j.title for j in jobs(fr_client)] == [
        "Sample Saga - Chapitre 9",
        "Sample Saga - Chapitre 10",
    ]
    page = fr_client.get("/manga/7")
    assert "Abonné" in page.text and 'action="/manga/7/subscribe"' not in page.text

    listing = fr_client.get("/subscriptions")
    assert "Sample Saga" in listing.text and "2 en cours" in listing.text
    post(fr_client, f"/subscriptions/{sub.id}/pause")
    assert subs(fr_client)[0].status == "paused"
    assert "En pause" in fr_client.get("/subscriptions").text
    post(fr_client, f"/subscriptions/{sub.id}/resume", next="/manga/7")
    assert subs(fr_client)[0].status == "active"
    post(fr_client, "/subscriptions/interval", minutes="120")
    assert "120" in fr_client.get("/subscriptions").text
    assert (
        "/subscriptions?checking=1" in post(fr_client, "/subscriptions/check").headers["location"]
    )
    post(fr_client, f"/subscriptions/{sub.id}/delete")
    assert subs(fr_client) == []


def test_subscribe_from_next_chapter(fr_client: TestClient) -> None:  # noqa: F811
    post(fr_client, "/manga/7/subscribe", mode="next")
    assert len(subs(fr_client)) == 1 and jobs(fr_client) == []
    assert "Aucun chapitre livré" in fr_client.get("/subscriptions").text


def test_local_source_subscription_is_refused(
    fr_client: TestClient,  # noqa: F811
    suwayomi: FakeSuwayomi,
) -> None:
    suwayomi.mangas[7] = replace(suwayomi.mangas[7], source=LOCAL)
    assert 'action="/manga/7/subscribe"' not in fr_client.get("/manga/7").text
    response = post(fr_client, "/manga/7/subscribe", mode="next")
    assert "sub_error=subscription.local_source" in response.headers["location"]
    page = fr_client.get(response.headers["location"])
    assert "source locale ne peuvent pas être suivis" in page.text
    assert subs(fr_client) == []


def test_empty_subscriptions_page(fr_client: TestClient) -> None:  # noqa: F811
    page = fr_client.get("/subscriptions")
    assert "Aucun abonnement" in page.text
    assert 'href="/subscriptions"' in page.text
