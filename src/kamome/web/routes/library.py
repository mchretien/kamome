"""Library: download (EPUB, AZW3 for a Kindle, KEPUB for a Kobo), send, delete."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from kamome.adapters.azw3 import AZW3_MEDIA_TYPE, Azw3Error
from kamome.db.models import LibraryFile
from kamome.domain import readers
from kamome.domain.delivery import Channel
from kamome.domain.kindle import attachment_limit_bytes
from kamome.domain.readers import kobo_filename
from kamome.logging_setup import get_logger
from kamome.services.kindle_mail import smtp_config
from kamome.web.deps import ContainerDep, SessionDep
from kamome.web.security import OwnerDep
from kamome.web.templating import render

log = get_logger(__name__)
router = APIRouter()
EPUB_MEDIA_TYPE = "application/epub+zip"


@router.get("/library", response_class=HTMLResponse)
async def library_page(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    files = await container.library.files(db)
    limit = attachment_limit_bytes(int(await container.prefs.get(db, "mail.max_attachment_mb")))
    config = await smtp_config(container.prefs, db)
    kindle = str(await container.prefs.get(db, "kindle.email"))
    retention = int(await container.prefs.get(db, "library.retention_days"))
    reader = await reader_context(container, db)
    channel = Channel.DROPBOX if reader["reader"] == readers.KOBO else Channel.EMAIL
    return render(
        request,
        "library.html",
        {
            **reader,
            "files": files,
            "email_status": await container.library.email_status(db, channel),
            "limit": limit,
            "mail_ready": bool(kindle and config is not None and config.sender),
            "retention_days": retention,
            "sent": request.query_params.get("sent") == "1",
            "kindle_error": request.query_params.get("kindle_error"),
        },
    )


async def reader_context(container: ContainerDep, db: SessionDep) -> dict[str, object]:
    """Which e-reader the buttons are for, and whether Dropbox is connected."""
    kind = str(await container.prefs.get(db, "reader.kind"))
    return {
        "reader": readers.KOBO if kind == readers.KOBO else readers.KINDLE,
        "dropbox_ready": bool(
            await container.prefs.get(db, "dropbox.app_key")
            and await container.prefs.get(db, "dropbox.refresh_token")
        ),
        "kindle_download": container.azw3.available,
    }


async def _file(db: SessionDep, file_id: int) -> LibraryFile:
    file = await db.get(LibraryFile, file_id)
    if file is None:
        raise HTTPException(status_code=404)
    return file


@router.get("/library/{file_id}/download")
async def library_download(
    file_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> FileResponse:
    file = await _file(db, file_id)
    path = container.library.path_of(file)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type=EPUB_MEDIA_TYPE, filename=file.filename)


@router.get("/library/{file_id}/download/kobo")
async def library_download_kobo(
    file_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> FileResponse:
    """The same EPUB under a .kepub.epub name, to drag onto a Kobo over USB."""
    file = await _file(db, file_id)
    path = container.library.path_of(file)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type=EPUB_MEDIA_TYPE, filename=kobo_filename(file.filename))


@router.get("/library/{file_id}/download/kindle")
async def library_download_kindle(
    file_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> Response:
    """AZW3 copy, to drag onto a Kindle over USB. Built once, then cached next
    to the EPUB (and dropped with it)."""
    file = await _file(db, file_id)
    epub = container.library.path_of(file)
    if epub is None or not epub.is_file():
        raise HTTPException(status_code=404)
    target = container.library.kindle_copy(epub)
    if not target.is_file() or target.stat().st_mtime < epub.stat().st_mtime:
        try:
            await container.azw3.convert(epub, target)
        except Azw3Error as exc:
            log.warning("azw3.failed", file_id=file_id, error=exc.code, detail=exc.detail)
            return RedirectResponse(f"/library?kindle_error={exc.code}", status_code=303)
    return FileResponse(
        target, media_type=AZW3_MEDIA_TYPE, filename=container.library.kindle_filename(file)
    )


@router.post("/library/{file_id}/send")
async def library_send(
    request: Request, file_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    form = await request.form()
    file = await _file(db, file_id)
    await container.jobs.submit_send(db, file, force=form.get("force") == "1")
    return RedirectResponse("/activity", status_code=303)


@router.post("/library/{file_id}/delete")
async def library_delete(
    file_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    await _file(db, file_id)
    await container.library.delete(db, file_id)
    return RedirectResponse("/library", status_code=303)
