"""Saved strategies and their paper trading.

Revision ID: 0011_strategy_rules
Revises: 0010_journal_and_alerts
Create Date: 2026-12-26 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0011_strategy_rules"
down_revision: str | Sequence[str] | None = "0010_journal_and_alerts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = JSONB().with_variant(sa.JSON(), "sqlite")


def _rule_id() -> sa.Column[object]:
    return sa.Column(
        "rule_id", sa.Uuid(), sa.ForeignKey("strategy_rules.id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "strategy_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("request_json", _JSON, nullable=False),
        sa.Column("paper", sa.Boolean(), nullable=False),
        sa.Column("paper_since", sa.DateTime(timezone=True)),
        sa.Column("state_json", _JSON),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "strategy_rule_trades",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _rule_id(),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("record_json", _JSON, nullable=False),
        sa.Column("net_pnl", sa.Numeric(14, 2), nullable=False),
    )
    op.create_index("ix_strategy_rule_trades_rule_id", "strategy_rule_trades", ["rule_id"])
    op.create_table(
        "strategy_rule_log",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _rule_id(),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
    )
    op.create_index("ix_strategy_rule_log_rule_id", "strategy_rule_log", ["rule_id"])


def downgrade() -> None:
    op.drop_table("strategy_rule_log")
    op.drop_table("strategy_rule_trades")
    op.drop_table("strategy_rules")
