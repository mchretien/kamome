"""Jinja2 environment and the ``render`` helper used by every page."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from kamome import __version__
from kamome.web.i18n import DEFAULT_LANG, SUPPORTED, Lang, translate
from kamome.web.middleware import THEME_COOKIE, THEMES

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"


def _asset_version() -> str:
    """Fingerprint of the shipped static files.

    Used as the ``?v=`` cache-buster and the service-worker cache name, so a
    new build (new CSS, JS…) is never served from a stale cache, even when the
    app version number did not change.
    """
    digest = hashlib.sha256()
    for path in sorted(p for p in STATIC_DIR.rglob("*") if p.is_file()):
        digest.update(path.relative_to(STATIC_DIR).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


ASSET_VERSION = _asset_version()

templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.globals.update(version=__version__, asset_v=ASSET_VERSION, supported_langs=SUPPORTED)


def _megabytes(size: int | None) -> str:
    return f"{(size or 0) / (1024 * 1024):.1f}"


def _when(value: datetime | None) -> str:
    """Server-local time (the container's TZ), minute precision."""
    return value.astimezone().strftime("%Y-%m-%d %H:%M") if value else ""


templates.env.filters.update(mb=_megabytes, when=_when)


def request_lang(request: Request) -> Lang:
    lang: Lang = getattr(request.state, "lang", DEFAULT_LANG)
    return lang


def render(
    request: Request,
    name: str,
    context: dict[str, Any] | None = None,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
) -> HTMLResponse:
    lang = request_lang(request)
    auth = getattr(request.state, "auth", None)
    ctx: dict[str, Any] = {
        "lang": lang,
        "t": partial(translate, lang),
        "csrf_token": getattr(request.state, "csrf_token", ""),
        "is_owner": auth is not None and auth.scope == "owner",
        "theme": theme if (theme := request.cookies.get(THEME_COOKIE)) in THEMES else "system",
    }
    if context:
        ctx.update(context)
    return templates.TemplateResponse(
        request, name, ctx, status_code=status_code, headers=dict(headers) if headers else None
    )
