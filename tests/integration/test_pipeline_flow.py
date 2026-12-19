"""Manga page actions, Activity and Library pages (fake Suwayomi, MangaDex, KCC)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from kamome.adapters.azw3 import Azw3Error
from kamome.db.models import Job, JobLog
from tests.conftest import container, csrf, run_db
from tests.fakes import LOCAL, FakeSuwayomi
from tests.integration.test_catalog_flow import link


def prepare(client: TestClient, **fields: Any) -> Any:
    return client.post(
        "/manga/7/prepare",
        data={"csrf_token": csrf(client), **fields},
        follow_redirects=False,
    )


def jobs(client: TestClient) -> list[Job]:
    async def load(db: Any) -> list[Job]:
        return list((await db.scalars(select(Job).order_by(Job.id))).all())

    return run_db(client, load)


def run_all(client: TestClient) -> None:
    for job in jobs(client):
        if job.status == "queued":
            client.portal.call(container(client).pipeline.process, job.id)  # type: ignore[union-attr]


@pytest.fixture
def fr_client(owner_client: TestClient) -> TestClient:
    """Book titles follow the interface language; these tests use French."""
    owner_client.get("/lang/fr", follow_redirects=False)
    return owner_client


def test_pages_require_owner(client: TestClient) -> None:
    for url in ("/library", "/activity", "/activity/1", "/library/1/download"):
        assert client.get(url, follow_redirects=False).status_code == 303
    response = client.post(
        "/manga/7/prepare", data={"csrf_token": csrf(client)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert jobs(client) == []


def test_manga_page_has_enabled_actions(owner_client: TestClient) -> None:
    link(owner_client)
    page = owner_client.get("/manga/7", params={"q": "sample saga tome 2"})
    assert 'id="prepare-form"' in page.text
    assert 'form="prepare-form" name="volume" value="2"' in page.text
    assert 'name="chapter" value="5"' in page.text  # per-chapter "Send"
    assert 'action="/manga/7/prepare"' in page.text


def test_send_one_chapter(fr_client: TestClient) -> None:
    response = prepare(fr_client, chapter="4")
    assert response.status_code == 303 and response.headers["location"] == "/activity"
    [job] = jobs(fr_client)
    assert job.kind == "chapter" and job.number == "4"
    assert job.chapter_ids == "[11]"  # the downloaded/newest variant of the duplicate
    activity = fr_client.get("/activity")
    assert "Sample Saga - Chapitre 4" in activity.text
    assert 'hx-trigger="every 2s"' in activity.text  # polls while active


def test_prepare_complete_volumes(fr_client: TestClient) -> None:
    link(fr_client)
    response = prepare(fr_client, volume=["1", "2", "99"])
    assert response.headers["location"] == "/activity"
    titles = [j.title for j in jobs(fr_client)]
    assert titles == ["Sample Saga - Tome 01", "Sample Saga - Tome 02"]
    prepare(fr_client, volume="1")  # already queued: not duplicated
    assert len(jobs(fr_client)) == 2


def test_incomplete_volume_asks_first(fr_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    manga = suwayomi.mangas[7]
    suwayomi.mangas[7] = replace(
        manga, chapters=tuple(c for c in manga.chapters if c.number != 5.0)
    )
    link(fr_client)
    page = prepare(fr_client, volume=["1", "2"])
    assert page.status_code == 200
    assert "Préparer quand même" in page.text and 'name="mode" value="complete"' in page.text
    assert jobs(fr_client) == []

    prepare(fr_client, volume=["1", "2"], mode="complete")
    assert [j.number for j in jobs(fr_client)] == ["1"]

    prepare(fr_client, volume=["2"], mode="anyway")
    volume2 = jobs(fr_client)[-1]
    assert volume2.number == "2" and volume2.chapter_numbers == '["4", "6"]'


def test_wait_with_only_incomplete_volumes_goes_back(
    owner_client: TestClient, suwayomi: FakeSuwayomi
) -> None:
    manga = suwayomi.mangas[7]
    suwayomi.mangas[7] = replace(
        manga, chapters=tuple(c for c in manga.chapters if c.number != 2.0)
    )
    link(owner_client)
    response = prepare(owner_client, volume="1", mode="complete", q="saga t1")
    assert response.headers["location"] == "/manga/7?q=saga%20t1"
    assert jobs(owner_client) == []


def test_full_flow_to_library(fr_client: TestClient) -> None:
    prepare(fr_client, chapter="3")
    run_all(fr_client)
    [job] = jobs(fr_client)
    assert job.status == "done"
    detail = fr_client.get(f"/activity/{job.id}")
    assert "Rangé dans la bibliothèque" in detail.text
    assert "every 2s" not in detail.text  # finished: no more polling
    library = fr_client.get("/library")
    assert "Sample Saga" in library.text and "Chapitre 3" in library.text
    download = fr_client.get(f"/library/{job.file_id}/download")
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/epub+zip"
    assert "Sample%20Saga%20-%20Chapitre%203.epub" in download.headers["content-disposition"]
    assert download.content.startswith(b"PK")

    # Deleting removes the file only: the entry stays and can be built again.
    fr_client.post(f"/library/{job.file_id}/delete", data={"csrf_token": csrf(fr_client)})
    assert fr_client.get(f"/library/{job.file_id}/download").status_code == 404
    library = fr_client.get("/library").text
    assert "Chapitre 3" in library and "plus sur le serveur" in library
    assert f'action="/library/{job.file_id}/rebuild"' in library
    assert f'href="/library/{job.file_id}/download"' not in library

    rebuilt = fr_client.post(
        f"/library/{job.file_id}/rebuild",
        data={"csrf_token": csrf(fr_client), "mode": "download"},
        follow_redirects=False,
    )
    again = jobs(fr_client)[-1]
    assert rebuilt.headers["location"] == f"/activity/{again.id}"
    assert again.id != job.id and again.download_only and again.number == "3"
    run_all(fr_client)
    detail = fr_client.get(f"/activity/{again.id}").text
    assert "Prêt : le fichier est à télécharger ici" in detail
    assert f"/library/{job.file_id}/download" in detail  # same history entry
    assert fr_client.get(f"/library/{job.file_id}/download").status_code == 200


def test_rebuild_errors_are_shown_in_the_library(
    fr_client: TestClient, suwayomi: FakeSuwayomi
) -> None:
    prepare(fr_client, chapter="3")
    run_all(fr_client)
    [job] = jobs(fr_client)
    fr_client.post(f"/library/{job.file_id}/delete", data={"csrf_token": csrf(fr_client)})
    manga = suwayomi.mangas[7]
    suwayomi.mangas[7] = replace(manga, chapters=manga.chapters[3:4])  # chapter 3 is gone
    response = fr_client.post(
        f"/library/{job.file_id}/rebuild",
        data={"csrf_token": csrf(fr_client), "mode": "download"},
        follow_redirects=True,
    )
    assert "la source ne propose plus tous ses chapitres" in response.text
    bad = fr_client.post(
        f"/library/{job.file_id}/rebuild", data={"csrf_token": csrf(fr_client), "mode": "x"}
    )
    assert bad.status_code == 400


class FakeAzw3:
    available = True

    def __init__(self) -> None:
        self.calls = 0
        self.fail = False

    async def convert(self, epub: Path, target: Path) -> Path:
        self.calls += 1
        if self.fail:
            raise Azw3Error("azw3.failed", "boom")
        target.write_bytes(b"BOOKMOBI from " + epub.name.encode())
        return target


def test_kindle_copy_is_built_once_and_removed_with_the_book(fr_client: TestClient) -> None:
    azw3 = FakeAzw3()
    container(fr_client).azw3 = azw3  # type: ignore[assignment]
    prepare(fr_client, chapter="3")
    run_all(fr_client)
    [job] = jobs(fr_client)
    assert f"/library/{job.file_id}/download/kindle" in fr_client.get("/library").text
    assert f"/library/{job.file_id}/download/kindle" in fr_client.get(f"/activity/{job.id}").text

    for _ in range(2):
        download = fr_client.get(f"/library/{job.file_id}/download/kindle")
        assert download.status_code == 200
        assert download.headers["content-type"] == "application/vnd.amazon.ebook"
        assert "Chapitre%203.azw3" in download.headers["content-disposition"]
    assert azw3.calls == 1  # cached next to the EPUB

    library = container(fr_client).library
    copies = list(library.root.rglob("*.azw3"))
    assert len(copies) == 1
    fr_client.post(f"/library/{job.file_id}/delete", data={"csrf_token": csrf(fr_client)})
    assert not copies[0].exists()


def test_kindle_conversion_failure_is_reported(fr_client: TestClient) -> None:
    azw3 = FakeAzw3()
    azw3.fail = True
    container(fr_client).azw3 = azw3  # type: ignore[assignment]
    prepare(fr_client, chapter="3")
    run_all(fr_client)
    [job] = jobs(fr_client)
    response = fr_client.get(f"/library/{job.file_id}/download/kindle", follow_redirects=True)
    assert "Impossible de préparer le fichier Kindle" in response.text
    assert fr_client.get("/library/999/download/kindle").status_code == 404


def test_failed_job_can_be_retried(fr_client: TestClient, kcc: Any) -> None:
    kcc.fail = True
    prepare(fr_client, chapter="3")
    run_all(fr_client)
    [job] = jobs(fr_client)
    page = fr_client.get(f"/activity/{job.id}")
    assert "La conversion KCC a échoué." in page.text and "boom" in page.text
    kcc.fail = False
    fr_client.post(f"/activity/{job.id}/retry", data={"csrf_token": csrf(fr_client)})
    run_all(fr_client)
    assert jobs(fr_client)[0].status == "done"


def test_cancel_queued_job(owner_client: TestClient) -> None:
    prepare(owner_client, chapter="3")
    [job] = jobs(owner_client)
    owner_client.post(f"/activity/{job.id}/cancel", data={"csrf_token": csrf(owner_client)})
    assert jobs(owner_client)[0].status == "cancelled"
    assert "every 2s" not in owner_client.get("/activity/jobs").text


def test_library_send_button_queues_a_send_job(owner_client: TestClient) -> None:
    prepare(owner_client, chapter="3")
    run_all(owner_client)
    file_id = jobs(owner_client)[0].file_id
    page = owner_client.get("/library")
    assert f'action="/library/{file_id}/send"' not in page.text  # mail not configured
    owner_client.post(f"/library/{file_id}/send", data={"csrf_token": csrf(owner_client)})
    send = jobs(owner_client)[-1]
    assert send.kind == "send" and send.file_id == file_id


def test_unknown_items_are_404(owner_client: TestClient) -> None:
    assert owner_client.get("/activity/999").status_code == 404
    assert owner_client.get("/library/999/download").status_code == 404
    token = {"csrf_token": csrf(owner_client)}
    assert owner_client.post("/library/999/delete", data=token).status_code == 404


def test_local_source_cannot_be_prepared(owner_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    suwayomi.mangas[7] = replace(suwayomi.mangas[7], source=LOCAL)
    page = owner_client.get("/manga/7")
    assert 'id="prepare-form"' not in page.text
    assert 'name="chapter"' not in page.text
    assert "source locale" in page.text.lower() or "local source" in page.text.lower()
    response = prepare(owner_client, chapter="3")
    assert response.headers["location"] == "/manga/7"
    assert jobs(owner_client) == []


def test_whole_volume_item_is_prepared_alone(fr_client: TestClient, suwayomi: FakeSuwayomi) -> None:
    from kamome.domain.volumes import SourceChapter

    manga = suwayomi.mangas[7]
    packaged = SourceChapter(id=500, number=1.0, name="Volume 1")
    chapters = tuple(c for c in manga.chapters if c.number not in (1.0, 2.0, 3.0))
    suwayomi.mangas[7] = replace(manga, chapters=(packaged, *chapters))
    page = fr_client.get("/manga/7")
    assert "tome entier" in page.text
    prepare(fr_client, volume="1")
    [job] = jobs(fr_client)
    assert job.chapter_ids == "[500]" and job.title == "Sample Saga - Tome 01"


def test_volume_picker_and_typed_range(fr_client: TestClient) -> None:
    link(fr_client)
    page = fr_client.get("/manga/7")
    assert "data-volume-picker" in page.text and "Tous les tomes" in page.text
    assert "data-pick-all" in page.text and 'data-pick="none"' not in page.text
    assert "js/volumes.js" in page.text
    prepare(fr_client, volume_range="1-2", mode="anyway")
    assert sorted(j.number for j in jobs(fr_client)) == ["1", "2"]


def test_owner_notice_after_kindle_delivery(fr_client: TestClient, smtp_mailer: Any) -> None:
    run_db(
        fr_client,
        lambda db: container(fr_client).prefs.set_many(
            db,
            {
                "kindle.email": "reader@kindle.com",
                "smtp.host": "smtp.example.org",
                "smtp.username": "bot@example.org",
                "owner.email": "me@example.org",
            },
        ),
    )
    link(fr_client)
    prepare(fr_client, chapter="3")
    run_all(fr_client)
    recipients = [m["To"] for m in smtp_mailer.sent]
    assert recipients == ["reader@kindle.com", "me@example.org"]
    assert smtp_mailer.sent[1]["Subject"] == "Nouveau sur votre Kindle : Sample Saga - Chapitre 3"


class HangingKcc:
    """A conversion that never ends until it is cancelled."""

    def __init__(self) -> None:
        self.stopped = False

    async def convert(self, job: Any) -> Path:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.stopped = True
            raise
        raise AssertionError("unreachable")


def wait_for(check: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def test_running_job_can_be_cancelled(fr_client: TestClient) -> None:
    pipeline = container(fr_client).pipeline
    kcc = HangingKcc()
    pipeline.converter = kcc
    prepare(fr_client, chapter="3")
    [job] = jobs(fr_client)
    running = fr_client.portal.start_task_soon(pipeline.process, job.id)  # type: ignore[union-attr]
    wait_for(lambda: jobs(fr_client)[0].step == "convert")
    page = fr_client.get(f"/activity/{job.id}").text
    assert f'action="/activity/{job.id}/cancel"' in page  # offered while running

    response = fr_client.post(
        f"/activity/{job.id}/cancel",
        data={"csrf_token": csrf(fr_client), "next": f"/activity/{job.id}"},
        follow_redirects=False,
    )
    assert response.headers["location"] == f"/activity/{job.id}"
    # The cancel button waits for the job to stop: the next page says so.
    assert jobs(fr_client)[0].status == "cancelled"
    running.result(timeout=5)
    [cancelled] = jobs(fr_client)
    assert cancelled.status == "cancelled" and cancelled.finished_at is not None
    assert kcc.stopped  # KCC itself was stopped
    assert not (pipeline.work_dir / f"job-{job.id}").exists()
    assert "Annulé" in fr_client.get(f"/activity/{job.id}").text
    assert not pipeline.cancel(job.id)  # nothing running any more


def test_finished_jobs_can_be_removed_from_the_history(fr_client: TestClient) -> None:
    prepare(fr_client, chapter="3")
    run_all(fr_client)
    prepare(fr_client, chapter="6")
    done, waiting = jobs(fr_client)
    assert done.status == "done" and waiting.status == "queued"
    token = csrf(fr_client)

    fr_client.post(f"/activity/{waiting.id}/delete", data={"csrf_token": token})
    assert len(jobs(fr_client)) == 2  # an active job is never deleted
    page = fr_client.get("/activity").text
    assert f'action="/activity/{done.id}/delete"' in page
    assert f'action="/activity/{waiting.id}/delete"' not in page
    assert 'action="/activity/clear"' in page

    fr_client.post("/activity/clear", data={"csrf_token": token})
    assert [j.id for j in jobs(fr_client)] == [waiting.id]
    assert fr_client.get(f"/activity/{done.id}").status_code == 404
    assert "Chapitre 3" in fr_client.get("/library").text  # the file stays

    async def logs(db: Any) -> int:
        return len((await db.scalars(select(JobLog).where(JobLog.job_id == done.id))).all())

    assert run_db(fr_client, logs) == 0


def test_stuck_running_job_can_still_be_cancelled(owner_client: TestClient) -> None:
    """A job left 'running' that the worker is not on would spin forever."""
    prepare(owner_client, chapter="3")
    [job] = jobs(owner_client)

    async def mark_running(db: Any) -> None:
        row = await db.get(Job, job.id)
        row.status, row.step = "running", "download"
        await db.commit()

    run_db(owner_client, mark_running)
    owner_client.post(f"/activity/{job.id}/cancel", data={"csrf_token": csrf(owner_client)})
    assert jobs(owner_client)[0].status == "cancelled"
    assert "every 2s" not in owner_client.get("/activity/jobs").text
