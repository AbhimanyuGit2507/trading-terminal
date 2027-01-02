"""Strategies that run on the Assisted Execution page, and what the smart order collects to learn from.

Revision ID: 0018_running_strategies
Revises: 0017_exit_env
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0018_running_strategies"
down_revision = "0017_exit_env"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "intraday_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("plan_id", sa.String(40), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("expiry", sa.Date(), nullable=False),
        sa.Column("trading_mode", sa.String(24), nullable=False),
        sa.Column("legs", sa.JSON(), nullable=False),
        sa.Column("follows", sa.Boolean(), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("setup", sa.JSON(), nullable=False),
        sa.Column("margin", sa.Float(), nullable=True),
        sa.Column("used", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_intraday_runs_closed_at", "intraday_runs", ["closed_at"])
    op.add_column("intraday_trades", sa.Column("run_id", sa.Uuid(), nullable=True))
    op.add_column("intraday_trades", sa.Column("alert", sa.JSON(), nullable=True))
    op.add_column("intraday_trades", sa.Column("slippage_pct", sa.Float(), nullable=True))
    op.create_index("ix_intraday_trades_run_id", "intraday_trades", ["run_id"])
    op.add_column("intraday_levels", sa.Column("run_id", sa.Uuid(), nullable=True))
    op.create_table(
        "quote_samples",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("contract_id", sa.String(64), nullable=False),
        sa.Column("start", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
    )
    op.create_index("ix_quote_samples_day", "quote_samples", ["day"])
    op.create_table(
        "practice_days",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("result", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("practice_days")
    op.drop_table("quote_samples")
    op.drop_column("intraday_levels", "run_id")
    op.drop_index("ix_intraday_trades_run_id", "intraday_trades")
    op.drop_column("intraday_trades", "slippage_pct")
    op.drop_column("intraday_trades", "alert")
    op.drop_column("intraday_trades", "run_id")
    op.drop_table("intraday_runs")
