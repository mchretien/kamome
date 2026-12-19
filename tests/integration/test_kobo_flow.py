"""Kobo: the e-reader choice, Dropbox linking and delivery, USB downloads."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from kamome.adapters.dropbox import KOBO_FOLDER
from kamome.db.models import Delivery, JobLog
from tests.conftest import container, csrf, run_db
from tests.fakes import FakeDropbox, FakeKcc
from tests.integration.test_pipeline_flow import jobs, prepare, run_all

APP_KEY = "abc123def456"


def set_prefs(client: TestClient, **values: Any) -> None:
    async def write(db: Any) -> None:
        await container(client).prefs.set_many(
            db, {key.replace("__", "."): value for key, value in values.items()}
        )

    run_db(client, write)


def pref(client: TestClient, key: str) -> Any:
    async def read(db: Any) -> Any:
        return await container(client).prefs.get(db, key)

    return run_db(client, read)


def link_dropbox(client: TestClient) -> None:
    set_prefs(client, dropbox__app_key=APP_KEY, dropbox__refresh_token=f"refresh-{APP_KEY}")


def logs(client: TestClient, job_id: int) -> list[str]:
    async def load(db: Any) -> list[str]:
        rows = await db.scalars(select(JobLog.event).where(JobLog.job_id == job_id))
        return list(rows.all())

    return run_db(client, load)


@pytest.fixture
def kobo_client(owner_client: TestClient) -> TestClient:
    owner_client.get("/lang/fr", follow_redirects=False)
    set_prefs(owner_client, reader__kind="kobo", kobo__profile="KoS")
    return owner_client


def test_choosing_a_kobo_leads_to_the_dropbox_step(owner_client: TestClient) -> None:
    page = owner_client.get("/onboarding/kindle").text
    assert 'value="kobo"' in page and "Kobo Libra Colour" in page
    token = csrf(owner_client)
    bad = owner_client.post(
        "/onboarding/kindle",
        data={"csrf_token": token, "reader_kind": "kobo", "kobo_profile": "KPW6"},
    )
    assert bad.status_code == 400  # a Kindle model is not a Kobo model

    response = owner_client.post(
        "/onboarding/kindle",
        data={"csrf_token": token, "reader_kind": "kobo", "kobo_profile": "KoS"},
        follow_redirects=False,
    )  # no Kindle address needed
    assert response.headers["location"] == "/onboarding/dropbox"
    assert pref(owner_client, "reader.kind") == "kobo"
    assert pref(owner_client, "kobo.profile") == "KoS"
    step = owner_client.get("/onboarding/dropbox").text
    assert 'href="/onboarding/dropbox"' in step and 'href="/onboarding/smtp"' not in step
    assert "kobo.com/dropbox" in step and "files.content.write" in step
    assert 'href="/onboarding/sources"' in owner_client.get("/onboarding/dropbox").text
    assert (
        'href="/onboarding/dropbox" class="btn btn-ghost"'
        in owner_client.get("/onboarding/sources").text
    )  # "back" follows the Kobo steps


def test_dropbox_is_linked_with_a_pasted_code(
    owner_client: TestClient, dropbox: FakeDropbox
) -> None:
    set_prefs(owner_client, reader__kind="kobo")
    token = csrf(owner_client)
    bad = owner_client.post(
        "/onboarding/dropbox/key", data={"csrf_token": token, "dropbox_app_key": "no!"}
    )
    assert bad.status_code == 400
    saved = owner_client.post(
        "/onboarding/dropbox/key",
        data={"csrf_token": token, "dropbox_app_key": APP_KEY.upper()},
        follow_redirects=False,
    )
    assert saved.status_code == 303 and pref(owner_client, "dropbox.app_key") == APP_KEY

    authorize = owner_client.get("/onboarding/dropbox/authorize", follow_redirects=False)
    target = urlsplit(authorize.headers["location"])
    query = parse_qs(target.query)
    assert target.netloc == "www.dropbox.com"
    assert query["client_id"] == [APP_KEY] and query["code_challenge_method"] == ["S256"]
    assert query["token_access_type"] == ["offline"]

    wrong = owner_client.post(
        "/onboarding/dropbox/code", data={"csrf_token": token, "dropbox_code": "nope"}
    )
    assert wrong.status_code == 400
    assert "Code refus" in wrong.text or "refused the code" in wrong.text
    linked = owner_client.post(
        "/onboarding/dropbox/code", data={"csrf_token": token, "dropbox_code": "good-code"}
    )
    assert linked.status_code == 200
    assert "Sample Owner" in linked.text
    assert f"refresh-{APP_KEY}" not in linked.text  # the token is never shown
    assert pref(owner_client, "dropbox.refresh_token") == f"refresh-{APP_KEY}"
    assert pref(owner_client, "dropbox.pkce_verifier") == ""  # used once
    assert len(dropbox.verifiers[0]) >= 43

    owner_client.post("/onboarding/dropbox/disconnect", data={"csrf_token": token})
    assert dropbox.revoked == ["access-token"]
    assert pref(owner_client, "dropbox.refresh_token") == ""


def test_missing_kobo_folder_is_pointed_out(owner_client: TestClient, dropbox: FakeDropbox) -> None:
    dropbox.folder = False
    set_prefs(
        owner_client, reader__kind="kobo", dropbox__app_key=APP_KEY, dropbox__pkce_verifier="v" * 50
    )
    owner_client.get("/lang/en", follow_redirects=False)
    page = owner_client.post(
        "/onboarding/dropbox/code",
        data={"csrf_token": csrf(owner_client), "dropbox_code": "good-code"},
    ).text
    assert "Rakuten Kobo" in page and "folder is missing" in page


def test_books_go_to_the_kobo_dropbox_folder(
    kobo_client: TestClient, dropbox: FakeDropbox, kcc: FakeKcc
) -> None:
    link_dropbox(kobo_client)
    prepare(kobo_client, chapter="3")
    run_all(kobo_client)
    [job] = jobs(kobo_client)
    assert job.status == "done"
    assert kcc.jobs[-1].profile == "KoS"  # pages sized for the Kobo model
    [(path, size)] = dropbox.files.items()
    assert path == f"{KOBO_FOLDER}/Sample Saga - Chapitre 3.kepub.epub" and size == kcc.size
    assert "job.dropbox_sent" in logs(kobo_client, job.id)

    # Delivered: the file leaves the server, the history entry stays.
    assert "job.file_dropped" in logs(kobo_client, job.id)
    library = kobo_client.get("/library").text
    assert "dans Dropbox" in library and "Renvoyer sur la Kobo" in library
    assert "plus sur le serveur" in library
    assert f'action="/library/{job.file_id}/rebuild"' in library
    assert "/download/kobo" not in library and "/download/kindle" not in library
    assert kobo_client.get(f"/library/{job.file_id}/download/kobo").status_code == 404
    detail = kobo_client.get(f"/activity/{job.id}").text
    assert "/download/kobo" not in detail and "Fichier effacé du serveur" in detail


def test_a_book_waiting_for_usb_can_be_downloaded(
    kobo_client: TestClient, dropbox: FakeDropbox
) -> None:
    prepare(kobo_client, chapter="3")
    run_all(kobo_client)
    [job] = jobs(kobo_client)
    library = kobo_client.get("/library").text
    assert f'href="/library/{job.file_id}/download/kobo"' in library
    usb = kobo_client.get(f"/library/{job.file_id}/download/kobo")
    assert usb.status_code == 200
    assert "Chapitre%203.kepub.epub" in usb.headers["content-disposition"]
    assert "/download/kobo" in kobo_client.get(f"/activity/{job.id}").text


def test_without_dropbox_books_wait_for_usb(kobo_client: TestClient, dropbox: FakeDropbox) -> None:
    prepare(kobo_client, chapter="3")
    run_all(kobo_client)
    [job] = jobs(kobo_client)
    assert job.status == "done" and not dropbox.files
    assert "job.kobo_usb" in logs(kobo_client, job.id)
    library = kobo_client.get("/library").text
    assert "Dropbox n&#39;est pas relié" in library and "Envoyer sur la Kobo" not in library
    assert "Dropbox n&#39;est pas relié" in kobo_client.get("/subscriptions").text


def test_library_button_sends_again_and_failures_are_reported(
    kobo_client: TestClient, dropbox: FakeDropbox
) -> None:
    link_dropbox(kobo_client)
    prepare(kobo_client, chapter="3")
    run_all(kobo_client)
    [job] = jobs(kobo_client)
    dropbox.files.clear()
    dropbox.fail = "dropbox.auth"
    kobo_client.post(
        f"/library/{job.file_id}/send", data={"csrf_token": csrf(kobo_client), "force": "1"}
    )
    run_all(kobo_client)
    send = jobs(kobo_client)[-1]
    assert send.status == "failed" and send.error == "dropbox.auth"
    assert "Reliez Dropbox à nouveau" in kobo_client.get(f"/activity/{send.id}").text

    dropbox.fail = None
    kobo_client.post(
        f"/library/{job.file_id}/send", data={"csrf_token": csrf(kobo_client), "force": "1"}
    )
    run_all(kobo_client)
    assert jobs(kobo_client)[-1].status == "done" and len(dropbox.files) == 1


def test_a_full_dropbox_drops_only_the_oldest_kamome_books(
    kobo_client: TestClient, dropbox: FakeDropbox, kcc: FakeKcc
) -> None:
    link_dropbox(kobo_client)
    dropbox.files["/Apps/Rakuten Kobo/My own book.epub"] = 100
    dropbox.free = kcc.size * 2 + 8 * 1024 * 1024
    for chapter in ("3", "4", "6"):
        prepare(kobo_client, chapter=chapter)
        run_all(kobo_client)
    assert [j.status for j in jobs(kobo_client)] == ["done"] * 3
    assert dropbox.deleted == [f"{KOBO_FOLDER}/Sample Saga - Chapitre 3.kepub.epub"]
    assert "/Apps/Rakuten Kobo/My own book.epub" in dropbox.files  # never touched
    assert len(dropbox.files) == 3

    async def statuses(db: Any) -> list[str]:
        rows = await db.scalars(
            select(Delivery.status).where(Delivery.channel == "dropbox").order_by(Delivery.id)
        )
        return list(rows.all())

    assert run_db(kobo_client, statuses) == ["removed", "sent", "sent"]
