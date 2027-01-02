"""5-second candles, which Dhan does not have.

Revision ID: 0020_second_candles
Revises: 0019_strategy_guards
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0020_second_candles"
down_revision = "0019_strategy_guards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "second_candles",
        sa.Column("symbol", sa.String(20), primary_key=True),
        sa.Column("minute", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("bars", sa.JSON(), nullable=False),
    )
    op.create_index("ix_second_candles_minute", "second_candles", ["minute"])


def downgrade() -> None:
    op.drop_table("second_candles")
