"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import mimetypes
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from kamome import __version__
from kamome.adapters.azw3 import Azw3Converter
from kamome.adapters.crypto import SecretBox, load_or_create_key
from kamome.adapters.dropbox import DropboxClient, DropboxGateway
from kamome.adapters.kcc import KccConverter
from kamome.adapters.mangadex import MangaDexClient, MangaDexGateway
from kamome.adapters.smtp import SmtpMailer
from kamome.adapters.suwayomi.client import SuwayomiClient
from kamome.adapters.suwayomi.interface import SuwayomiError, SuwayomiGateway
from kamome.banner import print_setup_banner
from kamome.config import InfraSettings
from kamome.db.engine import create_engine, sessionmaker
from kamome.logging_setup import get_logger
from kamome.services.auth import AuthService
from kamome.services.catalog import CatalogService
from kamome.services.history import HistoryService
from kamome.services.jobs import JobQueue
from kamome.services.kindle_mail import MailerFactory, make_mail_resolver
from kamome.services.library import LibraryService
from kamome.services.mail import MailResolver
from kamome.services.manga_refs import MangaRefs, backfill_later
from kamome.services.mangadex import MangaDexService
from kamome.services.notify import EmailNotifier, Notifier
from kamome.services.pipeline import Converter, Pipeline
from kamome.services.rebuild import RebuildService
from kamome.services.settings import SettingsService
from kamome.services.sources import SourcesService
from kamome.services.subscriptions import SubscriptionService
from kamome.web.deps import AppContainer
from kamome.web.middleware import LanguageMiddleware, SecurityHeadersMiddleware
from kamome.web.routes import (
    account,
    activity,
    auth,
    catalog,
    health,
    images,
    library,
    onboarding,
    pages,
    preferences,
    prepare,
    subscriptions,
)
from kamome.web.security import (
    CSRFCookieMiddleware,
    LoginRequiredError,
    csrf_protect,
    load_auth,
    login_redirect_target,
)
from kamome.web.templating import STATIC_DIR, render
from kamome.worker.runner import Worker
from kamome.worker.scheduler import SubscriptionScheduler

# Slim base images may lack a mapping for web fonts.
mimetypes.add_type("font/woff2", ".woff2")

log = get_logger(__name__)
REFS_BACKFILL_DELAY = 30.0  # let Suwayomi finish starting
_KNOWN_ERRORS = frozenset({"csrf", "rate_limited", "auth_required"})


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "") and "HX-Request" not in request.headers


async def _sync_suwayomi(container: AppContainer) -> None:
    """Best-effort: re-apply settings kamome relies on (CBZ, FlareSolverr, repo)."""
    for attempt in range(5):
        try:
            async with container.sessions() as db:
                await container.sources.sync(db)
        except SuwayomiError as exc:
            log.warning("suwayomi.sync_failed", error=exc.code, attempt=attempt + 1)
            await asyncio.sleep(10 * (attempt + 1))
        else:
            log.info("suwayomi.synced")
            return


def create_app(  # noqa: PLR0915 - wiring only
    settings: InfraSettings | None = None,
    *,
    resolve_mail: MailResolver | None = None,
    suwayomi: SuwayomiGateway | None = None,
    mangadex: MangaDexGateway | None = None,
    mailer_factory: MailerFactory = SmtpMailer,
    sync_suwayomi: bool = True,
    http_transport: httpx.AsyncBaseTransport | None = None,
    converter: Converter | None = None,
    azw3: Azw3Converter | None = None,
    start_worker: bool = True,
    notifier: Notifier | None = None,
    dropbox: DropboxGateway | None = None,
) -> FastAPI:
    settings = settings or InfraSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: PLR0915 - wiring only
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        engine = create_engine(settings.db_path)
        secret_box = SecretBox(load_or_create_key(settings.secret_key_path))
        prefs = SettingsService(secret_box)
        client: SuwayomiClient | None = None
        gateway: SuwayomiGateway
        if suwayomi is None:
            client = SuwayomiClient(settings.suwayomi_url)
            gateway = client
        else:
            gateway = suwayomi
        md_client = MangaDexClient() if mangadex is None else None
        md_gateway: MangaDexGateway = md_client if md_client is not None else mangadex  # type: ignore[assignment]
        sessions = sessionmaker(engine)
        jobs = JobQueue()
        library_service = LibraryService(settings.library_dir)
        owner_notifier = notifier or EmailNotifier(sessions, prefs, mailer_factory)
        dropbox_gateway = dropbox or DropboxClient(transport=http_transport)
        pipeline = Pipeline(
            sessions,
            jobs,
            gateway,
            prefs,
            converter or KccConverter(settings.kcc_command, workers=settings.kcc_workers),
            library_service,
            mailer_factory,
            settings.work_dir,
            notifier=owner_notifier,
            dropbox=dropbox_gateway,
        )
        mail_resolver = resolve_mail or make_mail_resolver(prefs, mailer_factory)
        refs = MangaRefs(gateway)
        subscription_service = SubscriptionService(
            sessions,
            gateway,
            jobs,
            prefs,
            owner_notifier,
            link=f"{settings.public_url}/subscriptions",
            refs=refs,
        )
        container = AppContainer(
            settings=settings,
            engine=engine,
            sessions=sessions,
            secrets=secret_box,
            auth=AuthService(rp_id=settings.rp_id, origin=settings.origin),
            prefs=prefs,
            suwayomi=gateway,
            sources=SourcesService(
                gateway, prefs, settings.flaresolverr_url, transport=http_transport
            ),
            catalog=CatalogService(gateway),
            mangadex=MangaDexService(md_gateway, prefs),
            mailer_factory=mailer_factory,
            resolve_mail=mail_resolver,
            jobs=jobs,
            library=library_service,
            history=HistoryService(),
            azw3=azw3 or Azw3Converter(settings.ebook_convert_command),
            pipeline=pipeline,
            dropbox=dropbox_gateway,
            subscriptions=subscription_service,
            refs=refs,
            rebuild=RebuildService(gateway, jobs, refs),
        )
        app.state.container = container
        worker = Worker(sessions, jobs, pipeline, library_service, prefs)
        scheduler = SubscriptionScheduler(subscription_service)
        refs_task: asyncio.Task[None] | None = None
        if start_worker:
            worker.start()
            scheduler.start()
            refs_task = asyncio.create_task(
                backfill_later(refs, sessions, REFS_BACKFILL_DELAY), name="kamome-manga-refs"
            )
        sync_task = asyncio.create_task(_sync_suwayomi(container)) if sync_suwayomi else None
        async with container.sessions() as db:
            await container.auth.purge_expired(db)
            issued = await container.auth.ensure_setup_code(db)
        if issued is not None:
            print_setup_banner(issued.code, issued.expires_at, settings.public_url)
            log.info("setup.code_issued", expires_at=issued.expires_at.isoformat())
        log.info("app.started", version=__version__, public_url=settings.public_url)
        try:
            yield
        finally:
            await scheduler.stop()
            await worker.stop()
            if refs_task is not None:
                refs_task.cancel()
                with suppress(asyncio.CancelledError):
                    await refs_task
            if sync_task is not None:
                sync_task.cancel()
                with suppress(asyncio.CancelledError):
                    await sync_task
            if client is not None:
                await client.aclose()
            if md_client is not None:
                await md_client.aclose()
            await engine.dispose()
            log.info("app.stopped")

    app = FastAPI(
        title="kamome",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(csrf_protect), Depends(load_auth)],
    )
    # Starlette runs the last-added middleware first.
    app.add_middleware(CSRFCookieMiddleware)
    app.add_middleware(LanguageMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_https)

    @app.exception_handler(LoginRequiredError)
    async def _login_required(request: Request, exc: LoginRequiredError) -> Response:
        target = login_redirect_target(exc)
        if "HX-Request" in request.headers:
            return Response(status_code=204, headers={"HX-Redirect": target})
        return RedirectResponse(target, status_code=303)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException) -> Response:
        known = isinstance(exc.detail, str) and exc.detail in _KNOWN_ERRORS
        detail = exc.detail if known else "generic"
        if exc.status_code == 404:
            detail = "not_found"
        if _wants_html(request):
            return render(
                request,
                "error.html",
                {"status": exc.status_code, "detail": detail},
                status_code=exc.status_code,
                headers=exc.headers,
            )
        return JSONResponse({"error": detail}, status_code=exc.status_code, headers=exc.headers)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(account.router)
    app.include_router(onboarding.router)
    app.include_router(images.router)
    app.include_router(catalog.router)
    app.include_router(prepare.router)
    app.include_router(library.router)
    app.include_router(activity.router)
    app.include_router(subscriptions.router)
    app.include_router(preferences.router)
    app.include_router(pages.router)
    return app
