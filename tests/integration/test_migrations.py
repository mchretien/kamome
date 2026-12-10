from __future__ import annotations

import sqlite3
from pathlib import Path

from kamome.db.engine import run_migrations


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "kamome.db"
    run_migrations(db)
    run_migrations(db)
    with sqlite3.connect(db) as conn:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert {"settings", "alembic_version"} <= tables
    assert mode == "wal"


def test_migrations_match_the_models(tmp_path: Path) -> None:
    """Autogenerate must find nothing to change once all migrations ran."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import create_engine

    from kamome.db.models import Base

    db = tmp_path / "kamome.db"
    run_migrations(db)
    engine = create_engine(f"sqlite:///{db}")
    with engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"render_as_batch": True})
        diff = compare_metadata(context, Base.metadata)
    engine.dispose()
    assert diff == []
