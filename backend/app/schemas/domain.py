"""Canonical Pydantic v2 API schemas exported to OpenAPI -> /shared/types/api.ts."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, model_validator

# An index, or a stock as NSE writes it (M&M, BAJAJ-AUTO, 360ONE).
Symbol = Annotated[str, Field(pattern=r"^[A-Z0-9&-]{1,20}$")]
ExchangeSegment = Literal["NSE_FNO", "BSE_FNO"]
OptionSide = Literal["BUY", "SELL"]
LegOptionType = Literal["CE", "PE", "FUT"]
TradingMode = Literal[
    "SIMULATOR", "PAPER", "PAPER_LIVE", "SANDBOX", "DHAN_SANDBOX", "LIVE", "DHAN_LIVE"
]
ExecutionMode = Literal["SIMULATOR", "PAPER_LIVE", "DHAN_SANDBOX", "DHAN_LIVE"]
ProductType = Literal["MARGIN", "INTRADAY"]
BrokerOrderType = Literal["LIMIT", "MARKET"]
# MOCK_FALLBACK: generated test prices (MARKET_DATA_SOURCE=mock), refused in production.
FeedStatus = Literal[
    "LIVE_DHAN", "DATA_API_BLOCKED", "MOCK_FALLBACK", "TOKEN_EXPIRED", "DISCONNECTED"
]
# UNKNOWN: Dhan never confirmed whether it received the order, so it must not be sent again blindly.
OrderStatus = Literal[
    "SUBMITTING",
    "UNKNOWN",
    "PENDING",
    "TRANSIT",
    "PART_TRADED",
    "TRADED",
    "FILLED",
    "REJECTED",
    "CANCELLED",
    "EXPIRED",
]
OrderLifecycleAction = Literal[
    "OPEN_LEGS",
    "ADD_LOTS",
    "PARTIAL_EXIT",
    "FLIP_SIDE",
    "SQUARE_OFF_ALL",
    "SETTLED_AT_EXPIRY",
]
SimulatorStepSize = Literal[
    "-1d",
    "-2h",
    "-1h",
    "-30m",
    "-15m",
    "-5m",
    "-1m",
    "+1m",
    "+5m",
    "+15m",
    "+30m",
    "+1h",
    "+2h",
    "+1d",
    "SOD",
    "EOD",
]


class InstrumentSpecSchema(BaseModel):
    symbol: Symbol
    exchange: ExchangeSegment
    lot_size: int
    strike_step: float
    tick_size: float
    freeze_qty: int
    has_weekly: bool
    expiry_weekday: int
    effective_from: date


class ExpiryInfoSchema(BaseModel):
    expiry_date: date
    label: str
    is_weekly: bool
    is_monthly: bool
    dte: int
    lot_size: int


class LegQuoteSchema(BaseModel):
    """Live/simulated quote for any active leg contract (supports multi-expiry activeLegQuotes)."""

    contract_id: str
    expiry: date
    strike: float | None = None
    option_type: LegOptionType
    ltp: float
    bid: float
    ask: float
    iv: float  # percentage e.g. 14.25
    delta: float
    gamma: float
    theta: float  # per calendar day
    vega: float
    forward_price: float
    updated_at: datetime
    is_live: bool = False  # true only for a current price streamed or fetched from Dhan


class QuoteBatchRequest(BaseModel):
    contract_ids: list[str] = Field(min_length=1, max_length=100)
    as_of: datetime | None = None


class QuoteBatchResponse(BaseModel):
    as_of: datetime
    quotes: dict[str, LegQuoteSchema]


class OptionChainRowSchema(BaseModel):
    """A price of 0 means that nobody quoted or recorded one. It is never filled in."""

    strike: float
    ce_contract_id: str
    pe_contract_id: str
    ce_ltp: float
    ce_bid: float
    ce_ask: float
    ce_iv: float
    ce_delta: float
    ce_gamma: float
    ce_theta: float
    ce_vega: float
    ce_oi: int
    ce_oi_change: int
    pe_ltp: float
    pe_bid: float
    pe_ask: float
    pe_iv: float
    pe_delta: float
    pe_gamma: float
    pe_theta: float
    pe_vega: float
    pe_oi: int
    pe_oi_change: int


class OptionChainSnapshotSchema(BaseModel):
    symbol: Symbol
    exchange: ExchangeSegment
    expiry: date
    as_of: datetime
    spot: float
    futures_price: float
    forward_price: float
    india_vix: float
    atm_strike: float
    lot_size: int
    strike_step: float
    futures_contract_id: str
    feed_status: FeedStatus = "DISCONNECTED"
    day_open: float = 0.0
    spot_change: float = 0.0
    spot_change_pct: float = 0.0
    atm_strike_fut: float = 0.0
    atm_strike_synth: float = 0.0
    atm_iv: float = 0.0
    straddle_premium: float = 0.0
    pcr: float = 0.0
    total_call_oi: int = 0
    total_put_oi: int = 0
    total_call_oi_change: int = 0
    total_put_oi_change: int = 0
    max_pain: float = 0.0
    expiries: list[ExpiryInfoSchema]
    rows: list[OptionChainRowSchema]


class StrategyLegSchema(BaseModel):
    leg_id: str
    contract_id: str
    symbol: Symbol
    exchange: ExchangeSegment = "NSE_FNO"
    expiry: date
    strike: float | None = None
    option_type: LegOptionType
    side: OptionSide
    lots: int = Field(ge=1)
    lot_size: int = Field(ge=1)
    entry_price: float = Field(ge=0.0)
    entry_iv: float = Field(ge=0.0)  # decimal e.g. 0.145
    forward_at_base: float | None = None
    enabled: bool = True
    status: Literal["OPEN", "CLOSED"] = "OPEN"
    product_type: ProductType | None = None
    target_price: float | None = Field(default=None, ge=0.0)
    stop_loss_price: float | None = Field(default=None, ge=0.0)
    trailing_jump: float | None = Field(default=None, ge=0.0)
    entry_time: datetime | None = None  # when the entry price was taken (market or replay time)
    placed_mode: TradingMode | None = None  # where the leg was executed; None = still a plan
    pending_action: Literal["OPEN", "EXIT"] | None = None  # order sent, result not final yet
    pending_key: UUID | None = None  # idempotency key of that order
    pending_lots: int | None = Field(default=None, ge=1)


class ClosedLegRecordSchema(BaseModel):
    leg_id: str
    contract_id: str
    symbol: Symbol
    expiry: date
    strike: float | None = None
    option_type: LegOptionType
    side: OptionSide
    lots_closed: int = Field(ge=1)
    lot_size: int = Field(ge=1)
    entry_price: float
    exit_price: float
    realized_pnl: float
    closed_at: datetime
    entry_time: datetime | None = None
    placed_mode: TradingMode | None = None  # where it was traded; empty on older records
    exit_key: UUID | None = None  # the order that closed it; empty on older records


class WhatIfParamsSchema(BaseModel):
    target_spot: float
    target_datetime: datetime
    iv_shift_pct: float = 0.0


class PayoffEvaluateRequest(BaseModel):
    symbol: Symbol
    spot: float
    as_of: datetime
    legs: list[StrategyLegSchema]
    what_if: WhatIfParamsSchema | None = None
    realized_pnl: float = 0.0
    include_charges: bool = False
    atm_iv: float = 0.14


class PayoffPointSchema(BaseModel):
    spot: float
    expiry_pnl: float
    target_pnl: float


class NetGreeksSchema(BaseModel):
    delta: float
    gamma: float
    theta: float
    vega: float


class MarginBreakdownSchema(BaseModel):
    span_proxy: float
    exposure_proxy: float
    total_margin: float
    hedge_benefit: float
    margin_source: str = "estimated_stress"


class PayoffEvaluateResponse(BaseModel):
    points: list[PayoffPointSchema]
    breakevens: list[float]
    target_breakevens: list[float]
    max_profit: float | None
    max_loss: float | None
    max_profit_unlimited: bool
    max_loss_unlimited: bool
    risk_reward: float | None
    pop: float
    net_greeks: NetGreeksSchema
    current_mtm_pnl: float
    estimated_charges: float
    margin: MarginBreakdownSchema
    sd_1_low: float
    sd_1_high: float
    sd_2_low: float
    sd_2_high: float


class OrderLegInstruction(BaseModel):
    leg_id: str | None = None
    contract_id: str
    side: OptionSide
    lots: int = Field(ge=1)
    lot_size: int | None = Field(default=None, ge=1)
    limit_price: Decimal | None = None
    entry_price: Decimal | None = None  # used to compute realized_pnl_delta on exits
    product_type: ProductType | None = None
    order_type: BrokerOrderType | None = None
    target_price: Decimal | None = Field(default=None, ge=Decimal(0))
    stop_loss_price: Decimal | None = Field(default=None, ge=Decimal(0))
    trailing_jump: Decimal | None = Field(default=None, ge=Decimal(0))


class SmartRule(BaseModel):
    """Work the price from the middle of the gap to the other side instead of paying the whole gap at once."""

    patience_s: float = Field(default=20.0, gt=0, le=30)
    max_worse_pct: float = Field(default=2.0, gt=0, le=10)  # a new trade is given up beyond this


class BatchOrderRequest(BaseModel):
    idempotency_key: UUID | None = None
    strategy_id: UUID | None = None
    parent_order_id: UUID | None = None
    trading_mode: TradingMode = "SIMULATOR"
    action: OrderLifecycleAction = "OPEN_LEGS"
    product_type: ProductType | None = None
    order_type: BrokerOrderType | None = None
    limit_buffer_ticks: int | None = Field(default=None, ge=0, le=50)
    # At least this much of the price, in %, past the bid or ask. It fills at the best price there is either way.
    limit_buffer_pct: float | None = Field(default=None, ge=0, le=5)
    smart: SmartRule | None = None
    slice_if_frozen: bool = True
    as_of: datetime | None = None
    # Extra accounts that should also take this new trade. Exits go to every account that copied
    # the trade, whether or not it is listed.
    account_ids: list[str] = Field(default_factory=list, max_length=20)
    # The sold legs must be affordable too before anything is bought, by Dhan's figure or our highest one.
    all_or_nothing: bool = False
    legs: list[OrderLegInstruction] = Field(min_length=1)


class OrderFillSchema(BaseModel):
    order_id: UUID
    parent_order_id: UUID | None = None
    slice_index: int
    total_slices: int
    is_parent: bool = False
    contract_id: str
    side: OptionSide
    action: str
    lots: int
    quantity: int
    fill_price: Decimal  # average traded price once filled, otherwise the price asked for
    price_known: bool = True  # False while a real fill has no price from Dhan yet
    filled_qty: int = 0
    status: OrderStatus
    broker_order_id: str | None = None
    is_super_order: bool = False
    product_type: str | None = None
    oms_error: str | None = None
    slippage_pct: float | None = None  # above 0: lost, see services/slippage
    executed_at: datetime


class AccountCopySchema(BaseModel):
    """What one extra account did with a trade of the main account."""

    account_id: str
    name: str
    status: Literal["DONE", "WAITING", "SKIPPED", "PROBLEM"]
    lots: int = 0  # filled lots, all legs together
    message: str = ""


class ExecutionResultSchema(BaseModel):
    idempotency_key: UUID
    deduplicated: bool = False
    trading_mode: TradingMode
    action: OrderLifecycleAction
    realized_pnl_delta: Decimal = Decimal("0.00")
    fills: list[OrderFillSchema]
    complete: bool = True  # False when some legs were not sent, failed, or are still unconfirmed
    message: str | None = None
    accounts: list[AccountCopySchema] = Field(default_factory=list)


class OrderAuditLogSchema(BaseModel):
    id: UUID
    strategy_id: UUID | None = None
    idempotency_key: UUID
    parent_order_id: UUID | None = None
    slice_index: int
    total_slices: int
    trading_mode: str
    contract_id: str
    side: str
    action: str
    lots: int
    quantity: int
    limit_price: Decimal | None = None
    fill_price: Decimal | None = None
    filled_qty: int | None = None
    status: str
    broker_order_id: str | None = None
    is_super_order: bool = False
    oms_error: str | None = None
    executed_at: datetime
    created_at: datetime
    account_id: str | None = None  # empty for the main account
    account_name: str | None = None


OrderStep = Literal["OPENED", "ADJUSTED", "PART_CLOSED", "CLOSED"]
MoneyKind = Literal["real", "paper", "sandbox", "practice"]


class OrderLineSchema(BaseModel):
    """One order as a person sees it. An order sent in parts is one line."""

    id: str
    press: str  # orders sent together share it
    at: datetime  # when it was sent
    replayed_at: datetime | None = None  # the past moment it was filled at, in the Simulator
    money: MoneyKind
    group_id: str  # a saved strategy, or "intraday", "dhan" or "none"
    group_name: str
    step: OrderStep | None = None  # what it did to its strategy; empty when that is not known
    reason: str | None = None  # why an Intraday trade was closed
    contract_id: str
    side: str
    lots: int | None = None
    quantity: int
    filled: int
    price: Decimal | None = None  # average, of what was filled
    limit_price: Decimal | None = None
    status: str
    parts: int = 1
    broker_order_id: str | None = None
    problem: str | None = None
    account_name: str | None = None  # empty for the main account
    slippage_pct: float | None = None  # above 0: lost; empty where it was not recorded


class OrderTotalsSchema(BaseModel):
    money: MoneyKind
    orders: int = 0
    filled: int = 0
    not_filled: int = 0  # refused, cancelled or expired
    bought: Decimal = Decimal(0)  # rupees
    sold: Decimal = Decimal(0)
    slippage_pct: float | None = None


class OrderGroupSchema(BaseModel):
    id: str
    name: str
    open: bool = False
    earned: Decimal | None = None  # from what was closed, for a saved strategy
    orders: int
    slippage_pct: float | None = None


class OrderHistoryResponse(BaseModel):
    total: int  # with these filters, not only the ones sent back
    totals: list[OrderTotalsSchema]
    groups: list[OrderGroupSchema]  # what the other filters leave to choose from
    orders: list[OrderLineSchema]


class StrategyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    symbol: Symbol
    mode: Literal["builder", "simulator", "paper", "live"] = "builder"
    legs: list[StrategyLegSchema] = Field(default_factory=list)
    closed_legs: list[ClosedLegRecordSchema] = Field(default_factory=list)
    realized_pnl: Decimal = Decimal("0.00")
    metadata: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None


class StrategyUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    symbol: Symbol | None = None
    mode: Literal["builder", "simulator", "paper", "live"] | None = None
    legs: list[StrategyLegSchema] | None = None
    closed_legs: list[ClosedLegRecordSchema] | None = None
    realized_pnl: Decimal | None = None
    metadata: dict[str, Any] | None = None
    notes: str | None = None


class StrategyResponse(BaseModel):
    id: UUID
    name: str
    symbol: Symbol
    mode: str
    legs: list[StrategyLegSchema]
    closed_legs: list[ClosedLegRecordSchema]
    realized_pnl: Decimal
    metadata: dict[str, Any]
    notes: str | None = None
    created_at: datetime
    updated_at: datetime


class SettledLegEventSchema(BaseModel):
    leg_id: str
    contract_id: str
    symbol: Symbol
    expiry: date
    strike: float | None = None
    option_type: LegOptionType
    side: OptionSide
    lots_settled: int
    lot_size: int
    entry_price: float
    settlement_price: float
    realized_pnl: float
    settled_at: datetime
    order_id: UUID | None = None


# "mock_fallback" only appears with the generated test prices of MARKET_DATA_SOURCE=mock.
class AvailableDatesResponse(BaseModel):
    symbol: Symbol
    dates: list[date]
    expiry_dates: list[date]
    min_date: date | None = None
    max_date: date | None = None
    data_source: Literal["parquet", "mock_fallback", "none"]


class SimulatorJumpRequest(BaseModel):
    symbol: Symbol = "NIFTY"
    target_dt: datetime
    chain_expiry: date | None = None
    active_contracts: list[str] = Field(default_factory=list)
    open_legs: list[StrategyLegSchema] = Field(default_factory=list)


class SimulatorStepRequest(BaseModel):
    symbol: Symbol = "NIFTY"
    current_as_of: datetime
    step: SimulatorStepSize
    chain_expiry: date | None = None
    active_contracts: list[str] = Field(default_factory=list)
    open_legs: list[StrategyLegSchema] = Field(default_factory=list)
    dry_run: bool = False  # look ahead without writing settlement orders


class SimulatorStepResponse(BaseModel):
    symbol: Symbol
    previous_as_of: datetime
    new_as_of: datetime
    data_source: Literal["parquet", "mock_fallback", "none"] = "parquet"
    end_of_data: bool = False
    requires_download: bool = False
    requested_date: date | None = None
    min_available_date: date | None = None
    max_available_date: date | None = None
    chain: OptionChainSnapshotSchema
    leg_quotes: dict[str, LegQuoteSchema]
    settled_legs: list[SettledLegEventSchema] = Field(default_factory=list)
    realized_pnl_delta: Decimal = Decimal("0.00")


class WsSubscribeMessage(BaseModel):
    action: Literal["auth", "subscribe", "unsubscribe", "ping"]
    symbol: Symbol = "NIFTY"
    chain_expiry: date | None = None
    active_contracts: list[str] = Field(default_factory=list, max_length=250)
    token: str | None = None


class MinuteCandleSchema(BaseModel):
    """The one-minute candle that is still forming."""

    start: datetime
    open: float
    high: float
    low: float
    last: float
    whole: bool  # False when prices began to arrive during this minute, so `open` is only the first seen


class WsTickFrameSchema(BaseModel):
    type: Literal["tick", "pong", "error"]
    feed_status: FeedStatus = "DISCONNECTED"
    symbol: Symbol | None = None
    chain_expiry: date | None = None
    as_of: datetime | None = None
    spot: float | None = None
    futures_price: float | None = None
    forward_price: float | None = None
    india_vix: float | None = None
    atm_strike: float | None = None
    chain_deltas: list[OptionChainRowSchema] = Field(default_factory=list)
    leg_quotes: dict[str, LegQuoteSchema] = Field(default_factory=dict)
    candles: dict[str, MinuteCandleSchema] = Field(default_factory=dict)  # index and active contracts
    message: str | None = None


def _without_paste_marks(text: Any) -> Any:
    """Copying from a chat or a mail adds line breaks, invisible characters and quote marks."""
    if not isinstance(text, str):
        return text
    return re.sub(r"[\s\u200b-\u200f\u2060\ufeff\x00]", "", text).strip("\"'`\u201c\u201d\u2018\u2019")


def _plain(text: str) -> str:
    if not text.isascii():
        raise ValueError("has characters that are not part of a Dhan login. Copy it again from Dhan")
    return text


Pasted = Annotated[str, BeforeValidator(_without_paste_marks), AfterValidator(_plain)]


class DhanTokenSaveRequest(BaseModel):
    client_id: Pasted = Field(min_length=2, max_length=64)
    access_token: Pasted = Field(min_length=8)


class DhanQrStartRequest(BaseModel):
    """Empty to use the key saved before."""

    client_id: Pasted | None = Field(default=None, min_length=2, max_length=64)
    api_key: Pasted | None = Field(default=None, min_length=4, max_length=200)
    api_secret: Pasted | None = Field(default=None, min_length=4, max_length=200)


class DhanQrStartResponse(BaseModel):
    login_url: str
    expires_at: datetime


class DhanQrStatusResponse(BaseModel):
    key_saved: bool
    client_id_masked: str | None = None
    state: Literal["NONE", "WAITING", "DONE", "EXPIRED"]
    problem: str | None = None  # why the last code was refused


class DhanQrReturnRequest(BaseModel):
    account: str = Field(pattern=r"^[a-z0-9]{1,24}$")
    token_id: str = Field(pattern=r"^[A-Za-z0-9._~-]{8,400}$")


class DhanQrReturnResponse(BaseModel):
    connected: bool


class DhanTotpGenerateRequest(BaseModel):
    client_id: str = Field(min_length=2, max_length=64)
    pin: str = Field(min_length=4, max_length=12)
    totp: str = Field(min_length=6, max_length=8)


class DhanStatusResponse(BaseModel):
    connected: bool
    mode: FeedStatus
    client_id_masked: str | None = None
    account_name: str | None = None
    ucc: str | None = None
    expires_at: datetime | None = None
    seconds_remaining: int | None = None
    message: str | None = None
    trading_ready: bool = False  # token works for orders, funds and positions
    data_ready: bool = False  # token works and Dhan is serving market data


class RiskStateResponse(BaseModel):
    active_execution_mode: ExecutionMode = "PAPER_LIVE"
    daily_kill_switch_active: bool = False
    kill_switch_reason: str | None = None
    kill_switch_engaged_at: datetime | None = None
    daily_max_loss_inr: float = 25000.0
    max_lots_per_order: int = 50
    max_open_lots: int = 100
    max_daily_trades: int = 50
    product_type: ProductType = "MARGIN"
    limit_buffer_ticks: int = 2
    trades_today: int = 0
    net_mtm_inr: float = 0.0
    live_protection_armed: bool = False  # the loss limit is watching the real Dhan account
    breaker_error: str | None = None
    exit_incomplete: bool = False  # of the real account, never of Dhan's practice system
    exit_message: str | None = None


class RiskConfigUpdateRequest(BaseModel):
    daily_max_loss_inr: float | None = Field(default=None, gt=0.0)
    max_lots_per_order: int | None = Field(default=None, ge=1, le=1000)
    max_open_lots: int | None = Field(default=None, ge=1, le=5000)
    max_daily_trades: int | None = Field(default=None, ge=1, le=1000)
    product_type: ProductType | None = None
    limit_buffer_ticks: int | None = Field(default=None, ge=0, le=50)


class ExecutionModeSwitchRequest(BaseModel):
    mode: ExecutionMode
    confirmed: bool = False


class KillSwitchTriggerRequest(BaseModel):
    reason: str = Field(default="Manual Emergency Exit triggered by user", max_length=256)


class KillSwitchUnlockRequest(BaseModel):
    confirmation_text: str = Field(min_length=4, max_length=64)


class KillSwitchTriggerResponse(BaseModel):
    kill_switch_active: bool
    cancelled_orders: int
    exited_positions: int
    fallback_exits: int
    flat: bool = True  # True only when Dhan confirmed no open positions remain
    environments: list[str] = Field(default_factory=list)
    remaining_positions: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    triggered_at: datetime
    reason: str
    accounts: list[AccountCopySchema] = Field(default_factory=list)


class FundLimitResponse(BaseModel):
    available_balance: float
    utilized_amount: float = 0.0
    collateral_amount: float = 0.0
    environment: Literal["SANDBOX", "LIVE"] = "SANDBOX"
    source: str = "dhan_api"


class BrokerOrderRecordSchema(BaseModel):
    order_id: str
    correlation_id: str | None = None
    order_status: str
    transaction_type: str
    exchange_segment: str
    security_id: str
    contract_id: str | None = None
    trading_symbol: str | None = None
    product_type: str | None = None
    order_type: str | None = None
    quantity: int = 0
    filled_qty: int = 0
    price: float = 0.0
    average_traded_price: float = 0.0
    is_super_order: bool = False
    oms_error_description: str | None = None
    create_time: str | None = None


class BrokerPositionRecordSchema(BaseModel):
    trading_symbol: str
    exchange_segment: str
    security_id: str
    product_type: str
    net_qty: int
    buy_avg: float = 0.0
    sell_avg: float = 0.0
    realized_profit: float = 0.0
    unrealized_profit: float = 0.0
    multiplier: int = 1
    contract_id: str | None = None
    lot_size: int | None = None
    ltp: float | None = None


class ModifyBrokerOrderRequest(BaseModel):
    price: Decimal = Field(gt=Decimal(0))
    quantity: int | None = Field(default=None, ge=1)


class BrokerActionResponse(BaseModel):
    order_id: str
    order_status: str
    message: str | None = None
    accounts: list[AccountCopySchema] = Field(default_factory=list)


class BrokerReconcileResponse(BaseModel):
    environment: Literal["SANDBOX", "LIVE"]
    updated_orders: int
    orders: list[BrokerOrderRecordSchema]
    positions: list[BrokerPositionRecordSchema]


class EgressIpResponse(BaseModel):
    public_ip: str | None = None
    provider: str = "api.ipify.org"
    checked_at: datetime
    error: str | None = None


class ClientLogEventRequest(BaseModel):
    level: Literal["debug", "info", "warn", "error"] = "info"
    scope: str = Field(default="UI", max_length=32)
    message: str = Field(min_length=1, max_length=1000)
    meta: dict[str, Any] = Field(default_factory=dict)


class ClientLogEventResponse(BaseModel):
    accepted: bool = True


class AuthStatusResponse(BaseModel):
    auth_required: bool
    environment: Literal["development", "production"] = "development"


class AuthVerifyRequest(BaseModel):
    key: str = Field(min_length=1, max_length=256)


class AuthVerifyResponse(BaseModel):
    authenticated: bool


class HistoryIngestRequest(BaseModel):
    symbol: Symbol
    from_date: date
    to_date: date
    expiry_flag: Literal["WEEK", "MONTH", "ALL"] = "WEEK"


class HistoryIngestResponse(BaseModel):
    symbol: Symbol
    bars_written: int
    files_written: int
    iv_backfilled: int
    requests_made: int
    skipped_windows: int = 0
    available_dates: list[date]


class IngestJobStatusResponse(BaseModel):
    job_id: str | None = None
    status: Literal["idle", "running", "completed", "failed", "cancelled"] = "idle"
    symbol: Symbol = "NIFTY"
    expiry_flag: Literal["WEEK", "MONTH", "ALL"] = "WEEK"
    from_date: date | None = None
    to_date: date | None = None
    windows_done: int = 0
    windows_total: int = 0
    current_window: str | None = None
    bars_written: int = 0
    files_written: int = 0
    skipped_windows: int = 0
    error: str | None = None
    available_dates: list[date] = Field(default_factory=list)


_HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class BreakoutRule(BaseModel):
    """Enter when a price leaves the range it kept from the strategy's entry time until `range_until`."""

    # INDEX: the index decides and strikes are picked at the breakout.
    # PREMIUM: strikes are picked at the entry time and each leg waits for its own premium.
    watch: Literal["INDEX", "PREMIUM"] = "INDEX"
    range_until: str = Field(default="09:45", pattern=_HHMM)
    last_entry: str = Field(default="14:00", pattern=_HHMM)
    buffer_pct: float = Field(default=0.0, ge=0.0, le=20.0)  # how far beyond the range counts
    stop_at: Literal["NONE", "MIDDLE", "OTHER_SIDE"] = "NONE"
    target_x: float | None = Field(default=None, gt=0.0, le=20.0)  # INDEX only, in range heights
    max_trades: int = Field(default=1, ge=1, le=5)  # INDEX only, per day


class BacktestLegRule(BaseModel):
    option_type: Literal["CE", "PE"]
    side: OptionSide
    lots: int = Field(default=1, ge=1, le=500)
    strike_selection: Literal["ATM_OFFSET", "PREMIUM", "DELTA", "STRADDLE_WIDTH"] = "ATM_OFFSET"
    strike_offset: int = 0  # multiples of strike_step (e.g. +2 = ATM + 2*step)
    # Premium, abs delta, or how many ATM straddle premiums out of the money.
    target_value: float = 0.0
    stop_loss_pct: float | None = Field(default=None, gt=0.0, le=500.0)
    target_pct: float | None = Field(default=None, gt=0.0, le=500.0)
    trail_sl_pct: float | None = Field(default=None, gt=0.0, le=500.0)
    # Wait and trade: enter only once the premium has moved this far from its entry-time price.
    wait_trade_pct: float | None = Field(default=None, ge=-90.0, le=500.0)
    # After a stop: COST waits for the original entry price, ASAP enters at once on a new strike.
    reentry: Literal["NONE", "COST", "ASAP"] = "NONE"
    max_reentries: int = Field(default=1, ge=1, le=10)
    # With a breakout: which side this leg trades. For PREMIUM breakouts BOTH means the natural
    # side, above the range for a buyer and below it for a seller.
    when: Literal["BOTH", "UP", "DOWN"] = "BOTH"


class BacktestRunRequest(BaseModel):
    symbol: Symbol
    from_date: date
    to_date: date
    entry_time: str = "09:20"
    exit_time: str = "15:20"
    strategy_type: Literal["intraday", "btst", "positional"] = "intraday"
    weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    expiry_only: bool = False
    overall_sl_inr: float | None = Field(default=None, gt=0.0)
    overall_target_inr: float | None = Field(default=None, gt=0.0)
    include_charges: bool = False
    legs: list[BacktestLegRule] = Field(min_length=1)
    expiry_rule: Literal["CURRENT", "NEXT", "MONTHLY"] = "CURRENT"
    days_to_expiry: list[int] | None = None  # trading days left at entry, 0 = expiry day
    slippage_pct: float = Field(default=0.0, ge=0.0, le=10.0)  # adverse, on every entry and exit
    move_sl_to_cost: bool = False  # after one leg's stop is hit, the other stops move to entry
    lock_profit_trigger_inr: float | None = Field(default=None, gt=0.0)
    lock_profit_floor_inr: float = Field(default=0.0, ge=0.0)
    # For every further `step` of profit, raise the locked amount by `raise`.
    lock_profit_step_inr: float | None = Field(default=None, gt=0.0)
    lock_profit_raise_inr: float = Field(default=0.0, ge=0.0)
    breakout: BreakoutRule | None = None
    # India VIX at the previous day's close, so the filter never knows the future.
    vix_min: float | None = Field(default=None, ge=0.0, le=200.0)
    vix_max: float | None = Field(default=None, gt=0.0, le=200.0)
    # Size of the opening gap against the previous close, up or down, in percent.
    gap_min_pct: float | None = Field(default=None, ge=0.0, le=50.0)
    gap_max_pct: float | None = Field(default=None, ge=0.0, le=50.0)


class BacktestTradeRecord(BaseModel):
    trade_date: date
    expiry: date
    entry_time: str
    exit_time: str
    spot_entry: float
    spot_exit: float
    gross_pnl: float
    charges: float
    net_pnl: float
    exit_reason: str
    legs_summary: str
    exit_date: date | None = None
    old_price: bool = False  # paper trades: no price came at the exit, so the last one seen was used


class BacktestEquityPoint(BaseModel):
    trade_date: date
    daily_pnl: float
    cumulative_pnl: float
    drawdown: float


class BacktestRunResponse(BaseModel):
    symbol: Symbol
    from_date: date
    to_date: date
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    total_pnl: float
    avg_profit: float
    avg_loss: float
    expectancy: float
    max_drawdown: float
    max_win_streak: int
    max_loss_streak: int
    roi_pct: float
    estimated_capital: float
    equity_curve: list[BacktestEquityPoint]
    days_tested: int = 0
    skipped_days: dict[str, int] = Field(default_factory=dict)  # reason -> number of days
    filtered_days: int = 0  # left out by the VIX and gap filters
    worse_fills_pnl: float | None = None  # the same test with 1% more slippage on every fill
    warnings: list[str] = Field(default_factory=list)
    trades: list[BacktestTradeRecord]


VaryField = Literal[
    "entry_time", "exit_time", "range_until", "breakout_stop", "buffer_pct", "stop_loss_pct", "target_pct",
    "strike_shift", "days_to_expiry", "overall_sl_inr", "overall_target_inr", "vix_max", "slippage_pct",
]


class Variation(BaseModel):
    field: VaryField
    values: list[float | str | None] = Field(min_length=1, max_length=12)  # None = off


class CompareRequest(BaseModel):
    base: BacktestRunRequest
    vary: list[Variation] = Field(min_length=1, max_length=2)


class PeriodStats(BaseModel):
    trades: int
    net_pnl: float
    win_rate_pct: float
    max_drawdown: float


class CompareVariant(BaseModel):
    values: list[float | str | None]  # one for each field that was varied
    is_yours: bool  # the settings you started from
    earlier: PeriodStats
    later: PeriodStats  # dates not used to choose


class CompareResponse(BaseModel):
    fields: list[VaryField]
    later_from: date | None  # None when nothing traded
    variants: list[CompareVariant]
    best_earlier: int | None  # index into variants
    best_earlier_later_rank: int | None  # 1 = also the best on the later dates


class NamedRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    request: BacktestRunRequest


class TogetherRequest(BaseModel):
    strategies: list[NamedRequest] = Field(min_length=2, max_length=8)
    from_date: date
    to_date: date


class TogetherMember(BaseModel):
    name: str
    stats: PeriodStats
    estimated_capital: float


class TogetherResponse(BaseModel):
    members: list[TogetherMember]
    combined: PeriodStats  # counted by day: trades is the number of days with a result
    # How much the daily results move alike: 1 = the same, 0 = unrelated, -1 = opposite.
    likeness: list[list[float | None]]
    equity_curve: list[BacktestEquityPoint]


class RollingStraddlePoint(BaseModel):
    timestamp_ist: datetime
    spot: float
    atm_strike: float
    ce_ltp: float
    pe_ltp: float
    straddle_premium: float
    vwap: float


class RollingStraddleResponse(BaseModel):
    symbol: Symbol
    trade_date: date
    expiry: date | None = None
    data_source: Literal["parquet", "dhan_intraday", "none"]
    points: list[RollingStraddlePoint]


class OiProfilePoint(BaseModel):
    strike: float
    ce_oi: int
    pe_oi: int
    ce_oi_change: int
    pe_oi_change: int
    ce_iv: float
    pe_iv: float


class OiProfileResponse(BaseModel):
    symbol: Symbol
    expiry: date | None = None
    spot: float
    pcr: float
    max_pain: float
    total_call_oi: int
    total_put_oi: int
    points: list[OiProfilePoint]


class IntradayMtmRequest(BaseModel):
    symbol: Symbol
    trade_date: date
    legs: list[StrategyLegSchema] = Field(default_factory=list)
    realized_pnl: float = 0.0


class IntradayMtmPoint(BaseModel):
    timestamp_ist: datetime
    spot: float
    mtm_pnl: float


class IntradayMtmResponse(BaseModel):
    symbol: Symbol
    trade_date: date
    data_source: Literal["parquet", "none"]
    points: list[IntradayMtmPoint]


class CondorRule(BaseModel):
    """A weekly NIFTY iron condor: sell a call and a put far from the index, buy both further out."""

    days_before_expiry: int = Field(default=3, ge=1, le=6)  # trading days, entered near the close
    strike_distance: float = Field(default=1.5, ge=0.5, le=3.0)  # x the expected move to expiry
    wing_points: int = Field(default=200, ge=50, le=1000, multiple_of=50)
    # Enter only if implied minus recent actual volatility is at least this (points). None: always.
    min_iv_edge: float | None = Field(default=0.0, ge=-20.0, le=30.0)
    max_vix: float | None = Field(default=None, gt=0.0, le=100.0)
    # Close when the loss reaches this multiple of the credit received. None: no stop.
    stop_loss_x: float | None = Field(default=2.0, gt=0.0, le=20.0)
    target_pct: float | None = Field(default=None, gt=0.0, le=100.0)  # % of the credit kept
    lots: int = Field(default=1, ge=1, le=50)


class MonthlyEdgeSchema(BaseModel):
    month: date
    edge: float


class SellCheckSchema(BaseModel):
    """Are options paying enough to sell right now?"""

    as_of: datetime
    expiry: date
    trading_days_left: float
    spot: float
    vix: float | None
    implied_vol: float  # percent a year, from this expiry's own option prices
    realised_vol: float  # percent a year, from the last 20 daily closes
    edge: float  # implied minus realised, in points
    expected_move: float  # index points to expiry
    edge_percentile: float | None  # share of stored days with a smaller edge, 0-100
    source: Literal["live", "nse_close"]
    history: list[MonthlyEdgeSchema]


class CondorLegSchema(BaseModel):
    option_type: Literal["CE", "PE"]
    side: OptionSide
    strike: float
    entry_price: float
    exit_price: float | None = None


class CondorTradeSchema(BaseModel):
    expiry: date
    entry_date: date
    exit_date: date
    spot_entry: float
    spot_exit: float
    credit: float  # points received per share
    max_risk: float  # most this trade could lose, in rupees, before charges
    gross_pnl: float
    charges: float
    net_pnl: float
    exit_reason: str
    edge: float
    legs: list[CondorLegSchema]


class CondorStatsSchema(BaseModel):
    trades: int
    wins: int
    win_rate_pct: float
    net_pnl: float
    avg_win: float
    avg_loss: float
    worst_trade: float
    max_drawdown: float
    profit_factor: float | None


class CondorYearSchema(BaseModel):
    year: int
    trades: int
    net_pnl: float


class CondorVariantSchema(BaseModel):
    days_before_expiry: int
    strike_distance: float
    wing_points: int
    filtered: bool
    trades: int
    earlier_pnl: float
    last_year_pnl: float
    max_drawdown: float


class CondorTestRequest(BaseModel):
    rule: CondorRule = Field(default_factory=CondorRule)
    from_date: date | None = None
    to_date: date | None = None


class CondorTestResponse(BaseModel):
    from_date: date
    to_date: date
    last_year_from: date
    lot_size: int
    overall: CondorStatsSchema
    earlier: CondorStatsSchema  # everything before the last 12 months
    last_year: CondorStatsSchema
    without_filter: CondorStatsSchema
    worse_fills: CondorStatsSchema  # the same rule with three times the assumed slippage
    years: list[CondorYearSchema]
    variants: list[CondorVariantSchema]
    skipped: dict[str, int]
    trades: list[CondorTradeSchema]


class EodHistoryStatusSchema(BaseModel):
    first_day: date | None
    last_day: date | None
    days: int
    running: bool
    done_days: int
    total_days: int
    message: str


class PaperTradeSchema(BaseModel):
    id: UUID
    expiry: date
    status: Literal["OPEN", "CLOSED"]
    quantity: int
    credit: float
    edge: float
    legs: list[CondorLegSchema]
    spot_entry: float
    opened_at: datetime
    open_pnl: float | None
    marked_at: datetime | None
    closed_at: datetime | None
    exit_reason: str | None
    charges: float | None
    net_pnl: float | None
    tested_pnl: float | None  # the same week in the closing-price test, for comparison


class PaperLogSchema(BaseModel):
    at: datetime
    kind: Literal["ENTERED", "SKIPPED", "EXITED", "PROBLEM"]
    message: str


class PaperRuleSchema(BaseModel):
    id: UUID
    name: str
    rule: CondorRule
    active: bool
    created_at: datetime
    trading_days: int  # trading days completed since it started
    net_pnl: float
    trades: list[PaperTradeSchema]
    log: list[PaperLogSchema]


class PaperRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    rule: CondorRule = Field(default_factory=CondorRule)


class PaperRuleUpdate(BaseModel):
    active: bool


class StrategyRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    request: BacktestRunRequest
    paper: bool = False  # start paper trading right away


class StrategyRuleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    paper: bool | None = None


class StrategyRuleTradeSchema(BaseModel):
    opened_at: datetime
    closed_at: datetime
    record: BacktestTradeRecord


class StrategyRuleLogSchema(BaseModel):
    at: datetime
    kind: Literal["ENTERED", "SKIPPED", "EXITED", "PROBLEM", "INFO"]
    message: str


class StrategyRuleSchema(BaseModel):
    """A saved strategy, and how it has done on live prices without real orders."""

    id: UUID
    name: str
    request: BacktestRunRequest
    paper: bool
    paper_since: datetime | None
    trading_days: int  # completed since paper trading started
    net_pnl: float
    today: str  # what it is doing now, in words
    open_pnl: float | None
    open_legs: list[str]
    marked_at: datetime | None
    trades: list[StrategyRuleTradeSchema]
    log: list[StrategyRuleLogSchema]


class PaperCheckDay(BaseModel):
    day: date
    paper: float
    tested: float


class PaperCheckResponse(BaseModel):
    """Paper results next to the backtest of the same days, on recorded prices."""

    days: list[PaperCheckDay]
    paper_total: float
    tested_total: float
    days_without_prices: int


# ------------------------------------------------------------ journal and discipline

TradeBookName = Literal["LIVE", "PAPER"]


class DisciplineRules(BaseModel):
    """Limits on opening new trades. None or false means the rule is off."""

    enabled: bool = False
    include_paper: bool = False
    max_trades_per_day: int | None = Field(default=None, ge=1, le=100)
    max_losses_per_day: int | None = Field(default=None, ge=1, le=50)
    stop_after_loss_inr: float | None = Field(default=None, gt=0, le=100_000_000)
    pause_after_loss_min: int | None = Field(default=None, ge=1, le=375)
    no_bigger_after_loss: bool = False
    no_entry_before: str | None = Field(default=None, pattern=_HHMM)
    no_entry_after: str | None = Field(default=None, pattern=_HHMM)
    no_expiry_day: bool = False
    no_uncovered_sells: bool = False
    approval_over_lots: int | None = Field(default=None, ge=0, le=1000)  # live orders only


class DisciplineStateSchema(BaseModel):
    rules: DisciplineRules  # in force now
    from_tomorrow: DisciplineRules | None  # a loosened version waiting for the next day
    starts_on: date | None


class JournalLegSchema(BaseModel):
    contract_id: str
    option_type: LegOptionType
    strike: float | None
    expiry: date
    side: OptionSide
    quantity: int
    entry_price: float
    exit_price: float | None
    expired: bool


class JournalTradeSchema(BaseModel):
    symbol: str
    opened_at: datetime
    closed_at: datetime | None
    status: Literal["OPEN", "CLOSED", "UNKNOWN"]
    lots: float
    gross: float
    charges: float
    net: float
    habits: list[str]
    legs: list[JournalLegSchema]


class JournalSummarySchema(BaseModel):
    trades: int
    won: int
    gross: float
    charges: float
    net: float
    average_win: float | None
    average_loss: float | None
    worst_fall: float
    winners_held_min: int | None
    losers_held_min: int | None
    open_trades: int
    unknown_trades: int  # expired, but the index close that decides the result is not stored


class JournalGroupSchema(BaseModel):
    label: str
    trades: int
    won: int
    net: float
    average: float


class JournalHabitSchema(BaseModel):
    key: str
    title: str
    detail: str
    trades: int
    won: int
    net: float
    average: float
    other_average: float | None
    enough: bool
    rule: dict[str, bool | int | float | str]


class JournalDaySchema(BaseModel):
    day: date
    trades: int
    net: float


class RuleReplaySchema(BaseModel):
    trades: int
    blocked: int
    blocked_won: int
    net_as_traded: float
    net_with_rules: float
    enough: bool


class JournalNoteSchema(BaseModel):
    day: date
    note: str = Field(max_length=4000)


class JournalResponse(BaseModel):
    book: TradeBookName
    from_day: date
    to_day: date
    synced_from: date | None  # how far back Dhan's trades are stored
    synced_at: datetime | None
    ignored_trades: int  # shares and stock options, which this journal does not cover
    unreadable_trades: int = 0  # index trades Dhan sent without saying which contract
    summary: JournalSummarySchema
    habits: list[JournalHabitSchema]
    time_of_day: list[JournalGroupSchema]
    days: list[JournalDaySchema]
    trades: list[JournalTradeSchema]
    notes: list[JournalNoteSchema]


class TradeSyncRequest(BaseModel):
    days: int = Field(default=365, ge=1, le=1100)


class TradeSyncResponse(BaseModel):
    new_trades: int
    ignored_trades: int
    synced_from: date


# ------------------------------------------------------------------- crash drill


class CrashDrillRequest(BaseModel):
    spot: float = Field(gt=0)
    as_of: datetime
    legs: list[StrategyLegSchema] = Field(min_length=1, max_length=40)


class CrashDaySchema(BaseModel):
    day: date
    index_move_pct: float
    vix_from: float
    vix_to: float
    spot: float
    pnl: float


class CrashBucketSchema(BaseModel):
    from_pnl: float
    to_pnl: float
    days: int


class CrashDrillResponse(BaseModel):
    symbol: Symbol
    days: int
    first_day: date
    last_day: date
    losing_days: int
    typical_bad_day: float  # beaten by 19 days out of 20
    rare_bad_day: float  # beaten by 99 days out of 100
    loss_limit: float
    days_over_limit: int
    worst: list[CrashDaySchema]
    best: list[CrashDaySchema]
    crashes: list[CrashDaySchema]  # the biggest index falls and rises, whatever the position made
    buckets: list[CrashBucketSchema]


# ------------------------------------------------------------------------ alerts

AlertKind = Literal["ORDERS", "RISK", "CONNECTION", "PRICE", "PAPER", "DISCIPLINE", "SUMMARY"]


class AlertSchema(BaseModel):
    id: UUID
    at: datetime
    kind: AlertKind
    message: str
    delivery: Literal["PENDING", "SENT", "FAILED", "OFF"]


class AlertSettingsSchema(BaseModel):
    bot_name: str | None  # None until a bot is connected
    people: list[str]
    approver: str | None
    muted: list[AlertKind]
    paused: bool = False


class TelegramTokenRequest(BaseModel):
    token: str = Field(min_length=20, max_length=100, pattern=r"^\d+:[A-Za-z0-9_-]+$")


class AlertSettingsUpdate(BaseModel):
    muted: list[AlertKind] | None = None
    paused: bool | None = None
    approver: str | None = None  # a name from `people`


class ApprovalSchema(BaseModel):
    summary: str
    approver: str
    status: Literal["PENDING", "APPROVED", "REJECTED"]
    created_at: datetime


class FillGroupSchema(BaseModel):
    label: str
    fills: int
    real_points: float  # paid per unit against the middle of bid and ask
    assumed_points: float  # what the strategy tests assume
    real_cost: float
    assumed_cost: float


class FillQualityResponse(BaseModel):
    fills: int
    enough: bool
    overall: FillGroupSchema | None
    groups: list[FillGroupSchema]


class PriceAlertCreate(BaseModel):
    contract_ids: list[str] = Field(min_length=1, max_length=8)  # several = their combined price
    direction: Literal["ABOVE", "BELOW"]
    level: float = Field(gt=0)
    note: str = Field(default="", max_length=200)


class PriceAlertSchema(PriceAlertCreate):
    id: UUID
    created_at: datetime
    last_price: float | None
    triggered_at: datetime | None


class BrokerAccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    lot_multiplier: Decimal = Field(default=Decimal(1), gt=0, le=50, decimal_places=2)


class BrokerAccountUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    lot_multiplier: Decimal | None = Field(default=None, gt=0, le=50, decimal_places=2)
    copy_trades: bool | None = None
    live_orders: bool | None = None
    confirmed: bool = False  # needed to switch real orders on
    daily_max_loss_inr: float | None = Field(default=None, gt=0.0)
    max_lots_per_order: int | None = Field(default=None, ge=1, le=1000)
    max_open_lots: int | None = Field(default=None, ge=1, le=5000)


class BrokerAccountSchema(BaseModel):
    id: str
    name: str
    lot_multiplier: float
    copy_trades: bool
    live_orders: bool
    dhan: DhanStatusResponse
    daily_max_loss_inr: float
    max_lots_per_order: int
    max_open_lots: int
    stopped: bool
    stop_reason: str | None = None
    exit_incomplete: bool = False  # of the real account, never of Dhan's practice system
    exit_message: str | None = None
    loss_limit_on: bool = False  # this app has placed real orders here, so it watches the loss
    net_mtm_inr: float | None = None  # today, in the whole Dhan account
    warning: str | None = None
    last_copy: AccountCopySchema | None = None
    last_copy_at: datetime | None = None


class AccountPositionSchema(BaseModel):
    contract_id: str
    name: str
    lots: int  # negative when sold
    average_price: float | None = None  # empty until Dhan reports it
    ltp: float | None = None  # empty when there is no price
    pnl: float | None = None


class AccountPositionsSchema(BaseModel):
    account_id: str
    live: bool
    positions: list[AccountPositionSchema]
    open_pnl: float | None = None  # empty when a position has no price
    booked_today: float = 0.0
    note: str | None = None


class AccountActionResponse(BaseModel):
    accounts: list[AccountCopySchema]


IntradayTime = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
IntradayMode = Literal["PAPER_LIVE", "DHAN_LIVE"]
OptionPrice = Annotated[float, Field(gt=0, le=100_000)]


IntradayRuleKind = Literal["CLOSE_AT", "SET_LOSS", "SET_PROFIT", "DAY_LOSS", "DAY_PROFIT", "LAST_ENTRY", "MAX_TRADES"]


class IntradayRule(BaseModel):
    """One rule from the Rules tab. A set is what one press of UP, DOWN or SIDEWAYS opened."""

    id: str = Field(min_length=1, max_length=40)
    kind: IntradayRuleKind
    on: bool = True
    time: IntradayTime | None = None  # CLOSE_AT, LAST_ENTRY
    # EXPIRY: the day the option expires. NORMAL: every other day.
    days: Literal["ALL", "NORMAL", "EXPIRY", "MON", "TUE", "WED", "THU", "FRI"] = "ALL"
    value: float | None = Field(default=None, gt=0, le=1_000_000_000)
    unit: Literal["INR", "PCT"] = "INR"  # PCT: of the premium the set was opened for

    @model_validator(mode="after")
    def _complete(self) -> IntradayRule:
        if self.kind in ("CLOSE_AT", "LAST_ENTRY"):
            if self.time is None:
                raise ValueError("Enter a time for this rule.")
        elif self.value is None:
            raise ValueError("Enter an amount for this rule.")
        if self.kind == "MAX_TRADES" and self.value is not None and self.value != int(self.value):
            raise ValueError("The number of trades must be a whole number.")
        if self.unit == "PCT" and self.kind not in ("SET_LOSS", "SET_PROFIT"):
            raise ValueError("Only the loss or profit of one trade can be a percentage.")
        return self


def _usual_rules() -> list[IntradayRule]:
    return [
        IntradayRule(id="close-normal", kind="CLOSE_AT", time="15:25", days="NORMAL"),
        IntradayRule(id="close-expiry", kind="CLOSE_AT", time="14:25", days="EXPIRY"),
    ]


class IntradayRulesSchema(BaseModel):
    rules: list[IntradayRule] = Field(default_factory=_usual_rules, max_length=30)
    # Rules send exit orders by themselves, so for real money the user switches them on first.
    real: bool = False

    @model_validator(mode="after")
    def _known_apart(self) -> IntradayRulesSchema:
        if len({r.id for r in self.rules}) != len(self.rules):
            raise ValueError("Two rules have the same id.")
        return self


# What happens when a level of a strategy is reached. MANUAL: it is only shown. ASSISTED: the app asks, one click
# does it. AUTOMATIC: the app does it.
RunMode = Literal["MANUAL", "ASSISTED", "AUTOMATIC"]


class IntradayPlanLeg(BaseModel):
    """One option of a button's setup, told by its distance, so that it fits every day and every index."""

    id: str = Field(min_length=1, max_length=40)
    side: OptionSide
    kind: Literal["CE", "PE"]
    offset: int = Field(default=0, ge=-60, le=60)  # strikes above (+) or below (-) the one at the money
    lots: int = Field(default=1, ge=1, le=500)
    up: bool = False
    down: bool = False


class IntradayPlan(BaseModel):
    id: str = Field(min_length=1, max_length=40)  # of the saved strategy it came from, or a ready-made one
    name: str = Field(min_length=1, max_length=120)
    legs: list[IntradayPlanLeg] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def _known_apart(self) -> IntradayPlan:
        if len({leg.id for leg in self.legs}) != len(self.legs):
            raise ValueError("Two legs have the same id.")
        return self


class IntradayButtonsSchema(BaseModel):
    """What UP, DOWN and SIDEWAYS do."""

    active: str | None = None  # id of the plan in use
    plans: list[IntradayPlan] = Field(default_factory=list, max_length=40)
    mode: RunMode = "ASSISTED"  # of the next strategy that is started
    product_type: ProductType = "MARGIN"
    one_tap: bool = False  # real orders without the second tap
    # If the sold legs are refused after the bought ones filled, sell what was bought again.
    undo: bool = False


class IntradayStocksSchema(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=60)


class IntradaySetLeg(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    contract_id: str
    side: OptionSide
    lots: int = Field(ge=1)


class IntradayPress(BaseModel):
    """One of the big buttons. The server chooses the strikes at that moment."""

    id: UUID  # made by the screen, so the same press can never trade twice
    button: Literal["UP", "DOWN", "SIDEWAYS"]
    trading_mode: IntradayMode
    symbol: Symbol
    expiry: date
    boost: bool = False  # adds the opposite option at the money: a synthetic future
    match_premium: bool = True  # a sold option costs at least what the one that is running costs now
    atm_basis: Literal["spot", "fut", "synth"] = "spot"
    account_ids: list[str] = Field(default_factory=list, max_length=20)


class IntradayRunLeg(IntradayPlanLeg):
    extra: bool = False  # added by Boost, not part of the strategy


class IntradayRunChange(BaseModel):
    """Only what is sent is changed."""

    follows: bool | None = None
    mode: RunMode | None = None


class IntradayRunKey(BaseModel):
    """The strategy the page shows. It may not have opened anything yet."""

    trading_mode: IntradayMode
    symbol: Symbol
    expiry: date
    atm_basis: Literal["spot", "fut", "synth"] = "spot"
    account_ids: list[str] = Field(default_factory=list, max_length=20)


class IntradayModeChange(IntradayRunKey):
    mode: RunMode


class IntradayMarker(IntradayRunKey):
    """A marker on the slider. It belongs to one strategy and does what that strategy's mode says."""

    id: UUID
    run_id: UUID | None = None  # empty: the strategy the page shows
    kind: Literal["ENTRY", "TARGET", "STOP", "TRAIL"]
    button: Literal["UP", "DOWN"] | None = None  # of an entry
    unit: Literal["INDEX", "PCT"] = "INDEX"  # PCT: of the margin, a loss as a negative number
    level: float = Field(ge=-1000, le=1_000_000_000)
    boost: bool = False
    match_premium: bool = True

    @model_validator(mode="after")
    def _makes_sense(self) -> IntradayMarker:
        if (self.kind == "ENTRY") != (self.button is not None):
            raise ValueError("An entry needs UP or DOWN.")
        if self.kind == "ENTRY" and self.unit == "PCT":
            raise ValueError("An entry needs a level of the index or share.")
        if self.unit == "INDEX" and self.level <= 0:
            raise ValueError("Choose a level above zero.")
        return self


class IntradayMoveLeg(BaseModel):
    trade_id: UUID
    leg_id: str


class IntradayRunMove(BaseModel):
    """Make open options part of another strategy."""

    plan_id: str
    legs: list[IntradayMoveLeg] = Field(min_length=1, max_length=8)


class IntradayRunSchema(BaseModel):
    id: UUID
    plan_id: str
    name: str
    symbol: str
    expiry: date
    trading_mode: IntradayMode
    follows: bool
    mode: RunMode
    asks: bool  # AUTOMATIC, but with real money the app still asks (Admin window)
    legs: list[IntradayRunLeg]
    running: list[Literal["UP", "DOWN"]]
    open: bool
    closed: bool
    current: bool  # the one that is chosen in Configure
    pnl: float | None
    margin: float | None
    pnl_pct: float | None  # of the margin
    slippage_pct: float | None


class IntradaySetCreate(BaseModel):
    id: UUID  # made by the screen, so the same press can never open two sets
    name: Literal["UP", "DOWN", "SIDEWAYS"]
    trading_mode: IntradayMode
    product_type: ProductType = "MARGIN"
    legs: list[IntradaySetLeg] = Field(min_length=1, max_length=8)
    account_ids: list[str] = Field(default_factory=list, max_length=20)


class IntradayLevelCreate(BaseModel):
    """A level for one of the buttons. ALL is EXIT ALL; without a symbol it counts rupees."""

    id: UUID  # made by the screen, so the same level can never trade twice
    trading_mode: IntradayMode
    button: Literal["UP", "DOWN", "SIDEWAYS", "ALL"]
    kind: Literal["ENTRY", "TARGET", "STOP"]
    symbol: Symbol | None = None
    above: bool | None = None  # needed for the exits of SIDEWAYS and ALL, which can be on both sides
    level: float = Field(gt=0, le=1_000_000_000)  # a loss is entered as a positive number too
    trail: float | None = Field(default=None, gt=0, le=1_000_000_000)
    trades: bool  # at once, or only tell
    # What an entry trades: the button as it is set up then, with this expiry and these ticks.
    expiry: date | None = None
    boost: bool = False
    match_premium: bool = False
    atm_basis: Literal["spot", "fut", "synth"] = "spot"
    account_ids: list[str] = Field(default_factory=list, max_length=20)
    confirmed: bool = False  # the user agreed that a real trade may open by itself

    @model_validator(mode="after")
    def _makes_sense(self) -> IntradayLevelCreate:
        if self.kind == "ENTRY" and (self.button == "ALL" or self.symbol is None or self.expiry is None):
            raise ValueError("A level to enter needs a button, an index or stock, and an expiry.")
        if self.symbol is None and self.button != "ALL":
            raise ValueError("A level for a button needs an index or stock.")
        if self.symbol is not None and self.button in ("SIDEWAYS", "ALL"):
            if self.kind == "TARGET":
                raise ValueError("Choose a level above or below the price.")
            if self.kind == "STOP" and self.above is None:
                raise ValueError("Say whether the level is above or below the price.")
        return self


class IntradayLevelSchema(BaseModel):
    id: UUID
    day: date
    trading_mode: IntradayMode
    run_id: UUID | None = None
    button: Literal["UP", "DOWN", "SIDEWAYS", "ALL", "RUN"]
    kind: Literal["ENTRY", "TARGET", "STOP", "TRAIL"]
    symbol: str | None  # empty: rupees, or % of the margin if it belongs to a strategy
    above: bool
    first_level: float  # as it was set
    level: float  # after trailing
    trail: float | None
    passed: bool  # a target with a trail that was reached, and now runs
    trades: bool
    boost: bool
    match_premium: bool
    expiry: date | None
    # REACHED: told, nothing traded. OFF: no longer needed, or the day is over.
    # ASKING: reached, and the app waits for one click.
    status: Literal["WAITING", "ASKING", "BUSY", "CLOSING", "REACHED", "DONE", "FAILED", "OFF"]
    message: str | None
    acted_at: datetime | None


class IntradayExitRequest(BaseModel):
    trading_mode: IntradayMode
    set_id: UUID | None = None  # without a set or a strategy: everything that is open from this page
    run_id: UUID | None = None


class IntradayTradeCreate(BaseModel):
    id: UUID  # made by the screen, so the same request can never open two trades
    contract_id: str
    side: OptionSide
    lots: int = Field(ge=1)
    trading_mode: IntradayMode
    product_type: ProductType = "MARGIN"
    auto_exit: bool = False
    exit_time: IntradayTime | None = None  # empty: the time from the settings
    stop_price: OptionPrice | None = None
    target_price: OptionPrice | None = None
    trail_by: OptionPrice | None = None  # the stop follows the best price at this distance
    account_ids: list[str] = Field(default_factory=list, max_length=20)


class IntradayTradeUpdate(BaseModel):
    """Only what is sent is changed. A stop, target or trail sent as empty is taken away."""

    auto_exit: bool | None = None
    exit_time: IntradayTime | None = None  # empty: keep the trade's own time
    stop_price: OptionPrice | None = None
    target_price: OptionPrice | None = None
    trail_by: OptionPrice | None = None
    follows_rules: bool | None = None  # the loss and profit rules


class IntradayCloseRequest(BaseModel):
    lots: int | None = Field(default=None, ge=1)  # empty: everything
    out_of: int | None = Field(default=None, ge=1)  # the open lots on the screen, so a part is not closed twice


class IntradayAlert(BaseModel):
    """Its own stop or target was reached, and the app does not close it by itself."""

    text: str
    state: Literal["ASKING", "SEEN"]
    at: datetime


class IntradayWorking(BaseModel):
    """A smart order on its way."""

    side: OptionSide
    price: float
    step: int
    steps: int
    waiting: bool  # for a wide gap between the buying and selling price to close
    since: datetime


class IntradayWorkingAction(BaseModel):
    do: Literal["FILL", "CANCEL"]


class IntradayTradeSchema(BaseModel):
    id: UUID
    set_id: UUID | None = None
    set_name: str | None = None
    leg_id: str | None = None
    run_id: UUID | None = None
    alert: IntradayAlert | None = None
    working: IntradayWorking | None = None
    slippage_pct: float | None = None  # above 0: lost, see services/slippage
    follows_rules: bool = False
    contract_id: str
    name: str
    side: OptionSide
    lots: int
    open_lots: int
    trading_mode: IntradayMode
    product_type: ProductType
    auto_exit: bool
    exit_at: datetime
    # COPIES: closed in the main account, but still open in another one
    status: Literal["OPENING", "WAITING", "OPEN", "CLOSING", "COPIES", "CLOSED", "FAILED"]
    filled_lots: int = 0
    stop_price: float | None = None
    target_price: float | None = None
    trail_by: float | None = None
    entry_price: float | None = None
    exit_price: float | None = None
    last_price: float | None = None  # empty without a live price
    pnl: float | None = None  # before charges; empty when a price is not known
    exit_reason: str | None = None
    message: str | None = None
    opened_at: datetime
    closed_at: datetime | None = None
    accounts: list[AccountCopySchema] = Field(default_factory=list)


class IntradayOrdersSchema(BaseModel):
    """What a button did."""

    trades: list[IntradayTradeSchema]
    problem: str | None = None  # what did not go as asked


class IntradayStateSchema(BaseModel):
    rules: IntradayRulesSchema
    buttons: IntradayButtonsSchema
    stocks: list[str]  # the ones chosen for this page
    trades: list[IntradayTradeSchema]  # everything open, and what was closed today
    levels: list[IntradayLevelSchema]  # waiting, and what became of the ones of today
    runs: list[IntradayRunSchema]  # strategies that are running, were closed today, or are being prepared


# ---------------------------------------------------------------- Stocks

StockBuildUp = Literal["LONG_BUILDUP", "SHORT_BUILDUP", "SHORT_COVERING", "LONG_UNWINDING"]


class StockDaySchema(BaseModel):
    """NSE's closing figures of one stock on one day. None means that they do not tell."""

    trade_date: date
    spot: float
    change_pct: float | None
    volatility: float | None  # NSE's figure from daily price changes, per cent a year
    expiry: date | None  # of the option values below
    atm_strike: float | None
    atm_iv: float | None
    straddle: float | None
    future_price: float | None
    future_change_pct: float | None
    future_oi: int  # shares, all expiries together
    future_oi_change_pct: float | None
    build_up: StockBuildUp | None
    pcr: float | None
    call_oi: int
    put_oi: int
    option_lots: int
    traded_strikes: int
    position_limit_pct: float | None


class StockRowSchema(BaseModel):
    symbol: str
    name: str
    industry: str
    lot_size: int  # of the nearest expiry
    banned: bool  # on NSE's list for ban_day
    iv_rank: float | None  # 0 = lowest stored volatility, 100 = highest
    iv_percentile: float | None
    iv_days: int  # stored days that these two are measured against
    day: StockDaySchema | None


class StockSyncSchema(BaseModel):
    running: bool
    done_days: int
    total_days: int
    message: str
    problem: str  # why the newest data is missing, if it is
    nse_refuses: bool = False  # NSE turns this server away: Dhan's closing quotes are used


class StocksResponse(BaseModel):
    trade_date: date | None  # of the figures; None while nothing is stored
    ban_day: date | None
    stored_days: int
    sync: StockSyncSchema
    stocks: list[StockRowSchema]


class StockHistoryResponse(BaseModel):
    symbol: str
    name: str
    days: list[StockDaySchema]


class StockSyncRequest(BaseModel):
    days: int = Field(default=365, ge=1, le=900)  # calendar days back from today


# -------------------------------------------------------------- Screener

ScreenerField = Literal[
    "price", "change", "change_pct", "volume", "market_cap", "pe", "from_high_pct", "from_low_pct",
    "iv", "iv_rank", "oi_change_pct", "option_lots",
]


class ScreenerRowSchema(BaseModel):
    """One share with options. None means that the figure is not known."""

    symbol: str
    name: str
    sector: str
    indices: list[str]
    lot_size: int
    banned: bool
    price: float | None  # Dhan's last price
    change: float | None  # today, against the close before
    change_pct: float | None
    volume: int | None  # shares traded today
    market_cap: float | None  # crore rupees
    pe: float | None
    from_high_pct: float | None  # below the highest price of 52 weeks: 0 or less
    from_low_pct: float | None
    iv: float | None  # at the money, at the last stored close, like everything below
    iv_rank: float | None
    build_up: StockBuildUp | None
    oi_change_pct: float | None
    option_lots: int | None


class ScreenerResponse(BaseModel):
    rows: list[ScreenerRowSchema]
    priced_at: datetime | None  # when Dhan was asked
    traded_on: date | None  # the day of the prices; None when Dhan does not say, as on days without trading
    facts_date: date  # of the share counts and earnings behind market cap and P/E
    problem: str = ""  # why prices are missing


class ScreenerCondition(BaseModel):
    field: ScreenerField
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _a_range(self) -> ScreenerCondition:
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("The lowest value is above the highest.")
        return self


class SavedScreener(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    indices: list[str] = Field(default_factory=list, max_length=20)  # any of these; empty: all
    sectors: list[str] = Field(default_factory=list, max_length=60)
    build_ups: list[StockBuildUp] = Field(default_factory=list, max_length=4)
    conditions: list[ScreenerCondition] = Field(default_factory=list, max_length=20)
    sort: ScreenerField = "market_cap"
    descending: bool = True
    top: int | None = Field(default=None, ge=1, le=300)  # only the first so many


class SavedScreenersSchema(BaseModel):
    screeners: list[SavedScreener] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def _known_apart(self) -> SavedScreenersSchema:
        if len({s.id for s in self.screeners}) != len(self.screeners):
            raise ValueError("Two screeners have the same id.")
        return self
