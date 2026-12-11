"""MangaDex links made automatically, and mangas the owner keeps unlinked

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    with op.batch_alter_table("manga_links") as batch:
        batch.add_column(
            sa.Column("automatic", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.create_table(
        "mangadex_optouts",
        sa.Column("manga_id", sa.Integer(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("manga_id", name=op.f("pk_mangadex_optouts")),
    )


def downgrade() -> None:
    op.drop_table("mangadex_optouts")
    with op.batch_alter_table("manga_links") as batch:
        batch.drop_column("automatic")
