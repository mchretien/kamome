"""Activity: running, finished and failed jobs, with logs, retry, cancel and
removal from the history."""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from kamome.db.models import Job, JobLog, LibraryFile
from kamome.services.jobs import ACTIVE
from kamome.web.deps import ContainerDep, SessionDep
from kamome.web.routes.library import reader_context
from kamome.web.routes.pages import safe_next
from kamome.web.security import OwnerDep
from kamome.web.templating import render

router = APIRouter()


def log_params(entry: JobLog) -> dict[str, str]:
    try:
        raw = json.loads(entry.params or "{}")
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


async def _jobs_context(container: ContainerDep, db: SessionDep) -> dict[str, object]:
    jobs = await container.jobs.recent(db)
    return {
        "jobs": jobs,
        "polling": any(j.status in ACTIVE for j in jobs),
        "has_history": any(j.status not in ACTIVE for j in jobs),
    }


@router.get("/activity", response_class=HTMLResponse)
async def activity_page(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    return render(request, "activity.html", await _jobs_context(container, db))


@router.get("/activity/jobs", response_class=HTMLResponse)
async def activity_jobs(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    """The job list alone, polled by HTMX while something is running."""
    return render(request, "partials/job_list.html", await _jobs_context(container, db))


async def _job_context(container: ContainerDep, db: SessionDep, job_id: int) -> dict[str, object]:
    job = await db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404)
    logs = await container.jobs.logs(db, job_id)
    file = await db.get(LibraryFile, job.file_id) if job.file_id is not None else None
    return {
        "job": job,
        # The file may already be gone (delivered, downloaded, or too old).
        "file_available": file is not None and container.library.available(file),
        "logs": [(entry, log_params(entry)) for entry in logs],
        "polling": job.status in ACTIVE,
        **await reader_context(container, db),
    }


@router.get("/activity/{job_id}", response_class=HTMLResponse)
async def job_page(
    request: Request, job_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    return render(request, "job.html", await _job_context(container, db, job_id))


@router.get("/activity/{job_id}/detail", response_class=HTMLResponse)
async def job_detail(
    request: Request, job_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    return render(request, "partials/job_detail.html", await _job_context(container, db, job_id))


@router.post("/activity/{job_id}/retry")
async def job_retry(
    job_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    await container.jobs.retry(db, job_id)
    return RedirectResponse(f"/activity/{job_id}", status_code=303)


@router.post("/activity/clear")
async def activity_clear(
    container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    """Empty the history; running and waiting jobs stay."""
    await container.jobs.delete(db, await container.jobs.finished_ids(db))
    return RedirectResponse("/activity", status_code=303)


@router.post("/activity/{job_id}/cancel")
async def job_cancel(
    request: Request, job_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    """A waiting job is cancelled at once; a running one is stopped, and the
    page waits a few seconds for it so it already shows as cancelled. Either
    way its chapters leave Suwayomi's download queue."""
    if await container.jobs.cancel(db, job_id):
        await container.pipeline.release_downloads(job_id)
    elif container.pipeline.cancel(job_id):
        await container.pipeline.wait_stopped(job_id)
    elif await container.jobs.abandon(db, job_id):
        await container.pipeline.release_downloads(job_id)
    form = await request.form()
    return RedirectResponse(safe_next(str(form.get("next") or "/activity")), status_code=303)


@router.post("/activity/{job_id}/delete")
async def job_delete(
    job_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    await container.jobs.delete(db, [job_id])
    return RedirectResponse("/activity", status_code=303)
