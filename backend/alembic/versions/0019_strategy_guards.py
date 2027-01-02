"""Stop losses, targets and the mode of saved strategies.

Revision ID: 0019_strategy_guards
Revises: 0018_running_strategies
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0019_strategy_guards"
down_revision = "0018_running_strategies"
branch_labels = None
depends_on = None

_JSON = JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "strategy_guards",
        sa.Column(
            "strategy_id",
            sa.Uuid(),
            sa.ForeignKey(
                "strategies.id", ondelete="CASCADE", name="fk_strategy_guards_strategy_id_strategies"
            ),
            nullable=False,
        ),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("stop_value", sa.Float(), nullable=True),
        sa.Column("stop_unit", sa.String(4), nullable=False),
        sa.Column("target_value", sa.Float(), nullable=True),
        sa.Column("target_unit", sa.String(4), nullable=False),
        sa.Column("margin", sa.Float(), nullable=True),
        sa.Column("legs_json", _JSON, nullable=False),
        sa.Column("alerts_json", _JSON, nullable=False),
        sa.Column("exits_json", _JSON, nullable=False),
        sa.Column("exits_done", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("strategy_id", name="pk_strategy_guards"),
    )


def downgrade() -> None:
    op.drop_table("strategy_guards")
