"""MangaDex public API client (metadata only: search, manga, aggregate).

Rules from https://api.mangadex.org/docs/2-limitations/ :
- about 5 requests/s per IP: requests are spaced, and a 429 is retried once
  after the advertised delay instead of insisting (insisting leads to a ban);
- an honest User-Agent is mandatory (never a spoofed browser one);
- images must not be hotlinked: kamome never shows MangaDex covers.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from kamome import __version__
from kamome.domain.volumes import Aggregate
from kamome.logging_setup import get_logger

log = get_logger(__name__)

BASE_URL = "https://api.mangadex.org"
SITE_URL = "https://mangadex.org/title/"
USER_AGENT = f"kamome/{__version__} (self-hosted manga-to-Kindle tool)"
MIN_INTERVAL = 0.25  # 4 requests/s, under the documented ~5/s
MAX_RETRY_WAIT = 15.0
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
LANG = re.compile(r"[a-z]{2}(-[a-z]{2,3})?")
Params = list[tuple[str, str | int | float | bool | None]]
TITLE_LANGS = ("en", "fr", "ja-ro", "ja")


class MangaDexError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class MangaDexManga:
    id: str
    title: str
    alt_titles: tuple[str, ...]
    year: int | None
    status: str
    content_rating: str
    chapter_numbers_reset: bool
    last_volume: str = ""
    last_chapter: str = ""

    @property
    def url(self) -> str:
        return SITE_URL + self.id


class MangaDexGateway(Protocol):
    async def search(self, title: str, limit: int = 10) -> list[MangaDexManga]: ...

    async def get_manga(self, manga_id: str) -> MangaDexManga: ...

    async def aggregate(self, manga_id: str, language: str | None = None) -> Aggregate: ...


def extract_id(value: str) -> str | None:
    """Accept a bare UUID or a mangadex.org/title/<uuid>/... URL."""
    match = UUID.search(value.strip().lower())
    return match.group(0) if match else None


def _pick_title(titles: dict[str, str]) -> str:
    for lang in TITLE_LANGS:
        if titles.get(lang):
            return titles[lang]
    return next((t for t in titles.values() if t), "")


def parse_manga(data: dict[str, Any]) -> MangaDexManga:
    attributes = data.get("attributes") or {}
    titles = attributes.get("title") or {}
    alt: list[str] = []
    for entry in attributes.get("altTitles") or []:
        if isinstance(entry, dict):
            alt.extend(v for v in entry.values() if isinstance(v, str) and v)
    main = _pick_title(titles if isinstance(titles, dict) else {})
    year = attributes.get("year")
    return MangaDexManga(
        id=str(data["id"]),
        title=main,
        alt_titles=tuple(dict.fromkeys(t for t in [*titles.values(), *alt] if t != main)),
        year=year if isinstance(year, int) else None,
        status=attributes.get("status") or "",
        content_rating=attributes.get("contentRating") or "",
        chapter_numbers_reset=bool(attributes.get("chapterNumbersResetOnNewVolume")),
        last_volume=attributes.get("lastVolume") or "",
        last_chapter=attributes.get("lastChapter") or "",
    )


def _entries(container: Any) -> list[Any]:
    """MangaDex sends ``[]`` instead of ``{}`` for empty maps."""
    if isinstance(container, dict):
        return list(container.values())
    if isinstance(container, list):
        return container
    return []


def parse_aggregate(payload: dict[str, Any], *, chapter_numbers_reset: bool = False) -> Aggregate:
    volumes: dict[str, list[str]] = {}
    counts: dict[tuple[str, str], int] = {}
    for volume in _entries(payload.get("volumes")):
        if not isinstance(volume, dict):
            continue
        key = str(volume.get("volume") or "none")
        chapters = volumes.setdefault(key, [])
        for chapter in _entries(volume.get("chapters")):
            if isinstance(chapter, dict):
                chapter_key = str(chapter.get("chapter") or "none")
                chapters.append(chapter_key)
                count = chapter.get("count")
                if isinstance(count, int) and count > 1:
                    counts[key, chapter_key] = count
    return Aggregate(volumes=volumes, chapter_numbers_reset=chapter_numbers_reset, counts=counts)


class MangaDexClient:
    def __init__(
        self,
        base_url: str = BASE_URL,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        min_interval: float = MIN_INTERVAL,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(20.0, connect=5.0),
            transport=transport,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._min_interval = min_interval

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _wait_turn(self) -> None:
        async with self._lock:
            delay = self._last + self._min_interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()

    @staticmethod
    def _retry_after(response: httpx.Response) -> float:
        header = response.headers.get("Retry-After")
        if header and header.isdigit():
            return float(header)
        reset = response.headers.get("X-RateLimit-Retry-After")  # UNIX timestamp
        if reset and reset.isdigit():
            return max(0.0, float(reset) - time.time())
        return 2.0

    async def _get(self, path: str, params: Params | None = None) -> dict[str, Any]:
        for attempt in range(2):
            await self._wait_turn()
            try:
                response = await self._http.get(path, params=params)
            except httpx.TimeoutException as exc:
                raise MangaDexError("mangadex.timeout") from exc
            except httpx.HTTPError as exc:
                raise MangaDexError("mangadex.unreachable", type(exc).__name__) from exc
            if response.status_code == 429:
                wait = self._retry_after(response)
                log.warning("mangadex.rate_limited", wait=round(wait, 1), attempt=attempt + 1)
                if attempt > 0 or wait > MAX_RETRY_WAIT:
                    break  # insisting would get the IP banned
                await asyncio.sleep(wait)
                continue
            if response.status_code == 404:
                raise MangaDexError("mangadex.not_found")
            if response.status_code >= 400:
                raise MangaDexError("mangadex.http_error", str(response.status_code))
            try:
                payload = response.json()
            except ValueError as exc:
                raise MangaDexError("mangadex.bad_response") from exc
            if not isinstance(payload, dict) or payload.get("result") == "error":
                raise MangaDexError("mangadex.bad_response")
            return payload
        raise MangaDexError("mangadex.rate_limited")

    async def search(self, title: str, limit: int = 10) -> list[MangaDexManga]:
        payload = await self._get(
            "/manga",
            [
                ("title", title[:200]),
                ("limit", str(min(max(limit, 1), 100))),
                ("order[relevance]", "desc"),
            ],
        )
        return [parse_manga(item) for item in payload.get("data") or [] if isinstance(item, dict)]

    async def get_manga(self, manga_id: str) -> MangaDexManga:
        if not UUID.fullmatch(manga_id):
            raise MangaDexError("mangadex.bad_id")
        payload = await self._get(f"/manga/{manga_id}")
        return parse_manga(payload["data"])

    async def aggregate(self, manga_id: str, language: str | None = None) -> Aggregate:
        """Volume structure, optionally limited to uploads in one language.

        Mixing languages lets a single mislabeled upload put a chapter in two
        volumes, so callers ask per language and merge (domain.volumes).
        """
        if not UUID.fullmatch(manga_id):
            raise MangaDexError("mangadex.bad_id")
        if language is not None and not LANG.fullmatch(language):
            raise MangaDexError("mangadex.bad_language")
        # includeUnavailable: keep volume structure even for chapters removed from MangaDex.
        params: Params = [("includeUnavailable", "1")]
        if language:
            params.append(("translatedLanguage[]", language))
        payload = await self._get(f"/manga/{manga_id}/aggregate", params)
        return parse_aggregate(payload)
