"""Index levels for the buttons of the Intraday page.

Revision ID: 0016_intraday_levels
Revises: 0015_intraday_sets
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0016_intraday_levels"
down_revision = "0015_intraday_sets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "intraday_levels",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("trading_mode", sa.String(20), nullable=False),
        sa.Column("button", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("symbol", sa.String(20), nullable=True),
        sa.Column("above", sa.Boolean(), nullable=False),
        sa.Column("first_level", sa.Float(), nullable=False),
        sa.Column("level", sa.Float(), nullable=False),
        sa.Column("trail", sa.Float(), nullable=True),
        sa.Column("mark", sa.Float(), nullable=True),
        sa.Column("trades", sa.Boolean(), nullable=False),
        sa.Column("setup", sa.JSON(), nullable=False),
        sa.Column("used", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_intraday_levels_day", "intraday_levels", ["day"])


def downgrade() -> None:
    op.drop_table("intraday_levels")
