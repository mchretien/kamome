"""Alembic environment (synchronous, SQLite)."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool

from kamome.db.engine import install_sync_pragmas
from kamome.db.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = config.get_main_option("sqlalchemy.url")
    if url is None:
        msg = "sqlalchemy.url is not configured"
        raise RuntimeError(msg)
    engine = create_engine(url, poolclass=pool.NullPool)
    install_sync_pragmas(engine)
    with engine.connect() as connection:
        # SQLite cannot ALTER most things in place: batch mode recreates tables.
        context.configure(
            connection=connection, target_metadata=target_metadata, render_as_batch=True
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
