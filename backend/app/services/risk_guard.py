"""Backend Pre-Trade Risk Engine, Real-Time 1s MTM Circuit Breaker & Emergency Kill Switch."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import IST, get_instrument_spec, to_ist, trading_ends
from app.core.config import get_settings
from app.core.contracts import contract_name, is_index, parse_contract_id, symbol_in_words
from app.core.money import indian
from app.core.network import create_dhan_httpx_client
from app.core.security import redact_secrets
from app.core.stocks import find_stock
from app.db.models import LiveOrderModel, RiskConfigModel
from app.providers.base import MarginProvider, MarketDataProvider
from app.providers.dhan_broker import (
    EXIT_ACTIONS,
    WORKING_STATUSES,
    DhanExecutionProvider,
    base_url_for_env,
    normalize_status,
)
from app.providers.virtual_broker import KillSwitchEngagedError, TradingModeMismatchError
from app.quant.payoff import PayoffLeg
from app.schemas.domain import (
    BatchOrderRequest,
    BrokerPositionRecordSchema,
    ExecutionMode,
    FundLimitResponse,
    KillSwitchTriggerResponse,
    ProductType,
    RiskConfigUpdateRequest,
    RiskStateResponse,
)
from app.services.dhan_auth import DhanTokenManager
from app.services.stock_rules import why_refused

logger = logging.getLogger(__name__)

_KILL_WATCH_S = 120.0  # keep checking this long that nothing filled after an emergency exit


class RiskLimitError(RuntimeError):
    """Raised when pre-trade risk limits or margin checks reject an order."""


class DisciplineCheck(Protocol):
    async def check(self, session: AsyncSession, req: BatchOrderRequest, live: bool) -> None: ...

_CLOSING_MAY_TAKE_S = 60.0


def is_market_hours_ist(now_ist: datetime | None = None) -> bool:
    from app.services.market_schedule import get_market_schedule

    dt = (now_ist or datetime.now(IST)).astimezone(IST)
    return get_market_schedule().is_market_open_at(dt)[0]


@dataclass(slots=True)
class _ExitSummary:
    cancelled: int = 0
    exited: int = 0
    fallback: int = 0
    flat: bool = True
    remaining: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _net_qty(pos: dict[str, Any]) -> int:
    return int(float(pos.get("netQty") or 0))


def _symbol_guess(trading_symbol: str) -> str | None:
    up = trading_symbol.upper()
    stock = find_stock(symbol_in_words(up) or "")
    if stock is not None:
        return stock.symbol
    return next((s for s in ("BANKNIFTY", "FINNIFTY", "NIFTY", "SENSEX") if up.startswith(s)), None)


def _expiry_of(pos: dict[str, Any]) -> date | None:
    try:
        expiry = date.fromisoformat(str(pos.get("drvExpiryDate") or "")[:10])
    except ValueError:
        return None
    return expiry if expiry.year >= 2000 else None


def _largest_order(pos: dict[str, Any]) -> int:
    """The most of this contract that the exchange takes at once, in whole lots."""
    symbol = _symbol_guess(str(pos.get("tradingSymbol") or ""))
    if symbol is None:
        return 600
    spec = get_instrument_spec(symbol, _expiry_of(pos))
    return max(1, spec.freeze_qty // spec.lot_size) * spec.lot_size


NOT_LOADED = "the saved settings could not be read yet. It is tried again every few seconds."


def _lot_size_guess(trading_symbol: str) -> int:
    symbol = _symbol_guess(trading_symbol)
    return get_instrument_spec(symbol).lot_size if symbol else 1


async def _safe_rollback(session: AsyncSession) -> None:
    with contextlib.suppress(SQLAlchemyError, OSError):
        async with asyncio.timeout(3.0):
            await session.rollback()


def _still_trades(pos: dict[str, Any]) -> bool:
    """False for a contract that has expired. Dhan may list it until the evening, but nobody can close it."""
    expiry = _expiry_of(pos)
    symbol = _symbol_guess(str(pos.get("tradingSymbol") or "")) or "NIFTY"
    return expiry is None or trading_ends(symbol, expiry) > datetime.now(IST)


_MODE_NAMES: dict[str, str] = {
    "SIMULATOR": "Simulator",
    "PAPER_LIVE": "Paper",
    "DHAN_SANDBOX": "Sandbox",
    "DHAN_LIVE": "Live",
}


class RiskGuardService:
    """Enforces pre-trade capital caps, live margin checks, 1s MTM breaker & Kill Switch."""

    def __init__(
        self,
        token_manager: DhanTokenManager,
        market_provider: MarketDataProvider,
        margin_provider: MarginProvider,
        http_client: httpx.AsyncClient | None = None,
        account_id: str | None = None,
    ) -> None:
        settings = get_settings()
        self.account_id = account_id  # None is the main account
        self._row_id = f"acct:{account_id}" if account_id else "global"
        self._tokens = token_manager
        self._market = market_provider
        self._margin = margin_provider
        self._http_client = http_client

        # Never auto-boot into DHAN_LIVE
        self.active_execution_mode: ExecutionMode = "PAPER_LIVE"
        self.daily_kill_switch_active: bool = settings.kill_switch_engaged
        self.kill_switch_reason: str | None = None
        self.kill_switch_engaged_at: datetime | None = None
        self.daily_max_loss_inr: float = settings.daily_max_loss_inr
        self.max_lots_per_order: int = settings.max_lots_per_order
        self.max_open_lots: int = settings.max_open_lots
        self.max_daily_trades: int = settings.max_daily_trades
        self.product_type: ProductType = "MARGIN"
        self.limit_buffer_ticks: int = 2
        self.last_net_mtm_inr: float = 0.0
        # Set once this app has a stake in the real account (live mode, or live orders placed).
        # Until then nothing here touches positions the user opened directly at Dhan.
        self.live_armed: bool = False
        self.breaker_error: str | None = None
        self.exit_incomplete: bool = False
        self.exit_env: Literal["SANDBOX", "LIVE"] = "LIVE"  # where the unfinished exit is
        self._exit_left: list[str] = []  # what was still open at the last try
        self.loaded = False  # the saved limits have been read
        self.db_wait_s: float = 3.0  # an emergency never waits longer for the database
        self.exit_wait_s: float = 6.0
        self.exit_poll_s: float = 1.0
        self.orders_in_flight: int = 0  # orders on their way to Dhan right now
        self._exit_epoch = 0  # goes up on unlock, so an exit still running knows it was called off
        self._watch_until = 0.0
        self._left_alone: dict[str, float] = {}  # orders already closing a position, and since when
        self.discipline: DisciplineCheck | None = None  # the trader's own rules
        self.on_stop: Callable[[str], None] | None = None  # told at once, before anything is closed
        self.on_kill: Callable[[KillSwitchTriggerResponse], None] | None = None  # told afterwards
        self._mode_lock = asyncio.Lock()
        self._kill_lock = asyncio.Lock()

    @property
    def exit_running(self) -> bool:
        return self._kill_lock.locked()

    @property
    def real_exit_unfinished(self) -> bool:
        return self.daily_kill_switch_active and self.exit_incomplete and self.exit_env == "LIVE"

    def exit_message(self, market_open: bool | None = None) -> str | None:
        """What the user should know about an unfinished exit of the real account."""
        if not self.real_exit_unfinished:
            return None
        pressed = ""
        if self.kill_switch_engaged_at is not None:
            at = to_ist(self.kill_switch_engaged_at)
            pressed = f" of {at.day} {at:%b}, {at.hour % 12 or 12}:{at:%M %p}"
        left = f"Still open: {', '.join(self._exit_left)}." if self._exit_left else "Some positions may still be open."
        if not self._tokens.client_id or not self._tokens.access_token or self._tokens.token_expired:
            now = "The app can't try again, because Dhan is not connected."
        elif not (is_market_hours_ist() if market_open is None else market_open):
            now = "The market is closed. The app tries to close them when it opens."
        else:
            now = "The app keeps trying."
        return f"The emergency exit{pressed} in your real Dhan account has not finished. {left} {now} Check the Dhan app now."

    async def load_or_init(self, session: AsyncSession) -> RiskConfigModel:
        row = await session.get(RiskConfigModel, self._row_id)
        if row is None:
            row = RiskConfigModel(
                id=self._row_id,
                active_execution_mode="PAPER_LIVE",
                daily_kill_switch_active=self.daily_kill_switch_active,
                daily_max_loss_inr=Decimal(f"{self.daily_max_loss_inr:.2f}"),
                max_lots_per_order=self.max_lots_per_order,
                max_open_lots=self.max_open_lots,
                max_daily_trades=self.max_daily_trades,
                product_type=self.product_type,
                limit_buffer_ticks=self.limit_buffer_ticks,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
        else:
            # Never auto-boot into DHAN_LIVE on restart
            if row.active_execution_mode == "DHAN_LIVE":
                row.active_execution_mode = "PAPER_LIVE"
                await session.commit()
            # Pressed, or the loss limit reached, before the saved state could be read: that still counts.
            meant = not self.loaded and self.kill_switch_engaged_at is not None and self.daily_kill_switch_active
            stop = (self.kill_switch_reason, self.kill_switch_engaged_at, self.exit_incomplete, self.exit_env)
            self.active_execution_mode = row.active_execution_mode  # type: ignore[assignment]
            self.daily_kill_switch_active = bool(row.daily_kill_switch_active)
            self.kill_switch_reason = row.kill_switch_reason
            self.kill_switch_engaged_at = row.kill_switch_engaged_at
            self.exit_incomplete = bool(row.daily_kill_switch_active and row.exit_incomplete)
            if self.exit_incomplete:
                # Saved by an earlier version without the account: only real orders make it the real one.
                real = row.exit_env == "LIVE" if row.exit_env else await self.refresh_live_armed(session)
                self.exit_env = "LIVE" if real else "SANDBOX"
            self.daily_max_loss_inr = float(row.daily_max_loss_inr)
            self.max_lots_per_order = int(row.max_lots_per_order)
            self.max_open_lots = int(row.max_open_lots)
            self.max_daily_trades = int(row.max_daily_trades)
            self.product_type = row.product_type  # type: ignore[assignment]
            self.limit_buffer_ticks = int(row.limit_buffer_ticks)
            self.loaded = True
            if meant:
                self.daily_kill_switch_active = True
                self.kill_switch_reason, self.kill_switch_engaged_at, self.exit_incomplete, self.exit_env = stop
                row = await self._sync_row(session)
        self.loaded = True
        return row

    async def _sync_row(self, session: AsyncSession, unfinished: bool | None = None) -> RiskConfigModel:
        if not self.loaded:  # never write the built-in limits over the user's own
            now = (
                self.active_execution_mode, self.daily_kill_switch_active, self.kill_switch_reason,
                self.kill_switch_engaged_at, self.exit_incomplete, self.exit_env,
            )
            await self.load_or_init(session)
            if now[2] == NOT_LOADED:  # that is over now, and nobody pressed anything
                self.active_execution_mode = now[0]
            else:
                (
                    self.active_execution_mode, self.daily_kill_switch_active, self.kill_switch_reason,
                    self.kill_switch_engaged_at, self.exit_incomplete, self.exit_env,
                ) = now
        row = await session.get(RiskConfigModel, self._row_id)
        if row is None:
            row = await self.load_or_init(session)
        row.active_execution_mode = self.active_execution_mode
        row.daily_kill_switch_active = self.daily_kill_switch_active
        row.kill_switch_reason = self.kill_switch_reason
        row.kill_switch_engaged_at = self.kill_switch_engaged_at
        row.exit_incomplete = self.exit_incomplete if unfinished is None else unfinished
        row.exit_env = self.exit_env if row.exit_incomplete else None
        row.daily_max_loss_inr = Decimal(f"{self.daily_max_loss_inr:.2f}")
        row.max_lots_per_order = self.max_lots_per_order
        row.max_open_lots = self.max_open_lots
        row.max_daily_trades = self.max_daily_trades
        row.product_type = self.product_type
        row.limit_buffer_ticks = self.limit_buffer_ticks
        await session.commit()
        return row

    async def refresh_live_armed(self, session: AsyncSession) -> bool:
        """True when the real Dhan account must be protected, whatever mode the screen shows."""
        if self.account_id is None and self.active_execution_mode == "DHAN_LIVE":
            self.live_armed = True
            return True
        stmt = (
            select(LiveOrderModel.id)
            .where(
                LiveOrderModel.account_id == self.account_id,
                LiveOrderModel.environment == "LIVE",
                LiveOrderModel.executed_at >= datetime.now(IST) - timedelta(days=45),
                LiveOrderModel.status != "REJECTED",
            )
            .limit(1)
        )
        self.live_armed = (await session.execute(stmt)).scalar_one_or_none() is not None
        return self.live_armed

    async def count_trades_today(
        self, session: AsyncSession, env: Literal["SANDBOX", "LIVE"] | None = None
    ) -> int:
        today_start_ist = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
        stmt = select(func.count(LiveOrderModel.id)).where(
            LiveOrderModel.account_id == self.account_id,
            LiveOrderModel.slice_index == 0,  # one row per order: a single order or a sliced parent
            LiveOrderModel.executed_at >= today_start_ist,
            LiveOrderModel.status != "REJECTED",
        )
        if env is not None:
            stmt = stmt.where(LiveOrderModel.environment == env)
        return int((await session.execute(stmt)).scalar_one() or 0)

    async def get_state(self, session: AsyncSession) -> RiskStateResponse:
        warning = self.breaker_error
        try:
            trades_today = await self.count_trades_today(session)
        except (SQLAlchemyError, OSError):
            # The warnings below matter most when things are broken, so still show them.
            await _safe_rollback(session)
            trades_today = 0
            warning = warning or "The database is not answering. New Dhan orders will fail."
        return RiskStateResponse(
            active_execution_mode=self.active_execution_mode,
            daily_kill_switch_active=self.daily_kill_switch_active,
            kill_switch_reason=self.kill_switch_reason,
            kill_switch_engaged_at=self.kill_switch_engaged_at,
            daily_max_loss_inr=self.daily_max_loss_inr,
            max_lots_per_order=self.max_lots_per_order,
            max_open_lots=self.max_open_lots,
            max_daily_trades=self.max_daily_trades,
            product_type=self.product_type,
            limit_buffer_ticks=self.limit_buffer_ticks,
            trades_today=trades_today,
            net_mtm_inr=round(self.last_net_mtm_inr, 2),
            live_protection_armed=self.live_armed or self.active_execution_mode == "DHAN_LIVE",
            breaker_error=warning,
            exit_incomplete=self.real_exit_unfinished,
            exit_message=self.exit_message(),
        )

    async def update_config(
        self, session: AsyncSession, patch: RiskConfigUpdateRequest
    ) -> RiskStateResponse:
        if not self.loaded:
            await self.load_or_init(session)
        if patch.daily_max_loss_inr is not None:
            self.daily_max_loss_inr = float(patch.daily_max_loss_inr)
        if patch.max_lots_per_order is not None:
            self.max_lots_per_order = int(patch.max_lots_per_order)
        if patch.max_open_lots is not None:
            self.max_open_lots = int(patch.max_open_lots)
        if patch.max_daily_trades is not None:
            self.max_daily_trades = int(patch.max_daily_trades)
        if patch.product_type is not None:
            self.product_type = patch.product_type
        if patch.limit_buffer_ticks is not None:
            self.limit_buffer_ticks = int(patch.limit_buffer_ticks)
        await self._sync_row(session)
        return await self.get_state(session)

    async def switch_execution_mode(
        self,
        session: AsyncSession,
        target_mode: ExecutionMode,
        confirmed: bool,
    ) -> RiskStateResponse:
        async with self._mode_lock:
            if target_mode == "DHAN_LIVE" and not confirmed:
                raise RiskLimitError(
                    "Switching to DHAN_LIVE real-money mode requires explicit user confirmation."
                )
            if target_mode in ("DHAN_SANDBOX", "DHAN_LIVE") and (
                not self._tokens.client_id
                or not self._tokens.access_token
                or self._tokens.token_expired
                or self._tokens.force_mock_override
            ):
                raise RiskLimitError(
                    f"Cannot switch to {target_mode}: connect a valid DhanHQ daily token first."
                )
            self.active_execution_mode = target_mode
            await self._sync_row(session)
            return await self.get_state(session)

    async def validate_paper_trade(self, req: BatchOrderRequest) -> None:
        """Enforce kill-switch and lot-size / order-lot caps on PAPER_LIVE orders."""
        if req.action in EXIT_ACTIONS:
            return  # closing a paper position is always allowed
        if self.daily_kill_switch_active:
            raise KillSwitchEngagedError(
                "New trades are stopped by the kill switch. Unlock it to trade again."
            )
        eval_dt = to_ist(req.as_of) if req.as_of is not None else datetime.now(IST)
        self._check_stock_rules(req, eval_dt)
        for leg in req.legs:
            parsed = parse_contract_id(leg.contract_id)
            spec = get_instrument_spec(parsed.symbol, parsed.expiry or eval_dt.date())
            if leg.lot_size is not None and leg.lot_size != spec.lot_size:
                raise RiskLimitError(
                    f"Invalid lot_size={leg.lot_size} for {contract_name(leg.contract_id)} (expected {spec.lot_size})."
                )
            if leg.lots > self.max_lots_per_order:
                raise RiskLimitError(
                    f"{contract_name(leg.contract_id)}: {leg.lots} lots is more than your limit of {self.max_lots_per_order} lots per order."
                )

    @staticmethod
    def _check_stock_rules(req: BatchOrderRequest, now: datetime) -> None:
        refusal = why_refused(((leg.contract_id, leg.product_type or req.product_type) for leg in req.legs), now)
        if refusal is not None:
            raise RiskLimitError(refusal)

    def arm(self, env: Literal["SANDBOX", "LIVE"]) -> None:
        if env == "LIVE":
            self.live_armed = True

    def check_entries_allowed(self, env: Literal["SANDBOX", "LIVE"]) -> None:
        if get_settings().kill_switch_engaged or self.daily_kill_switch_active:
            raise KillSwitchEngagedError(
                f"New trades are stopped ({self.kill_switch_reason or 'kill switch pressed'}). Unlock to trade again."
            )
        expected_mode: ExecutionMode = "DHAN_LIVE" if env == "LIVE" else "DHAN_SANDBOX"
        if self.active_execution_mode != expected_mode:
            raise TradingModeMismatchError(
                f"This needs {_MODE_NAMES[expected_mode]} mode, but the app is on "
                f"{_MODE_NAMES[self.active_execution_mode]}. Switch at the top of the page first."
            )

    async def validate_pre_trade(
        self,
        session: AsyncSession,
        req: BatchOrderRequest,
        env: Literal["SANDBOX", "LIVE"],
        fund_fetcher: Callable[[Literal["SANDBOX", "LIVE"]], Awaitable[FundLimitResponse]],
        position_fetcher: Callable[
            [Literal["SANDBOX", "LIVE"]], Awaitable[list[BrokerPositionRecordSchema]]
        ]
        | None = None,
    ) -> None:
        self.arm(env)
        if req.action in EXIT_ACTIONS:
            # Limits exist to stop risk being added. Real exits are checked against Dhan's own
            # positions by the broker, so they stay possible with the kill switch on.
            return
        self.check_entries_allowed(env)

        eval_dt = datetime.now(IST)
        self._check_stock_rules(req, eval_dt)
        total_order_lots = 0
        for leg in req.legs:
            pcid = parse_contract_id(leg.contract_id)
            spec = get_instrument_spec(pcid.symbol, pcid.expiry or eval_dt)
            if leg.lot_size is not None and leg.lot_size != spec.lot_size:
                raise RiskLimitError(
                    f"Invalid lot_size={leg.lot_size} for {contract_name(leg.contract_id)} (expected {spec.lot_size})."
                )
            if leg.lots > self.max_lots_per_order:
                raise RiskLimitError(
                    f"{contract_name(leg.contract_id)}: {leg.lots} lots is more than your limit of {self.max_lots_per_order} lots per order."
                )
            total_order_lots += leg.lots

        existing_open_lots = await self._open_lots(session, env, position_fetcher)
        if existing_open_lots + total_order_lots > self.max_open_lots:
            raise RiskLimitError(
                f"{existing_open_lots} lots are open and this adds {total_order_lots}: more than your limit of {self.max_open_lots} open lots."
            )

        trades_today = await self.count_trades_today(session, env=env)
        if trades_today >= self.max_daily_trades:
            raise RiskLimitError(
                f"You have placed {trades_today} trades today, and your limit is {self.max_daily_trades}."
            )

        # Verify available Dhan balance before adding risk
        payoff_legs: list[PayoffLeg] = []
        quotes = await self._market.get_contract_quotes(
            [leg.contract_id for leg in req.legs], as_of=eval_dt
        )
        chain_by_sym: dict[str, Any] = {}
        ref_spot = 0.0
        for leg in req.legs:
            pcid = parse_contract_id(leg.contract_id)
            if pcid.kind == "SPOT":
                raise ValueError(f"SPOT contract cannot be traded: {leg.contract_id}")
            if pcid.symbol not in chain_by_sym:
                ch, _ = await self._market.get_option_chain(pcid.symbol, as_of=eval_dt)
                chain_by_sym[pcid.symbol] = ch
            chain = chain_by_sym[pcid.symbol]
            if ref_spot <= 0 and chain.spot > 0:
                ref_spot = chain.spot
            spec = get_instrument_spec(pcid.symbol, pcid.expiry or eval_dt)
            q = quotes.get(leg.contract_id)
            if q is None and leg.limit_price is None:
                raise RiskLimitError(
                    f"No price is available for {contract_name(leg.contract_id)}, so the margin can't be "
                    "checked. Enter a limit price yourself, or wait until prices are back."
                )
            ltp = float(leg.limit_price) if leg.limit_price is not None else q.ltp
            iv = (q.iv / 100.0) if (q and q.iv > 0) else (0.14 if is_index(pcid.symbol) else 0.30)
            exch = pcid.exchange if pcid.exchange in ("NSE_FNO", "BSE_FNO") else spec.exchange
            payoff_legs.append(
                PayoffLeg(
                    leg_id=leg.leg_id,
                    symbol=pcid.symbol,
                    expiry=pcid.expiry or eval_dt.date(),
                    strike=pcid.strike,
                    option_type=pcid.kind,
                    side=leg.side,
                    lots=leg.lots,
                    lot_size=spec.lot_size,
                    entry_price=ltp,
                    entry_iv=iv,
                    forward_at_base=chain.forward_price or chain.spot or pcid.strike or ltp,
                    exchange=exch,  # type: ignore[arg-type]
                )
            )

        if ref_spot <= 0:
            # Prices are off but a limit price was typed. Dhan works out the margin itself; the level
            # only sizes our own stand-in for it, and the strike is close enough for that.
            ref_spot = payoff_legs[0].strike or payoff_legs[0].entry_price
        est_margin = await self._margin.estimate_margin(
            legs=payoff_legs, spot=ref_spot, as_of=eval_dt
        )
        try:
            funds = await fund_fetcher(env)
        except Exception as exc:
            if env == "SANDBOX":
                logger.warning("Sandbox fundlimit check skipped (%s)", exc)
                return
            raise
        # Bought legs are paid for before the sold ones bring anything in.
        premium = sum(p.entry_price * p.lots * p.lot_size for p in payoff_legs if p.side == "BUY")
        needed = max(est_margin.total_margin, premium)
        if req.all_or_nothing and est_margin.margin_source != "dhan_span_api":
            needed = max(needed, est_margin.total_margin + est_margin.hedge_benefit)  # no relief on our word alone
        if funds.available_balance < needed:
            if env == "SANDBOX" and funds.available_balance <= 0:
                logger.warning("Sandbox returned ₹0 balance; skipping strict margin block.")
                return
            raise RiskLimitError(
                f"Insufficient margin: ₹{indian(funds.available_balance)} is available at Dhan, "
                f"and this needs about ₹{indian(needed)}"
                f"{'' if est_margin.margin_source == 'dhan_span_api' else ' (our estimate)'}. Nothing was sent."
            )
        # Last, so that a second person is only asked about an order that can go out.
        if env == "LIVE" and self.discipline is not None:
            await self.discipline.check(session, req, live=True)

    async def _open_lots(
        self,
        session: AsyncSession,
        env: Literal["SANDBOX", "LIVE"],
        position_fetcher: Callable[
            [Literal["SANDBOX", "LIVE"]], Awaitable[list[BrokerPositionRecordSchema]]
        ]
        | None,
    ) -> int:
        """Lots open right now, from Dhan's positions (which include carried-forward trades)."""
        if env == "LIVE" and position_fetcher is not None:
            total = 0.0
            for pos in await position_fetcher(env):
                if pos.net_qty and pos.exchange_segment in ("NSE_FNO", "BSE_FNO"):
                    total += abs(pos.net_qty) / (pos.lot_size or _lot_size_guess(pos.trading_symbol))
            return math.ceil(total)
        start = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
        stmt = select(LiveOrderModel).where(
            LiveOrderModel.account_id == self.account_id,
            LiveOrderModel.environment == env,
            or_(LiveOrderModel.slice_index >= 1, LiveOrderModel.total_slices == 1),
            LiveOrderModel.executed_at >= start,
            LiveOrderModel.filled_qty > 0,
        )
        net: dict[str, float] = {}
        for row in (await session.execute(stmt)).scalars().all():
            lots = row.filled_qty / max(1, row.quantity) * row.lots
            net[row.contract_id] = net.get(row.contract_id, 0.0) + (
                lots if row.side == "BUY" else -lots
            )
        return math.ceil(sum(abs(v) for v in net.values()))

    async def _http_req(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if self._http_client is not None:
            return await self._http_client.request(method, url, headers=headers, json=json_body)
        async with create_dhan_httpx_client(orders=True, timeout=15.0) as client:
            return await client.request(method, url, headers=headers, json=json_body)

    async def trigger_kill_switch(
        self,
        session: AsyncSession,
        reason: str = "Manual Emergency Exit triggered by user",
        env: Literal["SANDBOX", "LIVE"] | None = None,
        first_at: datetime | None = None,
    ) -> KillSwitchTriggerResponse:
        """Block new orders, then cancel and close everything until Dhan confirms it is flat.

        A retry passes when the switch was first pressed as `first_at`.
        """
        now_utc = first_at or datetime.now(UTC)
        self.daily_kill_switch_active = True  # blocks new orders from this instant
        self.kill_switch_reason = reason
        self.kill_switch_engaged_at = now_utc
        self._watch_until = time.monotonic() + _KILL_WATCH_S
        epoch = self._exit_epoch
        if first_at is None and self.on_stop is not None:
            self.on_stop(reason)

        errors: list[str] = []
        try:
            async with asyncio.timeout(self.db_wait_s):
                await self.refresh_live_armed(session)
        except (SQLAlchemyError, OSError) as exc:
            # Can't tell whether live orders exist. In an emergency, assume they do.
            await _safe_rollback(session)
            self.live_armed = True
            errors.append(f"Order history unavailable ({exc.__class__.__name__}).")

        envs: list[Literal["SANDBOX", "LIVE"]] = []
        if env is not None:
            envs = [env]
        else:
            if self.live_armed or (self.exit_incomplete and self.exit_env == "LIVE"):
                envs.append("LIVE")
            if self.active_execution_mode == "DHAN_SANDBOX":
                envs.append("SANDBOX")

        summary = _ExitSummary()
        unfinished = envs[:1]  # the real account comes first
        if envs:
            self.exit_env = envs[0]
        if not envs:
            summary.flat = False  # unknown: the account was not looked at
            errors.append(
                "New orders are blocked. No live orders were placed from this app, so your Dhan "
                "account was not touched."
            )
        elif not self._tokens.client_id or not self._tokens.access_token:
            summary.flat = False
            errors.append(
                "No Dhan token loaded, so nothing could be closed at Dhan. Close open positions "
                "in the Dhan app now."
            )
        else:
            # A restart in the middle of this must carry on closing, so it is written down meanwhile.
            note = asyncio.create_task(self._sync_row(session, unfinished=True)) if first_at is None else None
            async with self._kill_lock:
                unfinished = []
                for item in envs:
                    summary.flat = True
                    await self._flatten(item, summary, epoch, again=first_at is not None)
                    if not summary.flat:
                        unfinished.append(item)
                summary.flat = not unfinished
            if note is not None:
                await asyncio.wait({note}, timeout=self.db_wait_s)
                if not note.done():
                    note.cancel()
                with contextlib.suppress(asyncio.CancelledError, SQLAlchemyError, OSError):
                    await note
        errors += summary.errors
        if self._exit_epoch == epoch:  # otherwise the user unlocked while this was running
            self.exit_incomplete = bool(unfinished)
            self.exit_env = unfinished[0] if unfinished else self.exit_env
            self._exit_left = summary.remaining

        try:  # money first, bookkeeping second
            async with asyncio.timeout(self.db_wait_s):
                await self._sync_row(session)
        except (SQLAlchemyError, OSError) as exc:
            await _safe_rollback(session)
            errors.append(
                f"Kill switch is on, but could not be saved ({exc.__class__.__name__}). "
                "It would be lost if the server restarts."
            )
        response = KillSwitchTriggerResponse(
            kill_switch_active=True,
            cancelled_orders=summary.cancelled,
            exited_positions=summary.exited,
            fallback_exits=summary.fallback,
            flat=summary.flat,
            environments=list(envs),
            remaining_positions=summary.remaining,
            errors=errors,
            triggered_at=now_utc,
            reason=reason,
        )
        if self.on_kill is not None:
            self.on_kill(response)
        return response

    def _headers(self) -> dict[str, str]:
        return {
            "access-token": self._tokens.access_token or "",
            "client-id": self._tokens.client_id or "",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _list(self, url: str) -> list[dict[str, Any]]:
        resp = await self._http_req("GET", url, self._headers())
        if resp.status_code >= 400:
            raise ValueError(f"HTTP {resp.status_code}")
        data = resp.json()
        items = data if isinstance(data, list) else data.get("data", [])
        return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []

    async def _flatten(
        self, env: Literal["SANDBOX", "LIVE"], out: _ExitSummary, epoch: int, again: bool = False
    ) -> None:
        """`again`: an earlier try did not get flat. The user may be closing it in the Dhan app by now."""
        base = base_url_for_env(env)
        # An order already on its way to Dhan would otherwise fill after everything was closed.
        deadline = time.monotonic() + self.exit_wait_s
        while self.orders_in_flight > 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        closing = await self._closing_orders(base) if again else set()
        await self._cancel_everything(env, base, out, closing)

        before: list[dict[str, Any]] | None = None
        try:
            before = await self._open_positions(base)
        except (httpx.HTTPError, ValueError) as exc:
            out.errors.append(f"Could not read positions: {redact_secrets(str(exc))}")
        left = before
        if before and closing:
            # Dhan's exit-all would cancel those orders or close beside them.
            await self._exit_uncovered(base, out)
            left = await self._wait_until_flat(base)
        elif before != []:
            # Dhan closes everything itself; it answers before the exits have filled.
            try:
                resp = await self._http_req("DELETE", f"{base}/positions", self._headers())
                if resp.status_code >= 400:
                    out.errors.append(
                        f"Exit-all was refused: HTTP {resp.status_code} {redact_secrets(resp.text[:200])}"
                    )
            except httpx.HTTPError as exc:
                out.errors.append(
                    f"Exit-all error: {redact_secrets(str(exc)) or exc.__class__.__name__}"
                )
            left = await self._wait_until_flat(base)
            for _ in range(3):
                if left == [] or self._exit_epoch != epoch:
                    break
                sent = await self._exit_uncovered(base, out) if left else 0
                left = await self._wait_until_flat(base)
                if not sent and left is None:
                    break
        if left == [] and self._exit_epoch == epoch:
            left = await self._confirm_nothing_working(env, base, out)

        if left is None:
            out.flat = False
            out.errors.append("Could not confirm that everything is closed. Check the Dhan app now.")
        elif left:
            out.flat = False
            out.remaining += [
                f"{p.get('tradingSymbol') or p.get('securityId')} ({_net_qty(p)})" for p in left
            ]
            out.errors.append(
                f"{len(left)} position(s) are still open at Dhan. Close them in the Dhan app now."
            )
        if before is not None and left is not None:
            out.exited += max(0, len(before) - len(left))

    async def _confirm_nothing_working(
        self, env: Literal["SANDBOX", "LIVE"], base: str, out: _ExitSummary
    ) -> list[dict[str, Any]] | None:
        """Flat only counts if no order can still fill. Returns open positions, None if unsure."""
        deadline = time.monotonic() + self.exit_wait_s
        while True:
            try:
                working = await self._working_orders(env, base)
                if not working and self.orders_in_flight == 0:
                    return await self._open_positions(base)  # one may have filled just before
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Order check failed during exit: %s", redact_secrets(str(exc)))
                working = []
            if time.monotonic() >= deadline:
                if working:
                    out.errors.append(f"{len(working)} order(s) could not be cancelled.")
                return None
            for url in working:
                with contextlib.suppress(httpx.HTTPError):
                    resp = await self._http_req("DELETE", url, self._headers())
                    out.cancelled += resp.status_code < 400
            await asyncio.sleep(self.exit_poll_s)

    async def _working_orders(
        self, env: Literal["SANDBOX", "LIVE"], base: str, errors: list[str] | None = None
    ) -> list[str]:
        """Cancel URLs of every order that could still fill.

        With `errors`, a list that can't be read is noted there and the other is still returned.
        """
        targets: list[str] = []
        super_ids: set[str] = set()
        try:
            for item in await self._list(f"{base}/super/orders") if env == "LIVE" else []:
                super_ids.add(str(item.get("orderId")))
                targets += [
                    f"{base}/super/orders/{item.get('orderId')}/{leg}"
                    for leg in DhanExecutionProvider.super_legs_to_cancel(item)
                ]
        except (httpx.HTTPError, ValueError) as exc:
            if errors is None:
                raise
            errors.append(f"Could not list super orders: {redact_secrets(str(exc))}")
        try:
            for item in await self._list(f"{base}/orders"):
                oid = str(item.get("orderId") or "")
                if (
                    oid
                    and oid not in super_ids
                    and normalize_status(item.get("orderStatus")) in WORKING_STATUSES
                ):
                    targets.append(f"{base}/orders/{oid}")
        except (httpx.HTTPError, ValueError) as exc:
            if errors is None:
                raise
            errors.append(f"Could not list orders: {redact_secrets(str(exc))}")
        return targets

    async def _closing_orders(self, base: str) -> set[str]:
        """Cancel URLs of waiting orders that only make an open position smaller.

        Each gets a minute to fill. After that it is probably a price nobody pays.
        """
        try:
            orders = await self._list(f"{base}/orders")
            room = {str(p.get("securityId")): _net_qty(p) for p in await self._open_positions(base)}
        except (httpx.HTTPError, ValueError):
            return set()
        found = set()
        for order in orders:
            security_id = str(order.get("securityId"))
            way = 1 if order.get("transactionType") == "SELL" else -1
            size = int(float(order.get("quantity") or 0)) - int(float(order.get("filledQty") or 0))
            if normalize_status(order.get("orderStatus")) in WORKING_STATUSES and 0 < size <= way * room.get(security_id, 0):
                room[security_id] -= way * size
                found.add(f"{base}/orders/{order.get('orderId')}")
        now = time.monotonic()
        self._left_alone = {url: self._left_alone.get(url, now) for url in found}
        return {url for url, since in self._left_alone.items() if now - since < _CLOSING_MAY_TAKE_S}

    async def _cancel_everything(
        self, env: Literal["SANDBOX", "LIVE"], base: str, out: _ExitSummary, keep: set[str]
    ) -> None:
        for url in await self._working_orders(env, base, out.errors):
            if url in keep:
                continue
            try:
                resp = await self._http_req("DELETE", url, self._headers())
            except httpx.HTTPError as exc:
                out.errors.append(f"Cancel failed: {redact_secrets(str(exc))}")
                continue
            if resp.status_code < 400:
                out.cancelled += 1
            else:
                out.errors.append(f"Cancel {url.rsplit('orders/', 1)[-1]}: HTTP {resp.status_code}")

    async def _open_positions(self, base: str) -> list[dict[str, Any]]:
        return [
            p
            for p in await self._list(f"{base}/positions")
            if _net_qty(p) != 0 and _still_trades(p) and str(p.get("productType") or "").upper() != "CNC"
        ]

    async def _wait_until_flat(self, base: str) -> list[dict[str, Any]] | None:
        """Positions still open after waiting for exits to fill; None if Dhan can't be read."""
        deadline = time.monotonic() + self.exit_wait_s
        left: list[dict[str, Any]] | None = None
        while True:
            try:
                left = await self._open_positions(base)
                if not left:
                    return []
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Position check failed during exit: %s", redact_secrets(str(exc)))
            if time.monotonic() >= deadline:
                return left
            await asyncio.sleep(self.exit_poll_s)

    async def _exit_uncovered(self, base: str, out: _ExitSummary) -> int:
        """Send MARKET exits only for quantity that no working exit order already covers."""
        try:
            # Orders first: an exit that fills in between then shows as a smaller position.
            orders = await self._list(f"{base}/orders")
            positions = await self._open_positions(base)
        except (httpx.HTTPError, ValueError) as exc:
            # Sending blind could double the exit and open the opposite position.
            out.errors.append(f"Could not check pending exits: {redact_secrets(str(exc))}")
            return 0
        sent = 0
        # Buy back shorts before selling the hedges that protect them.
        for pos in sorted(positions, key=lambda p: _net_qty(p) > 0):
            net = _net_qty(pos)
            side = "SELL" if net > 0 else "BUY"
            security_id = str(pos.get("securityId") or "")
            covered = sum(
                int(float(o.get("quantity") or 0)) - int(float(o.get("filledQty") or 0))
                for o in orders
                if str(o.get("securityId")) == security_id
                and o.get("transactionType") == side
                and normalize_status(o.get("orderStatus")) in WORKING_STATUSES
            )
            left = abs(net) - covered
            max_slice = _largest_order(pos)
            while left > 0:
                qty = min(left, max_slice)
                left -= qty
                try:
                    resp = await self._http_req(
                        "POST",
                        f"{base}/orders",
                        self._headers(),
                        json_body={
                            "dhanClientId": self._tokens.client_id,
                            "transactionType": side,
                            "exchangeSegment": str(pos.get("exchangeSegment") or "NSE_FNO"),
                            "productType": str(pos.get("productType") or "MARGIN"),
                            "orderType": "MARKET",
                            "validity": "DAY",
                            "securityId": security_id,
                            "quantity": qty,
                            "price": 0.0,
                            "triggerPrice": 0.0,
                        },
                    )
                except httpx.HTTPError as exc:
                    out.errors.append(f"Exit of {security_id} failed: {redact_secrets(str(exc))}")
                    break
                if resp.status_code < 400:
                    sent += 1
                else:
                    out.errors.append(
                        f"Exit of {pos.get('tradingSymbol') or security_id} refused: "
                        f"HTTP {resp.status_code} {redact_secrets(resp.text[:150])}"
                    )
                    break
                await asyncio.sleep(0.11 if self._http_client is None else 0)
        out.fallback += sent
        return sent

    def note_open_after_kill(self, position_open: bool, env: Literal["SANDBOX", "LIVE"] = "LIVE") -> None:
        """Something filled right after an emergency exit finished: start closing again."""
        if (
            position_open
            and self.daily_kill_switch_active
            and time.monotonic() < self._watch_until
        ):
            self.exit_incomplete, self.exit_env, self._exit_left = True, env, []

    async def retry_incomplete_exit(self, session: AsyncSession) -> KillSwitchTriggerResponse | None:
        """Keep trying to get flat while the kill switch is on and positions remain."""
        if not (self.daily_kill_switch_active and self.exit_incomplete):
            return None
        return await self.trigger_kill_switch(
            session,
            reason=self.kill_switch_reason or "Kill switch",
            env=self.exit_env,
            first_at=self.kill_switch_engaged_at,
        )

    async def unlock_kill_switch(
        self, session: AsyncSession, confirmation_text: str
    ) -> RiskStateResponse:
        if confirmation_text.strip().upper() not in ("UNLOCK", "CONFIRM UNLOCK"):
            raise RiskLimitError(
                'Confirmation mismatch: type "UNLOCK" to disengage the Daily Kill Switch.'
            )
        self.daily_kill_switch_active = False
        self.kill_switch_reason = None
        self.kill_switch_engaged_at = None
        self.exit_incomplete = False
        self._exit_epoch += 1
        await self._sync_row(session)
        return await self.get_state(session)

    async def evaluate_mtm_and_enforce(
        self,
        session: AsyncSession,
        net_mtm_inr: float,
        env: Literal["SANDBOX", "LIVE"] | None = None,
    ) -> KillSwitchTriggerResponse | None:
        self.last_net_mtm_inr = net_mtm_inr
        if self.daily_kill_switch_active or self.daily_max_loss_inr <= 0:
            return None
        if net_mtm_inr <= -self.daily_max_loss_inr:
            reason = (
                f"Daily max loss breached: ₹{net_mtm_inr:,.2f} <= -₹{self.daily_max_loss_inr:,.2f}"
            )
            logger.critical("RISK BREAKER TRIGGERED: %s", reason)
            return await self.trigger_kill_switch(session=session, reason=reason, env=env)
        return None

