"""Top-level HTML pages."""

from __future__ import annotations

import json
from functools import cache

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from kamome.services.jobs import ACTIVE
from kamome.web.deps import ContainerDep, SessionDep
from kamome.web.i18n import coerce_lang
from kamome.web.middleware import LANG_COOKIE, THEME_COOKIE, THEMES
from kamome.web.security import OwnerDep
from kamome.web.templating import ASSET_VERSION, STATIC_DIR, render

router = APIRouter()

ONE_YEAR = 60 * 60 * 24 * 365


def safe_next(target: str | None) -> str:
    """Only allow local, absolute-path redirects (no open redirect)."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


@router.get("/", response_class=HTMLResponse, response_model=None)
async def home(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> Response:
    if not await container.prefs.get(db, "onboarding.completed"):
        return RedirectResponse("/onboarding", status_code=303)
    jobs = await container.jobs.recent(db, limit=12)
    subs = await container.subscriptions.overview(db)
    active_subs = [v.sub for v in subs if v.sub.status == "active"]
    upcoming = [s.next_check_at for s in active_subs if s.next_check_at]
    return render(
        request,
        "home.html",
        {
            "active": [j for j in jobs if j.status in ACTIVE],
            "recent": [j for j in jobs if j.status == "done"][:6],
            "failed": [j for j in jobs if j.status == "failed"][:3],
            "subs_total": len(subs),
            "subs_active": len(active_subs),
            "next_check": min(upcoming) if upcoming else None,
            "polling": any(j.status in ACTIVE for j in jobs),
            "history": await container.history.searches(db, limit=10),
            "recent_mangas": await container.history.mangas(db, limit=6),
        },
    )


@router.get("/home/active", response_class=HTMLResponse)
async def home_active(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    """The "in progress" block alone, polled by HTMX while something runs."""
    jobs = await container.jobs.recent(db, limit=0)
    active = [j for j in jobs if j.status in ACTIVE]
    return render(request, "partials/home_active.html", {"active": active, "polling": bool(active)})


@router.get("/lang/{code}")
async def set_language(request: Request, code: str, next: str | None = None) -> RedirectResponse:
    response = RedirectResponse(safe_next(next), status_code=303)
    if (lang := coerce_lang(code)) is not None:
        response.set_cookie(
            LANG_COOKIE,
            lang,
            max_age=ONE_YEAR,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
    return response


@router.get("/theme/{mode}")
async def set_theme(request: Request, mode: str, next: str | None = None) -> RedirectResponse:
    response = RedirectResponse(safe_next(next), status_code=303)
    if mode in THEMES:
        response.set_cookie(
            THEME_COOKIE,
            mode,
            max_age=ONE_YEAR,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
    return response


# ------------------------------------------------------------------ PWA
MANIFEST = {
    "name": "kamome",
    "short_name": "kamome",
    "description": "Your manga, delivered to your e-reader. Self-hosted.",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#ffffff",
    "theme_color": "#10263b",
    "icons": [
        {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
        {
            "src": "/static/icons/icon-maskable-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "maskable",
        },
    ],
}


@router.get("/manifest.webmanifest")
async def manifest() -> Response:
    return Response(
        json.dumps(MANIFEST),
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@cache
def _service_worker() -> str:
    return (
        (STATIC_DIR / "js" / "sw.js")
        .read_text(encoding="utf-8")
        .replace("__VERSION__", ASSET_VERSION)
    )


@router.get("/sw.js")
async def service_worker() -> Response:
    """Served from the root so it can control every page."""
    return Response(
        _service_worker(),
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )
