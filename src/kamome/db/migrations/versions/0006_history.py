"""search history and recently opened mangas

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "search_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=300), nullable=False),
        sa.Column("query", sa.String(length=300), nullable=False),
        sa.Column("searched_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_search_history")),
        sa.UniqueConstraint("key", name=op.f("uq_search_history_key")),
    )
    op.create_index(
        op.f("ix_search_history_searched_at"), "search_history", ["searched_at"], unique=False
    )
    op.create_table(
        "recent_mangas",
        sa.Column("manga_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("thumbnail_url", sa.String(length=500), nullable=False),
        sa.Column("opened_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("manga_id", name=op.f("pk_recent_mangas")),
    )
    op.create_index(
        op.f("ix_recent_mangas_opened_at"), "recent_mangas", ["opened_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_recent_mangas_opened_at"), table_name="recent_mangas")
    op.drop_table("recent_mangas")
    op.drop_index(op.f("ix_search_history_searched_at"), table_name="search_history")
    op.drop_table("search_history")
