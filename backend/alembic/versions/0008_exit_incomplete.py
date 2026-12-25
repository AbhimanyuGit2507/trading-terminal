"""Remember an unfinished emergency exit across a server restart.

Revision ID: 0008_exit_incomplete
Revises: 0007_live_order_fills
Create Date: 2026-12-25 14:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_exit_incomplete"
down_revision: str | Sequence[str] | None = "0007_live_order_fills"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("risk_config")}


def upgrade() -> None:
    if "exit_incomplete" not in _columns():
        op.add_column(
            "risk_config",
            sa.Column("exit_incomplete", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    if "exit_incomplete" in _columns():
        op.drop_column("risk_config", "exit_incomplete")
