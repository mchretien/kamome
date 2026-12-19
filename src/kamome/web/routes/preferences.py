"""Settings > Preferences: chapter language, subscriptions, library, notices."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from kamome.adapters.suwayomi.interface import SuwayomiError
from kamome.domain.subscriptions import MAX_INTERVAL_MINUTES, MIN_INTERVAL_MINUTES
from kamome.services.library import MAX_KEEP_HOURS
from kamome.services.settings import SettingsError
from kamome.web.deps import AppContainer, ContainerDep, SessionDep
from kamome.web.security import OwnerDep
from kamome.web.templating import render

router = APIRouter(prefix="/settings/preferences")
LANG_CODE = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})?")


async def _languages(container: AppContainer, current: str) -> list[str]:
    """Languages of the installed sources (plus the current choice)."""
    try:
        sources = await container.catalog.sources()
    except SuwayomiError:
        sources = []
    codes = {
        s.lang.lower() for s in sources if not s.is_local and LANG_CODE.fullmatch(s.lang.lower())
    }
    if current:
        codes.add(current)
    return sorted(codes)


def _int_in(raw: object, low: int, high: int) -> int | None:
    try:
        value = int(str(raw).strip())
    except ValueError:
        return None
    return value if low <= value <= high else None


async def _page(
    request: Request, container: AppContainer, db: SessionDep, **extra: Any
) -> HTMLResponse:
    values = await container.prefs.all(db)
    current = str(values["chapters.preferred_lang"].value)
    return render(
        request,
        "preferences.html",
        {
            "values": values,
            "languages": await _languages(container, current),
            "min_interval": MIN_INTERVAL_MINUTES,
            "max_interval": MAX_INTERVAL_MINUTES,
            "max_keep_hours": MAX_KEEP_HOURS,
            "errors": {},
            **extra,
        },
    )


@router.get("", response_class=HTMLResponse)
async def preferences(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    return await _page(request, container, db, saved=request.query_params.get("saved") == "1")


@router.post("", response_model=None)
async def save_preferences(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    errors: dict[str, str] = {}
    lang = str(form.get("preferred_lang") or "").strip().lower()
    if lang and not LANG_CODE.fullmatch(lang):
        errors["preferred_lang"] = "prefs.invalid_lang"
    interval = _int_in(form.get("interval"), MIN_INTERVAL_MINUTES, MAX_INTERVAL_MINUTES)
    if interval is None:
        errors["interval"] = "prefs.invalid_interval"
    keep_hours = _int_in(form.get("keep_hours"), 1, MAX_KEEP_HOURS)
    if keep_hours is None:
        errors["keep_hours"] = "prefs.invalid_keep_hours"
    if errors or interval is None or keep_hours is None:
        return await _page(request, container, db, errors=errors, form=dict(form))
    values = await container.prefs.all(db)
    updates = {
        "chapters.preferred_lang": lang,
        "library.keep_hours": keep_hours,
        "notify.kindle_sent": form.get("notify_kindle_sent") == "1",
    }
    try:
        await container.prefs.set_many(
            db, {k: v for k, v in updates.items() if not values[k].managed_by_env}
        )
        if not values["subscriptions.interval_minutes"].managed_by_env:
            await container.subscriptions.set_interval(db, interval)
    except SettingsError as exc:
        return await _page(request, container, db, errors={"form": exc.code}, form=dict(form))
    return RedirectResponse("/settings/preferences?saved=1", status_code=303)
