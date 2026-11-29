"""Add parquet_partitions table for persistent cloud Parquet storage.

Revision ID: 0005_parquet_partitions
Revises: 0004_live_risk_and_orders
Create Date: 2026-11-29 21:32:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_parquet_partitions"
down_revision: str | Sequence[str] | None = "0004_live_risk_and_orders"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "parquet_partitions",
        sa.Column("partition_key", sa.String(length=64), nullable=False),
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("parquet_bytes", sa.LargeBinary(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("partition_key"),
    )
    op.create_index("ix_parquet_partitions_symbol", "parquet_partitions", ["symbol"])


def downgrade() -> None:
    op.drop_index("ix_parquet_partitions_symbol", table_name="parquet_partitions")
    op.drop_table("parquet_partitions")
