"""Plain data returned by the Suwayomi gateway (decoupled from GraphQL shapes)."""

from __future__ import annotations

from dataclasses import dataclass, field

from kamome.domain.volumes import SourceChapter


@dataclass(frozen=True, slots=True)
class ServerInfo:
    name: str
    version: str
    build_type: str


@dataclass(frozen=True, slots=True)
class FlareSolverrState:
    enabled: bool
    url: str


@dataclass(frozen=True, slots=True)
class ExtensionStore:
    index_url: str
    name: str


@dataclass(frozen=True, slots=True)
class Extension:
    pkg_name: str
    name: str
    lang: str
    version: str
    icon_url: str
    installed: bool
    has_update: bool
    obsolete: bool
    content_warning: str  # SAFE | MIXED | NSFW
    store_index_url: str | None


LOCAL_SOURCE_ID = "0"


@dataclass(frozen=True, slots=True)
class Source:
    id: str
    name: str
    display_name: str
    lang: str
    icon_url: str
    content_warning: str = "SAFE"

    @property
    def is_local(self) -> bool:
        return self.id == LOCAL_SOURCE_ID


@dataclass(frozen=True, slots=True)
class MangaSummary:
    id: int
    title: str
    thumbnail_url: str | None
    source_id: str
    url: str = ""  # the manga's address inside its source


@dataclass(frozen=True, slots=True)
class MangaDetail:
    id: int
    title: str
    author: str
    artist: str
    description: str
    status: str
    thumbnail_url: str | None
    initialized: bool
    source: Source | None
    chapters: tuple[SourceChapter, ...] = field(default_factory=tuple)
    # Where the manga lives in its source: unlike ``id``, this survives the
    # loss of Suwayomi's database.
    source_id: str = ""
    url: str = ""


@dataclass(frozen=True, slots=True)
class ChapterDownload:
    chapter_id: int
    downloaded: bool
    state: str | None = None  # QUEUED | DOWNLOADING | FINISHED | ERROR, None if not queued
    progress: float = 0.0
    tries: int = 0
