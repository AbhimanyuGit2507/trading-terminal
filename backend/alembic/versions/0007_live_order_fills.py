"""Record how much of each live order really filled.

Revision ID: 0007_live_order_fills
Revises: 0006_system_settings
Create Date: 2026-12-25 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_live_order_fills"
down_revision: str | Sequence[str] | None = "0006_system_settings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("live_orders")}


def upgrade() -> None:
    if "filled_qty" not in _columns():
        op.add_column(
            "live_orders",
            sa.Column("filled_qty", sa.Integer(), nullable=False, server_default="0"),
        )
        op.execute("UPDATE live_orders SET filled_qty = quantity WHERE status = 'TRADED'")


def downgrade() -> None:
    if "filled_qty" in _columns():
        op.drop_column("live_orders", "filled_qty")
