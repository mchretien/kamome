"""Search, results per source, and the manga page (volumes, MangaDex link)."""

from __future__ import annotations

import re
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from kamome.adapters.mangadex import MangaDexError, extract_id
from kamome.adapters.suwayomi.interface import SuwayomiError
from kamome.domain.query import parse_query
from kamome.domain.volumes import group_by_volume, select
from kamome.logging_setup import get_logger
from kamome.services.manga_refs import UNKNOWN_MANGA, MangaNotFoundError
from kamome.web.deps import ContainerDep, SessionDep
from kamome.web.routes.pages import safe_next
from kamome.web.security import OwnerDep
from kamome.web.templating import render

router = APIRouter()
log = get_logger(__name__)

SOURCE_ID = re.compile(r"-?\d{1,20}")
QUERY_MAX = 300
OVERRIDE_FIELD_MAX = 20  # volume / chapter numbers in the manual-volume form


def manga_url(manga_id: int, q: str = "") -> str:
    return f"/manga/{manga_id}" + (f"?q={quote(q)}" if q else "")


@router.get("/search", response_class=HTMLResponse)
async def search_page(
    request: Request,
    container: ContainerDep,
    db: SessionDep,
    _auth: OwnerDep,
    q: str = Query("", max_length=QUERY_MAX),
) -> HTMLResponse:
    parsed = parse_query(q)
    sources, error = [], None
    if parsed.title:
        await container.history.record_search(db, q)
        try:
            sources = await container.catalog.sources()
        except SuwayomiError as exc:
            error = exc.code
    preferred = str(await container.prefs.get(db, "chapters.preferred_lang"))
    main = [s for s in sources if s.is_local or _speaks(s.lang, preferred)]
    others = [s for s in sources if s not in main]
    return render(
        request,
        "search.html",
        {
            "q": q,
            "parsed": parsed,
            "sources": main,
            "other_sources": others,
            "preferred": preferred,
            "error": error,
            **(await history_context(container, db) if not q else {}),
        },
    )


async def history_context(container: ContainerDep, db: SessionDep) -> dict[str, object]:
    """Recent searches and mangas, shown where a new search starts."""
    return {
        "history": await container.history.searches(db, limit=10),
        "recent_mangas": await container.history.mangas(db, limit=6),
    }


@router.get("/history/suggest", response_class=HTMLResponse)
async def history_suggest(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> HTMLResponse:
    """<option>s for the search fields' datalist, loaded on first focus."""
    return render(
        request, "partials/history_options.html", {"history": await container.history.searches(db)}
    )


@router.post("/history/clear")
async def history_clear(
    request: Request, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    await container.history.clear(db)
    form = await request.form()
    return RedirectResponse(safe_next(str(form.get("next") or "/search")), status_code=303)


def _speaks(source_lang: str, preferred: str) -> bool:
    """No preference: every source. "pt" also matches "pt-br"."""
    code = source_lang.lower()
    return not preferred or code == preferred or code.startswith(preferred + "-")


@router.get("/search/source/{source_id}", response_class=HTMLResponse)
async def search_source(
    request: Request,
    source_id: str,
    container: ContainerDep,
    _auth: OwnerDep,
    q: str = Query("", max_length=QUERY_MAX),
) -> HTMLResponse:
    parsed = parse_query(q)
    if not SOURCE_ID.fullmatch(source_id) or not parsed.title:
        return render(request, "partials/search_results.html", {"error": "search.bad_request"})
    try:
        results = await container.catalog.search_source(source_id, parsed.title)
    except SuwayomiError as exc:
        return render(request, "partials/search_results.html", {"error": exc.code, "results": []})
    links = {m.id: manga_url(m.id, q) for m in results}
    return render(request, "partials/search_results.html", {"results": results, "links": links})


async def _found_again(
    container: ContainerDep, db: SessionDep, manga_id: int, error: SuwayomiError
) -> int | None:
    """The manga's new id when Suwayomi lost the old one (links from the
    Library, the Activity or the subscriptions keep working)."""
    if error.code != UNKNOWN_MANGA:
        return None
    try:
        new_id = await container.refs.resolve(db, manga_id)
    except (SuwayomiError, MangaNotFoundError):
        return None
    return new_id if new_id != manga_id else None


@router.get("/manga/{manga_id}", response_class=HTMLResponse, response_model=None)
async def manga_page(
    request: Request,
    manga_id: int,
    container: ContainerDep,
    db: SessionDep,
    _auth: OwnerDep,
    q: str = Query("", max_length=QUERY_MAX),
    md_error: str = Query("", max_length=60),
    sub_error: str = Query("", max_length=60),
    ov_error: str = Query("", max_length=60),
    ov_volume: str = Query("", max_length=OVERRIDE_FIELD_MAX),
    ov_first: str = Query("", max_length=OVERRIDE_FIELD_MAX),
    ov_last: str = Query("", max_length=OVERRIDE_FIELD_MAX),
) -> Response:
    try:
        loaded = await container.catalog.load_manga(manga_id)
    except SuwayomiError as exc:
        moved = await _found_again(container, db, manga_id, exc)
        if moved is not None:
            return RedirectResponse(manga_url(moved, q), status_code=303)
        return render(request, "manga.html", {"error": exc.code, "manga": None}, status_code=502)
    await container.history.record_manga(
        db, manga_id, loaded.manga.title, loaded.manga.thumbnail_url or ""
    )
    source_lang = loaded.manga.source.lang if loaded.manga.source else None
    await container.mangadex.auto_link(db, manga_id, loaded.manga.title)
    lookup = await container.mangadex.volume_lookup(
        db, manga_id, source_lang, loaded.manga.chapters
    )
    volumes = group_by_volume(loaded.manga.chapters, lookup.vmap)
    parsed = parse_query(q)
    selection = select(volumes, parsed) if parsed.kind else None
    valid_ov_error = ov_error if re.fullmatch(r"overrides\.[a-z_]+", ov_error) else None
    return render(
        request,
        "manga.html",
        {
            "manga": loaded.manga,
            "local_source": bool(loaded.manga.source and loaded.manga.source.is_local),
            "refresh_error": loaded.refresh_error,
            "lookup": lookup,
            "volumes": volumes,
            "q": q,
            "parsed": parsed,
            "selection": selection,
            "self_url": manga_url(manga_id, q),
            "md_error": md_error if re.fullmatch(r"mangadex\.[a-z_]+", md_error) else None,
            "subscription": await container.subscriptions.get(db, manga_id),
            "sub_error": sub_error if re.fullmatch(r"[a-z]+\.[a-z_]+", sub_error) else None,
            "ov_error": valid_ov_error,
            # After an error, give the owner back what they typed.
            "ov_input": {
                "volume": _override_field(ov_volume),
                "first": _override_field(ov_first),
                "last": _override_field(ov_last),
            }
            if valid_ov_error
            else {},
        },
    )


@router.post("/manga/{manga_id}/refresh")
async def manga_refresh(
    manga_id: int, container: ContainerDep, _auth: OwnerDep, q: str = ""
) -> RedirectResponse:
    """Ask the source for the latest chapter list."""
    try:
        await container.catalog.load_manga(manga_id, refresh=True)
    except SuwayomiError as exc:
        log.warning("catalog.refresh_failed", manga_id=manga_id, error=exc.code)
    return RedirectResponse(manga_url(manga_id, q[:QUERY_MAX]), status_code=303)


# ------------------------------------------------------------------ MangaDex
@router.get("/manga/{manga_id}/mangadex/suggest", response_class=HTMLResponse)
async def mangadex_suggest(
    request: Request,
    manga_id: int,
    container: ContainerDep,
    db: SessionDep,
    _auth: OwnerDep,
    title: str = Query("", max_length=QUERY_MAX),
    q: str = Query("", max_length=QUERY_MAX),
) -> HTMLResponse:
    context: dict[str, object] = {"manga_id": manga_id, "title": title, "q": q}
    try:
        context["suggestions"] = (await container.mangadex.suggestions(db, title))[:8]
    except MangaDexError as exc:
        context["error"] = exc.code
    return render(request, "partials/mangadex_suggest.html", context)


@router.post("/manga/{manga_id}/mangadex", response_model=None)
async def mangadex_link(
    request: Request, manga_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> Response:
    form = await request.form()
    raw = form.get("mangadex")
    q = str(form.get("q") or "")[:QUERY_MAX]
    mangadex_id = extract_id(raw) if isinstance(raw, str) else None
    error = "mangadex.bad_id" if mangadex_id is None else None
    if mangadex_id is not None:
        try:
            await container.mangadex.link(db, manga_id, mangadex_id)
        except MangaDexError as exc:
            error = exc.code
    target = manga_url(manga_id, q)
    if error:
        sep = "&" if "?" in target else "?"
        target = f"{target}{sep}md_error={quote(error)}"
    return RedirectResponse(target, status_code=303)


@router.post("/manga/{manga_id}/mangadex/remove")
async def mangadex_unlink(
    request: Request, manga_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    form = await request.form()
    await container.mangadex.unlink(db, manga_id)
    return RedirectResponse(manga_url(manga_id, str(form.get("q") or "")[:QUERY_MAX]), 303)


@router.post("/manga/{manga_id}/mangadex/refresh")
async def mangadex_refresh(
    request: Request, manga_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    """Drop the cached volume structure so the next view fetches it again."""
    form = await request.form()
    link = await container.mangadex.get_link(db, manga_id)
    if link is not None:
        await container.mangadex.forget_aggregate(db, link.mangadex_id)
    return RedirectResponse(manga_url(manga_id, str(form.get("q") or "")[:QUERY_MAX]), 303)


# ------------------------------------------------------------------ manual volumes
MANUAL_ANCHOR = "#manual-volumes"


def _override_field(raw: str) -> str:
    """A value typed in the manual-volume form, echoed back only if it looks like
    a number (digits, one decimal point or comma): nothing else reaches the page."""
    value = raw.strip()
    return value if re.fullmatch(r"[0-9]{1,10}(?:[.,][0-9]{1,8})?", value) else ""


@router.post("/manga/{manga_id}/volumes/manual")
async def manual_volume_save(
    request: Request, manga_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    """Define a volume by hand (same volume number: replaces the previous range)."""
    form = await request.form()
    q = str(form.get("q") or "")[:QUERY_MAX]
    names = ("volume", "first", "last")
    fields = [str(form.get(name) or "")[:OVERRIDE_FIELD_MAX] for name in names]
    error = await container.mangadex.set_override(db, manga_id, *fields)
    target = manga_url(manga_id, q)
    if error:
        # Keep what was typed so the owner only fixes the wrong field.
        params = {"ov_error": error} | {
            f"ov_{name}": value for name, value in zip(names, fields, strict=True) if value
        }
        sep = "&" if "?" in target else "?"
        target = f"{target}{sep}{urlencode(params)}"
    return RedirectResponse(target + MANUAL_ANCHOR, status_code=303)


@router.post("/manga/{manga_id}/volumes/manual/remove")
async def manual_volume_remove(
    request: Request, manga_id: int, container: ContainerDep, db: SessionDep, _auth: OwnerDep
) -> RedirectResponse:
    form = await request.form()
    await container.mangadex.remove_override(db, manga_id, str(form.get("volume") or "")[:20])
    target = manga_url(manga_id, str(form.get("q") or "")[:QUERY_MAX])
    return RedirectResponse(target + MANUAL_ANCHOR, status_code=303)
