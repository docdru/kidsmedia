"""Allow now: boosts (SPEC §3.6).

Adds the `boosts` table and `plays.boosted` (0 for every existing play, so history
and today's counts stay as they are).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Plain ADD COLUMN, not batch mode, so the plays history isn't rebuilt.
    op.add_column("plays", sa.Column("boosted", sa.Boolean, nullable=False, server_default="0"))
    op.create_table(
        "boosts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "profile_id",
            sa.Integer,
            sa.ForeignKey("profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("all_groups", sa.Boolean, nullable=False),
        sa.Column("group_ids", sa.JSON, nullable=False),
        sa.Column("minutes", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("ends_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_boosts_profile_ends", "boosts", ["profile_id", "ends_at"])


def downgrade() -> None:
    op.drop_index("ix_boosts_profile_ends", "boosts")
    op.drop_table("boosts")
    with op.batch_alter_table("plays") as batch:
        batch.drop_column("boosted")
