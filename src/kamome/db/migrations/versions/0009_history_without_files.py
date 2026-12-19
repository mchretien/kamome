"""Keep the history, not the files; remember where each manga lives in its source

Library entries outlive their EPUB (``file_purged_at``) and keep what is
needed to build the same book again (chapters, language, author). Jobs,
library entries and subscriptions also store the manga's source and its URL
there, which stay valid when Suwayomi's own manga ids do not (lost database).

The source and URL of mangas still in Suwayomi are filled in by kamome at
startup (``MangaRefs.backfill``): a migration cannot count on Suwayomi being
up, and a manga it misses would never be filled in.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def _refs() -> list[sa.Column[str]]:
    return [
        sa.Column("source_id", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("manga_url", sa.String(length=600), nullable=False, server_default=""),
    ]


def upgrade() -> None:
    with op.batch_alter_table("library_files") as batch:
        batch.add_column(
            sa.Column("author", sa.String(length=300), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("lang", sa.String(length=8), nullable=False, server_default="fr")
        )
        batch.add_column(
            sa.Column("chapter_numbers", sa.Text(), nullable=False, server_default="[]")
        )
        for column in _refs():
            batch.add_column(column)
        batch.add_column(sa.Column("downloaded_at", TS, nullable=True))
        batch.add_column(sa.Column("file_purged_at", TS, nullable=True))
    with op.batch_alter_table("jobs") as batch:
        batch.add_column(
            sa.Column("download_only", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        for column in _refs():
            batch.add_column(column)
    with op.batch_alter_table("subscriptions") as batch:
        for column in _refs():
            batch.add_column(column)

    # What the latest job that built each entry knew about it.
    latest = (
        "(SELECT {col} FROM jobs WHERE jobs.file_id = library_files.id AND jobs.kind != 'send' "
        "ORDER BY jobs.id DESC LIMIT 1)"
    )
    for name in ("author", "lang", "chapter_numbers"):
        op.execute(
            f"UPDATE library_files SET {name} = {latest.format(col=name)} "  # noqa: S608 - fixed names
            f"WHERE EXISTS {latest.format(col='1')}"
        )
    # Replaced by library.keep_hours: kamome no longer keeps files for days.
    op.execute("DELETE FROM settings WHERE key = 'library.retention_days'")


def downgrade() -> None:
    with op.batch_alter_table("subscriptions") as batch:
        batch.drop_column("manga_url")
        batch.drop_column("source_id")
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("manga_url")
        batch.drop_column("source_id")
        batch.drop_column("download_only")
    with op.batch_alter_table("library_files") as batch:
        for column in (
            "file_purged_at",
            "downloaded_at",
            "manga_url",
            "source_id",
            "chapter_numbers",
            "lang",
            "author",
        ):
            batch.drop_column(column)
