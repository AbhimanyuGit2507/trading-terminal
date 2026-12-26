"""Stops, targets and copied accounts of Intraday trades.

Revision ID: 0014_intraday_stops
Revises: 0013_intraday_trades
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0014_intraday_stops"
down_revision = "0013_intraday_trades"
branch_labels = None
depends_on = None

_PRICES = ("stop_price", "target_price", "trail_by", "best_price")


def upgrade() -> None:
    with op.batch_alter_table("intraday_trades") as table:
        for name in _PRICES:
            table.add_column(sa.Column(name, sa.Numeric(12, 2), nullable=True))
        table.add_column(sa.Column("closing_since", sa.DateTime(timezone=True), nullable=True))
        table.add_column(sa.Column("copy_ids", sa.JSON(), nullable=False, server_default="[]"))
        table.add_column(sa.Column("copies", sa.JSON(), nullable=False, server_default="[]"))
        table.add_column(sa.Column("busy_until", sa.BigInteger(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("intraday_trades") as table:
        for name in ("busy_until", "copies", "copy_ids", "closing_since", *reversed(_PRICES)):
            table.drop_column(name)
