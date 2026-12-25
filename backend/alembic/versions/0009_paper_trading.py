"""Rules, trades and decisions of the paper-trading engine.

Revision ID: 0009_paper_trading
Revises: 0008_exit_incomplete
Create Date: 2026-12-25 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0009_paper_trading"
down_revision: str | Sequence[str] | None = "0008_exit_incomplete"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "paper_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("rule_json", _JSON, nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "paper_trades",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "rule_id", sa.Uuid(), sa.ForeignKey("paper_rules.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("expiry", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("credit", sa.Numeric(12, 2), nullable=False),
        sa.Column("edge", sa.Numeric(8, 2), nullable=False),
        sa.Column("legs_json", _JSON, nullable=False),
        sa.Column("spot_entry", sa.Numeric(12, 2), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open_pnl", sa.Numeric(14, 2)),
        sa.Column("marked_at", sa.DateTime(timezone=True)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("exit_reason", sa.String(64)),
        sa.Column("charges", sa.Numeric(14, 2)),
        sa.Column("net_pnl", sa.Numeric(14, 2)),
        sa.UniqueConstraint("rule_id", "expiry", name="uq_paper_trades_rule_expiry"),
    )
    op.create_table(
        "paper_log",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "rule_id", sa.Uuid(), sa.ForeignKey("paper_rules.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("paper_log")
    op.drop_table("paper_trades")
    op.drop_table("paper_rules")
