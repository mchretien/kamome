"""Subscriptions page and the subscribe / pause / unsubscribe actions."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from kamome.adapters.suwayomi.interface import SuwayomiError
from kamome.domain.subscriptions import MAX_CATCH_UP, MIN_INTERVAL_MINUTES, StartMode
from kamome.services.kindle_mail import smtp_config
from kamome.services.subscriptions import SubscriptionError
from kamome.web.deps import ContainerDep, SessionDep
from kamome.web.routes.catalog import manga_url
from kamome.web.routes.pages import safe_next
from kamome.web.security import OwnerDep
from kamome.web.templating import render, request_lang

router = APIRouter()


def _int(raw: object, default: int) -> int:
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


@router.get("/subscriptions", response_class=HTMLResponse)
async def subscriptions_page(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    kindle = await container.prefs.get(db, "kindle.email")
    config = await smtp_config(container.prefs, db)
    kobo = await container.prefs.get(db, "reader.kind") == "kobo"
    dropbox = bool(await container.prefs.get(db, "dropbox.refresh_token"))
    return render(
        request,
        "subscriptions.html",
        {
            "views": await container.subscriptions.overview(db),
            "interval": await container.subscriptions.interval(db),
            "min_interval": MIN_INTERVAL_MINUTES,
            "mail_ready": dropbox
            if kobo
            else bool(kindle and config is not None and config.sender),
            "kobo": kobo,
            "notify_ready": await container.resolve_mail(db) is not None,
        },
    )


@router.post("/manga/{manga_id}/subscribe")
async def subscribe(
    request: Request, manga_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    form = await request.form()
    mode = StartMode.CATCH_UP if form.get("mode") == StartMode.CATCH_UP else StartMode.NEXT
    catch_up = max(1, min(MAX_CATCH_UP, _int(form.get("catch_up"), 1)))
    q = str(form.get("q") or "")
    try:
        await container.subscriptions.subscribe(db, manga_id, mode, catch_up, request_lang(request))
    except (SubscriptionError, SuwayomiError) as exc:
        target = manga_url(manga_id, q)
        sep = "&" if "?" in target else "?"
        return RedirectResponse(f"{target}{sep}sub_error={exc.code}", status_code=303)
    return RedirectResponse(manga_url(manga_id, q), status_code=303)


async def _back(request: Request) -> RedirectResponse:
    form = await request.form()
    return RedirectResponse(safe_next(str(form.get("next") or "/subscriptions")), status_code=303)


@router.post("/subscriptions/{sub_id}/pause")
async def pause(
    request: Request, sub_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    await container.subscriptions.set_status(db, sub_id, "paused")
    return await _back(request)


@router.post("/subscriptions/{sub_id}/resume")
async def resume(
    request: Request, sub_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    await container.subscriptions.set_status(db, sub_id, "active")
    return await _back(request)


@router.post("/subscriptions/{sub_id}/delete")
async def unsubscribe(
    request: Request, sub_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    await container.subscriptions.unsubscribe(db, sub_id)
    return await _back(request)


@router.post("/subscriptions/check")
async def check_now(container: ContainerDep, db: SessionDep, _auth: OwnerDep) -> RedirectResponse:
    await container.subscriptions.check_now(db)
    return RedirectResponse("/subscriptions?checking=1", status_code=303)


@router.post("/subscriptions/interval")
async def set_interval(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    form = await request.form()
    current = await container.subscriptions.interval(db)
    await container.subscriptions.set_interval(db, _int(form.get("minutes"), current))
    return RedirectResponse("/subscriptions?saved=1", status_code=303)
