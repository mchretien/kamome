"""FastAPI dependencies shared by routes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from kamome.adapters.azw3 import Azw3Converter
from kamome.adapters.crypto import SecretBox
from kamome.adapters.dropbox import DropboxGateway
from kamome.adapters.suwayomi.interface import SuwayomiGateway
from kamome.config import InfraSettings
from kamome.services.auth import AuthService
from kamome.services.catalog import CatalogService
from kamome.services.history import HistoryService
from kamome.services.jobs import JobQueue
from kamome.services.kindle_mail import MailerFactory
from kamome.services.library import LibraryService
from kamome.services.mail import MailResolver, no_mail
from kamome.services.manga_refs import MangaRefs
from kamome.services.mangadex import MangaDexService
from kamome.services.pipeline import Pipeline
from kamome.services.ratelimit import RateLimiter
from kamome.services.rebuild import RebuildService
from kamome.services.settings import SettingsService
from kamome.services.sources import SourcesService
from kamome.services.subscriptions import SubscriptionService


@dataclass(slots=True)
class AppContainer:
    """Long-lived objects created once at startup and stored on ``app.state``."""

    settings: InfraSettings
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    secrets: SecretBox
    auth: AuthService
    prefs: SettingsService
    suwayomi: SuwayomiGateway
    sources: SourcesService
    catalog: CatalogService
    mangadex: MangaDexService
    mailer_factory: MailerFactory
    jobs: JobQueue
    library: LibraryService
    history: HistoryService
    dropbox: DropboxGateway
    azw3: Azw3Converter
    pipeline: Pipeline
    subscriptions: SubscriptionService
    refs: MangaRefs
    rebuild: RebuildService
    limiter: RateLimiter = field(default_factory=RateLimiter)
    resolve_mail: MailResolver = no_mail


def get_container(request: Request) -> AppContainer:
    container: AppContainer = request.app.state.container
    return container


async def get_session(
    container: Annotated[AppContainer, Depends(get_container)],
) -> AsyncIterator[AsyncSession]:
    async with container.sessions() as session:
        yield session


ContainerDep = Annotated[AppContainer, Depends(get_container)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
