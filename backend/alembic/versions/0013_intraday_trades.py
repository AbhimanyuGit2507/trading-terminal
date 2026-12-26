"""Trades from the Intraday page, with the time they close by themselves.

Revision ID: 0013_intraday_trades
Revises: 0012_broker_accounts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0013_intraday_trades"
down_revision = "0012_broker_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "intraday_trades",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("contract_id", sa.String(64), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("lots", sa.Integer(), nullable=False),
        sa.Column("lot_size", sa.Integer(), nullable=False),
        sa.Column("trading_mode", sa.String(24), nullable=False),
        sa.Column("product_type", sa.String(16), nullable=False),
        sa.Column("auto_exit", sa.Boolean(), nullable=False),
        sa.Column("exit_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, index=True),
        sa.Column("exits", sa.Integer(), nullable=False),
        sa.Column("filled_quantity", sa.Integer(), nullable=False),
        sa.Column("closed_quantity", sa.Integer(), nullable=False),
        sa.Column("outside_quantity", sa.Integer(), nullable=False),
        sa.Column("entry_price", sa.Numeric(12, 2), nullable=True),
        sa.Column("exit_price", sa.Numeric(12, 2), nullable=True),
        sa.Column("exit_reason", sa.String(120), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("intraday_trades")
