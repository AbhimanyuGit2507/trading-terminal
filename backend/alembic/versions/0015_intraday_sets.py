"""Several options opened with one press on the Intraday page belong together.

Revision ID: 0015_intraday_sets
Revises: 0014_intraday_stops
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0015_intraday_sets"
down_revision = "0014_intraday_stops"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("intraday_trades") as table:
        table.add_column(sa.Column("set_id", sa.Uuid(as_uuid=True), nullable=True))
        table.add_column(sa.Column("set_name", sa.String(16), nullable=True))
        table.add_column(sa.Column("leg_id", sa.String(40), nullable=True))
        table.add_column(sa.Column("follows_rules", sa.Boolean(), nullable=False, server_default=sa.false()))
        table.create_index("ix_intraday_trades_set_id", ["set_id"])


def downgrade() -> None:
    with op.batch_alter_table("intraday_trades") as table:
        table.drop_index("ix_intraday_trades_set_id")
        for name in ("follows_rules", "leg_id", "set_name", "set_id"):
            table.drop_column(name)
