"""volumes defined by hand

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "volume_overrides",
        sa.Column("manga_id", sa.Integer(), nullable=False),
        sa.Column("volume", sa.String(length=20), nullable=False),
        sa.Column("first_chapter", sa.String(length=20), nullable=False),
        sa.Column("last_chapter", sa.String(length=20), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("manga_id", "volume", name=op.f("pk_volume_overrides")),
    )


def downgrade() -> None:
    op.drop_table("volume_overrides")
