"""Extra Dhan accounts that copy the main one.

Revision ID: 0012_broker_accounts
Revises: 0011_strategy_rules
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0012_broker_accounts"
down_revision = "0011_strategy_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "broker_accounts",
        sa.Column("id", sa.String(12), primary_key=True),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("lot_multiplier", sa.Numeric(6, 2), nullable=False),
        sa.Column("copy_trades", sa.Boolean(), nullable=False),
        sa.Column("live_orders", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "position_corrections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("account_id", sa.String(12), nullable=True, index=True),
        sa.Column("contract_id", sa.String(64), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    for table in ("live_orders", "virtual_orders"):
        op.add_column(table, sa.Column("account_id", sa.String(12), nullable=True))
        op.create_index(f"ix_{table}_account_id", table, ["account_id"])


def downgrade() -> None:
    for table in ("live_orders", "virtual_orders"):
        op.drop_index(f"ix_{table}_account_id", table_name=table)
        op.drop_column(table, "account_id")
    op.drop_table("position_corrections")
    op.drop_table("broker_accounts")
