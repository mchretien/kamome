"""Turning a selection on the manga page into jobs (chapters and volumes)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData

from kamome.adapters.suwayomi.interface import SuwayomiError
from kamome.adapters.suwayomi.models import MangaDetail
from kamome.domain.delivery import Kind
from kamome.domain.query import parse_ranges
from kamome.domain.volumes import (
    ChapterEntry,
    MangaVolumes,
    VolumeStatus,
    group_by_volume,
    parse_number,
)
from kamome.services.jobs import JobRequest
from kamome.web.deps import ContainerDep, SessionDep
from kamome.web.routes.catalog import QUERY_MAX, manga_url
from kamome.web.security import OwnerDep
from kamome.web.templating import render

router = APIRouter()
MAX_ITEMS = 200


def _numbers(form: FormData, field: str) -> list[Decimal]:
    values: list[Decimal] = []
    for raw in form.getlist(field)[:MAX_ITEMS]:
        number = parse_number(raw) if isinstance(raw, str) else None
        if number is not None and number not in values:
            values.append(number)
    return sorted(values)


def _chapter_entries(volumes: MangaVolumes, numbers: list[Decimal]) -> list[ChapterEntry]:
    by_number = {e.number: e for e in volumes.chapters() if e.number is not None}
    return [by_number[n] for n in numbers if n in by_number]


@router.post("/manga/{manga_id}/prepare", response_model=None)
async def prepare(
    request: Request,
    manga_id: int,
    container: ContainerDep,
    db: SessionDep,
    _auth: OwnerDep,
) -> Response:
    """mode: "" (ask if a volume is incomplete), "anyway" (prepare incomplete
    volumes with the chapters available) or "complete" (only complete volumes)."""
    form = await request.form()
    q = str(form.get("q") or "")[:QUERY_MAX]
    mode = str(form.get("mode") or "")
    volume_numbers = _numbers(form, "volume")
    chapter_numbers = _numbers(form, "chapter")
    try:
        loaded = await container.catalog.load_manga(manga_id)
    except SuwayomiError as exc:
        return render(request, "manga.html", {"error": exc.code, "manga": None}, status_code=502)
    manga = loaded.manga
    if manga.source is not None and manga.source.is_local:
        # Suwayomi neither downloads nor serves CBZ files for its local source.
        return RedirectResponse(manga_url(manga_id, q), status_code=303)
    source_lang = manga.source.lang if manga.source else None
    lookup = await container.mangadex.volume_lookup(db, manga_id, source_lang, manga.chapters)
    volumes = group_by_volume(manga.chapters, lookup.vmap)

    typed = parse_ranges(str(form.get("volume_range") or ""))
    for group in volumes.volumes:
        if any(group.number in r for r in typed) and group.number not in volume_numbers:
            volume_numbers.append(group.number)
    volume_numbers.sort()
    groups = [g for n in volume_numbers if (g := volumes.volume(n)) is not None]
    groups = [g for g in groups if g.status is not VolumeStatus.UNAVAILABLE]
    incomplete = [g for g in groups if g.status is VolumeStatus.INCOMPLETE]
    entries = _chapter_entries(volumes, chapter_numbers)
    if incomplete and mode not in ("anyway", "complete"):
        return render(
            request,
            "prepare_confirm.html",
            {
                "manga": manga,
                "q": q,
                "incomplete": incomplete,
                "volume_numbers": volume_numbers,
                "chapter_numbers": chapter_numbers,
                "has_complete": len(incomplete) < len(groups) or bool(entries),
            },
        )
    if mode == "complete":
        groups = [g for g in groups if g.status is VolumeStatus.COMPLETE]
    if not groups and not entries:
        return RedirectResponse(manga_url(manga_id, q), status_code=303)

    lang = getattr(request.state, "lang", "fr")
    for group in groups:
        await container.jobs.submit(db, _job(manga, Kind.VOLUME, group.number, group.items, lang))
    for entry in entries:
        if entry.number is not None:
            await container.jobs.submit(db, _job(manga, Kind.CHAPTER, entry.number, [entry], lang))
    return RedirectResponse("/activity", status_code=303)


def _job(
    manga: MangaDetail, kind: Kind, number: Decimal, entries: Sequence[ChapterEntry], lang: str
) -> JobRequest:
    return JobRequest(
        kind=kind,
        manga_id=manga.id,
        manga_title=manga.title,
        author=manga.author or "",
        thumbnail_url=manga.thumbnail_url or "",
        lang=lang,
        number=number,
        chapter_ids=[e.preferred.id for e in entries],
        chapter_numbers=[e.label for e in entries],
        source_id=manga.source_id,
        manga_url=manga.url,
    )


@router.get("/manga/{manga_id}/prepare", response_class=HTMLResponse)
async def prepare_get(manga_id: int, _auth: OwnerDep) -> RedirectResponse:
    return RedirectResponse(manga_url(manga_id), status_code=303)
