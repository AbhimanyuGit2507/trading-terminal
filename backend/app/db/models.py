"""PostgreSQL ORM models for strategies and idempotent virtual/live orders."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

JSON_VARIANT = JSONB().with_variant(JSON(), "sqlite")


def utc_now() -> datetime:
    return datetime.now(UTC)


class StrategyModel(Base):
    __tablename__ = "strategies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="builder")
    legs_json: Mapped[list[dict]] = mapped_column(JSON_VARIANT, nullable=False, default=list)
    closed_legs_json: Mapped[list[dict]] = mapped_column(JSON_VARIANT, nullable=False, default=list)
    realized_pnl: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    metadata_json: Mapped[dict] = mapped_column(JSON_VARIANT, nullable=False, default=dict)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    orders: Mapped[list[VirtualOrderModel]] = relationship(
        back_populates="strategy",
        cascade="save-update, merge",
    )


class VirtualOrderModel(Base):
    __tablename__ = "virtual_orders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[str | None] = mapped_column(String(12), nullable=True, index=True)
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("strategies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    idempotency_key: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, unique=True
    )
    parent_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("virtual_orders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    slice_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_slices: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    trading_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="SIMULATOR")
    contract_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False, default="OPEN")
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    fill_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="FILLED")
    broker_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSON_VARIANT, nullable=False, default=dict)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    strategy: Mapped[StrategyModel | None] = relationship(back_populates="orders")
    child_orders: Mapped[list[VirtualOrderModel]] = relationship(
        remote_side=[id],
        uselist=True,
    )


class BrokerCredentialModel(Base):
    __tablename__ = "broker_credentials"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    broker: Mapped[str] = mapped_column(String(24), nullable=False, unique=True, default="DHAN")
    client_id: Mapped[str] = mapped_column(String(64), nullable=False)
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    account_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ucc: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class BrokerAccountModel(Base):
    """An extra Dhan account that copies the main one. Its token is in broker_credentials."""

    __tablename__ = "broker_accounts"

    id: Mapped[str] = mapped_column(String(12), primary_key=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    lot_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    copy_trades: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    live_orders: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class PositionCorrectionModel(Base):
    """Quantity that left a real account without an order from this app: a stop, a target, the
    kill switch, Dhan's own square-off or the Dhan app. Added to the orders, it gives what is open.
    """

    __tablename__ = "position_corrections"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[str | None] = mapped_column(String(12), nullable=True, index=True)
    contract_id: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)  # signed, like a buy or a sell
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class LiveOrderModel(Base):
    __tablename__ = "live_orders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # The extra account this order was for. Empty means the main account.
    account_id: Mapped[str | None] = mapped_column(String(12), nullable=True, index=True)
    strategy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("strategies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    idempotency_key: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, unique=True
    )
    parent_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("live_orders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    slice_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_slices: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    trading_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="DHAN_SANDBOX")
    environment: Mapped[str] = mapped_column(String(16), nullable=False, default="SANDBOX")
    contract_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    exchange_segment: Mapped[str] = mapped_column(String(16), nullable=False, default="NSE_FNO")
    security_id: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False, default="OPEN_LEGS")
    product_type: Mapped[str] = mapped_column(String(16), nullable=False, default="MARGIN")
    order_type: Mapped[str] = mapped_column(String(16), nullable=False, default="LIMIT")
    is_super_order: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    filled_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    fill_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    stop_loss_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    trailing_jump: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    oms_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSON_VARIANT, nullable=False, default=dict)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class IntradayTradeModel(Base):
    """One option trade from the Intraday page.

    The key of its entry order is its own id, or that of the set it was opened with.
    """

    __tablename__ = "intraday_trades"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    # Options opened with one press of UP, DOWN or SIDEWAYS share one order and belong together.
    set_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    set_name: Mapped[str | None] = mapped_column(String(16), nullable=True)
    leg_id: Mapped[str | None] = mapped_column(String(40), nullable=True)  # which leg of the button's setup
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    # Its own stop or target was reached while the app may not close by itself: {"text", "state": ASKING or SEEN}
    alert: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    slippage_pct: Mapped[float | None] = mapped_column(Float, nullable=True)  # its orders together
    follows_rules: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # loss and profit rules
    contract_id: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_size: Mapped[int] = mapped_column(Integer, nullable=False)
    trading_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    product_type: Mapped[str] = mapped_column(String(16), nullable=False)
    auto_exit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    exit_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="OPENING", index=True)
    exits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # exit orders tried so far
    filled_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    closed_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Closed by the kill switch, by Dhan or in the Dhan app, at a price this app does not know.
    outside_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    trail_by: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    best_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)  # what the trail follows
    # Set when an exit by itself has begun, so that it is seen through even if the price turns.
    closing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    copy_ids: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)  # other accounts asked to copy it
    copies: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)  # and what they did last
    # Unix milliseconds. Only one copy of the server may work on a trade at a time.
    busy_until: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IntradayRunModel(Base):
    """A strategy that the big buttons open and close, with the legs it was started with."""

    __tablename__ = "intraday_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    expiry: Mapped[date] = mapped_column(Date, nullable=False)
    trading_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    legs: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    follows: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)  # the big buttons act on it
    mode: Mapped[str] = mapped_column(String(12), nullable=False)  # MANUAL, ASSISTED or AUTOMATIC
    setup: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)  # how an entry level chooses its options
    margin: Mapped[float | None] = mapped_column(Float, nullable=True)  # of what is open, to tell a result in %
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # it has opened something
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


class QuoteSampleModel(Base):
    """Five minutes of one option's prices, second by second and packed, to practise on."""

    __tablename__ = "quote_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    contract_id: Mapped[str] = mapped_column(String(64), nullable=False)
    start: Mapped[int] = mapped_column(Integer, nullable=False)  # seconds after midnight, Indian time
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class PracticeDayModel(Base):
    """What each way to send an order would have cost on one day."""

    __tablename__ = "practice_days"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class IntradayLevelModel(Base):
    """A level of the index, or of the profit, at which a button of the Intraday page trades or tells."""

    __tablename__ = "intraday_levels"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    day: Mapped[date] = mapped_column(Date, nullable=False, index=True)  # the one day it works on
    trading_mode: Mapped[str] = mapped_column(String(20), nullable=False)
    button: Mapped[str] = mapped_column(String(16), nullable=False)  # UP, DOWN, SIDEWAYS or ALL
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # ENTRY, TARGET or STOP
    symbol: Mapped[str | None] = mapped_column(String(20), nullable=True)  # empty: rupees, everything together
    # The strategy that it belongs to. Its exits are for button RUN: at an index level, or without a symbol in % of
    # the margin. What happens when such a level is reached is up to the strategy's mode, not to `trades`.
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    above: Mapped[bool] = mapped_column(Boolean, nullable=False)  # reached from below, or from above
    first_level: Mapped[float] = mapped_column(Float, nullable=False)  # as the user set it
    level: Mapped[float] = mapped_column(Float, nullable=False)  # where it has moved to
    trail: Mapped[float | None] = mapped_column(Float, nullable=True)
    mark: Mapped[float | None] = mapped_column(Float, nullable=True)  # the price it last moved at, or the best one
    trades: Mapped[bool] = mapped_column(Boolean, nullable=False)  # or only tells
    setup: Mapped[dict[str, Any]] = mapped_column(JSON_VARIANT, nullable=False)  # how an entry chooses its options
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # an exit that has seen its trade
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RiskConfigModel(Base):
    __tablename__ = "risk_config"

    id: Mapped[str] = mapped_column(String(24), primary_key=True, default="global")
    active_execution_mode: Mapped[str] = mapped_column(
        String(24), nullable=False, default="PAPER_LIVE"
    )
    daily_kill_switch_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    kill_switch_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    kill_switch_engaged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    exit_incomplete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    exit_env: Mapped[str | None] = mapped_column(String(8), nullable=True)  # LIVE or SANDBOX
    daily_max_loss_inr: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("25000.00")
    )
    max_lots_per_order: Mapped[int] = mapped_column(Integer, nullable=False, default=50)
    max_open_lots: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    max_daily_trades: Mapped[int] = mapped_column(Integer, nullable=False, default=50)
    product_type: Mapped[str] = mapped_column(String(16), nullable=False, default="MARGIN")
    limit_buffer_ticks: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class ParquetPartitionModel(Base):
    __tablename__ = "parquet_partitions"

    partition_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    parquet_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class SystemSettingModel(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class PaperRuleModel(Base):
    __tablename__ = "paper_rules"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    rule_json: Mapped[dict] = mapped_column(JSON_VARIANT, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class PaperTradeModel(Base):
    __tablename__ = "paper_trades"
    # One trade per rule and expiry, even if two copies of the server run at once.
    __table_args__ = (UniqueConstraint("rule_id", "expiry", name="uq_paper_trades_rule_expiry"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rule_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("paper_rules.id", ondelete="CASCADE"), nullable=False
    )
    expiry: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="OPEN")
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    credit: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    edge: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
    legs_json: Mapped[list[dict]] = mapped_column(JSON_VARIANT, nullable=False)
    spot_entry: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    open_pnl: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    marked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    charges: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    net_pnl: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)


class PaperLogModel(Base):
    __tablename__ = "paper_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rule_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("paper_rules.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)


class StrategyRuleModel(Base):
    """A saved strategy in the backtester's format, which can also be paper traded."""

    __tablename__ = "strategy_rules"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    request_json: Mapped[dict] = mapped_column(JSON_VARIANT, nullable=False)
    paper: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    paper_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    state_json: Mapped[dict | None] = mapped_column(JSON_VARIANT, nullable=True)
    # Two copies of the server can run during a deploy. Only the first to save a step keeps it.
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    __mapper_args__: ClassVar[dict[str, Any]] = {"version_id_col": version}


class StrategyRuleTradeModel(Base):
    __tablename__ = "strategy_rule_trades"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rule_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("strategy_rules.id", ondelete="CASCADE"), nullable=False, index=True
    )
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    record_json: Mapped[dict] = mapped_column(JSON_VARIANT, nullable=False)
    net_pnl: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)


class StrategyRuleLogModel(Base):
    __tablename__ = "strategy_rule_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rule_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("strategy_rules.id", ondelete="CASCADE"), nullable=False, index=True
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)


class BrokerTradeModel(Base):
    """An execution from Dhan's own trade history, wherever the order was placed."""

    __tablename__ = "broker_trades"
    __table_args__ = (UniqueConstraint("order_id", "trade_id", name="uq_broker_trades_order_trade"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    trade_id: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_id: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    charges: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    traded_on: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    traded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JournalNoteModel(Base):
    __tablename__ = "journal_notes"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class AlertModel(Base):
    __tablename__ = "alerts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    delivery: Mapped[str] = mapped_column(String(8), nullable=False, default="PENDING")
    # Events that must be told once (a fill, a daily summary) carry a key.
    dedup_key: Mapped[str | None] = mapped_column(String(120), nullable=True, unique=True)


class ApprovalModel(Base):
    """A second person's answer about one large live order."""

    __tablename__ = "approvals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    approver: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PriceAlertModel(Base):
    __tablename__ = "price_alerts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contract_ids: Mapped[list[str]] = mapped_column(JSON_VARIANT, nullable=False)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    level: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    note: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    last_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StrategyGuardModel(Base):
    """Stop losses, targets and the mode of one saved strategy, watched on the server."""

    __tablename__ = "strategy_guards"

    strategy_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("strategies.id", ondelete="CASCADE"), primary_key=True
    )
    mode: Mapped[str] = mapped_column(String(12), nullable=False, default="ASSISTED")
    stop_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_unit: Mapped[str] = mapped_column(String(4), nullable=False, default="INR")
    target_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    target_unit: Mapped[str] = mapped_column(String(4), nullable=False, default="INR")
    margin: Mapped[float | None] = mapped_column(Float, nullable=True)  # when a level in % was set
    legs_json: Mapped[dict] = mapped_column(JSON_VARIANT, nullable=False, default=dict)
    alerts_json: Mapped[dict] = mapped_column(JSON_VARIANT, nullable=False, default=dict)
    exits_json: Mapped[list[dict]] = mapped_column(JSON_VARIANT, nullable=False, default=list)
    exits_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Goes up with every change. Two copies of the server can't both act on the same state.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    __mapper_args__: ClassVar[dict[str, Any]] = {"version_id_col": version}


class SecondCandlesModel(Base):
    """One minute of 5-second candles of an index or share, built from Dhan's live prices."""

    __tablename__ = "second_candles"

    symbol: Mapped[str] = mapped_column(String(20), primary_key=True)
    minute: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False, index=True)  # unix seconds
    bars: Mapped[list[list[float]]] = mapped_column(JSON, nullable=False)  # [second, open, high, low, close]
