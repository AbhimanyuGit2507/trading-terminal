"""Dhan's trade history, journal notes, alerts, price alerts and order approvals.

Revision ID: 0010_journal_and_alerts
Revises: 0009_paper_trading
Create Date: 2026-12-26 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0010_journal_and_alerts"
down_revision: str | Sequence[str] | None = "0009_paper_trading"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "broker_trades",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("trade_id", sa.String(64), nullable=False),
        sa.Column("contract_id", sa.String(64), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.Column("charges", sa.Numeric(14, 4)),
        sa.Column("traded_on", sa.Date(), nullable=False),
        sa.Column("traded_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("order_id", "trade_id", name="uq_broker_trades_order_trade"),
    )
    op.create_index("ix_broker_trades_traded_on", "broker_trades", ["traded_on"])
    op.create_table(
        "journal_notes",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "alerts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("delivery", sa.String(8), nullable=False),
        sa.Column("dedup_key", sa.String(120), unique=True),
    )
    op.create_index("ix_alerts_at", "alerts", ["at"])
    op.create_table(
        "price_alerts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("contract_ids", _JSON, nullable=False),
        sa.Column("direction", sa.String(8), nullable=False),
        sa.Column("level", sa.Numeric(14, 2), nullable=False),
        sa.Column("note", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_price", sa.Numeric(14, 2)),
        sa.Column("triggered_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "approvals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("approver", sa.String(200), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_approvals_created_at", "approvals", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_approvals_created_at", table_name="approvals")
    op.drop_table("approvals")
    op.drop_table("price_alerts")
    op.drop_index("ix_alerts_at", table_name="alerts")
    op.drop_table("alerts")
    op.drop_table("journal_notes")
    op.drop_index("ix_broker_trades_traded_on", table_name="broker_trades")
    op.drop_table("broker_trades")
