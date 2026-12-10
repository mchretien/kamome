"""mangadex: response cache and manga links

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "mangadex_cache",
        sa.Column("key", sa.String(length=300), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("fetched_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_mangadex_cache")),
    )
    op.create_table(
        "manga_links",
        sa.Column("manga_id", sa.Integer(), nullable=False),
        sa.Column("mangadex_id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("chapter_numbers_reset", sa.Boolean(), nullable=False),
        sa.Column("linked_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("manga_id", name=op.f("pk_manga_links")),
    )


def downgrade() -> None:
    op.drop_table("manga_links")
    op.drop_table("mangadex_cache")
