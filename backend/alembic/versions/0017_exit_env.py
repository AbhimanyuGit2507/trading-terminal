"""Remember whether an unfinished emergency exit was in the real account or in Dhan's practice system.

Revision ID: 0017_exit_env
Revises: 0016_intraday_levels
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0017_exit_env"
down_revision = "0016_intraday_levels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("risk_config", sa.Column("exit_env", sa.String(8), nullable=True))


def downgrade() -> None:
    op.drop_column("risk_config", "exit_env")
