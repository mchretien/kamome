"""Command-line entry point: ``kamome <command>``.

End users never need it, except ``reset-auth`` for access recovery:
``docker compose exec app kamome reset-auth``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Sequence

from kamome import __version__
from kamome.banner import print_setup_banner
from kamome.config import InfraSettings, adopt_legacy_db, adopt_legacy_env
from kamome.db.engine import create_engine, run_migrations, sessionmaker
from kamome.logging_setup import configure_logging, get_logger


def _serve(settings: InfraSettings) -> int:
    import uvicorn  # noqa: PLC0415 - heavy import, only needed here

    run_migrations(settings.db_path)
    uvicorn.run(
        "kamome.web.app:create_app",
        factory=True,
        host=settings.listen_host,
        port=settings.listen_port,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        server_header=False,
        log_config=None,
        workers=1,  # single process by design: the worker runs inside it
    )
    return 0


def _migrate(settings: InfraSettings) -> int:
    run_migrations(settings.db_path)
    get_logger(__name__).info("db.migrated", path=str(settings.db_path))
    return 0


def _reset_auth(settings: InfraSettings) -> int:
    """Forget all passkeys and sessions, print a fresh setup code."""
    from kamome.services.auth import AuthService  # noqa: PLC0415

    async def run() -> None:
        engine = create_engine(settings.db_path)
        try:
            async with sessionmaker(engine)() as db:
                service = AuthService(rp_id=settings.rp_id, origin=settings.origin)
                issued = await service.reset(db)
        finally:
            await engine.dispose()
        print_setup_banner(issued.code, issued.expires_at, settings.public_url)

    run_migrations(settings.db_path)
    asyncio.run(run())
    get_logger(__name__).warning("auth.reset", reason="cli")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kamome", description=__doc__)
    parser.add_argument("--version", action="version", version=f"kamome {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run migrations then start the web server")
    sub.add_parser("migrate", help="apply database migrations")
    sub.add_parser(
        "reset-auth",
        help="revoke every passkey and session, then print a new one-time setup code",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    adopt_legacy_env(os.environ)
    settings = InfraSettings()
    configure_logging(settings.log_level, settings.log_format)
    log = get_logger(__name__)
    match adopt_legacy_db(settings.data_dir):
        case "renamed":
            log.info("db.legacy_renamed", path=str(settings.db_path))
        case "both":
            log.warning("db.legacy_ignored", using=str(settings.db_path))
    handlers = {"serve": _serve, "migrate": _migrate, "reset-auth": _reset_auth}
    return handlers[args.command](settings)
