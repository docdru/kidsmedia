"""Special days (SPEC §3.7): the `special_days` table. Vacations and other dates that
follow the rules of another day. Empty at first, so nothing changes for existing rules.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "special_days",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "profile_id",
            sa.Integer,
            sa.ForeignKey("profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("start_day", sa.String, nullable=False),
        sa.Column("end_day", sa.String, nullable=False),
        sa.Column("acts_as", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_special_days_profile_end", "special_days", ["profile_id", "end_day"])


def downgrade() -> None:
    op.drop_index("ix_special_days_profile_end", "special_days")
    op.drop_table("special_days")
