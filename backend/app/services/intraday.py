"""Trades from the Intraday page, and their exits: at a set time, a stop loss, a target or a trailing stop.

This is the one place where the clock or a price may close a real position. The rules it keeps:
- It opens a trade by itself only at a level where the user chose that (see intraday_levels), and closes only
  trades for which the user set such an exit.
- A trade is finished only when it is closed in the main account and in every account that copied it.
- One copy of the server works on a trade at a time, also while a new version is starting.
- It closes no more than the trade itself opened, checked against what Dhan says is held.
- An order that may still fill is cancelled and looked up before another one is sent. While Dhan
  can't say what became of an order, nothing more is sent and the user is told.
- An exit that was missed while the server was off is made up for on the same day only. Later it
  is up to the user, because they may have decided to keep the trade.
- Options opened with one press (a set) go out as one order, bought ones first. When they leave by
  themselves, the sold ones go first and what protects them stays until they are closed.
- The rules of the Rules tab close real trades only while the user has them switched on for real money.
- Prices are watched here, not at Dhan: without the server or a live price a stop does nothing, and
  the user is told when the price can't be seen.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import time as clock_time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.calendar import (
    IST,
    contract_close,
    get_instrument_spec,
    is_trading_day,
    options_close,
    trading_ends,
)
from app.core.contracts import contract_name, parse_contract_id
from app.core.money import indian
from app.core.stocks import listed_stocks
from app.db.models import (
    IntradayLevelModel,
    IntradayRunModel,
    IntradayTradeModel,
    VirtualOrderModel,
)
from app.providers.base import ExecutionProvider, MarginProvider, MarketDataProvider
from app.providers.dhan_broker import (
    FINAL_STATUSES,
    WORKING_STATUSES,
    DhanBrokerError,
    DhanExecutionProvider,
)
from app.quant.mock_chain import MockChainData
from app.quant.option_rows import chain_quotes
from app.schemas.domain import (
    AccountCopySchema,
    BatchOrderRequest,
    ExecutionResultSchema,
    IntradayAlert,
    IntradayButtonsSchema,
    IntradayExitRequest,
    IntradayOrdersSchema,
    IntradayPlanLeg,
    IntradayPress,
    IntradayRule,
    IntradayRulesSchema,
    IntradaySetCreate,
    IntradaySetLeg,
    IntradayStateSchema,
    IntradayStocksSchema,
    IntradayTradeCreate,
    IntradayTradeSchema,
    IntradayTradeUpdate,
    IntradayWorking,
    LegQuoteSchema,
    OrderLegInstruction,
    SmartRule,
)
from app.services.accounts import AccountHub, TradeOrders
from app.services.app_settings import read_setting, write_setting
from app.services.dhan_auth import DhanAuthError, DhanTokenManager
from app.services.intraday_base import IntradayError
from app.services.intraday_base import aware as _aware
from app.services.intraday_base import reason_of as _reason
from app.services.intraday_levels import CLOSED_ALL, LevelWatch, legs_text, set_id_of
from app.services.intraday_runs import FINISHED, Runs
from app.services.slippage import together
from app.services.smart_order import STEPS

logger = logging.getLogger(__name__)

_OLD_SETTINGS_KEY = "intraday_v1"  # from before there were rules
_RULES_KEY = "intraday_rules_v1"
_BUTTONS_KEY = "intraday_buttons_v1"
_STOCKS_KEY = "intraday_stocks_v1"
# One press should fill in a moving market too, but never at any price.
_ENTRY_ROOM_PCT = 2.0
_PATIENCE_S = 20.0  # a smart order is at the other side of the gap after 6 seconds, and given up or forced after these
HURRY_S = 3.0  # an exit at a stop
_LET_GO_S = 8.0  # for an order that is still being worked to be taken back
_REACHED_KEY = "intraday_reached_v1"  # the day limits that were reached, by mode
_OPEN = time(9, 15)
EARLIEST_EXIT = time(9, 20)
_USUAL_EXIT = time(15, 25)
# Dhan closes MIS positions itself at 15:25. Two exits at the same moment could both fill.
LATEST_MIS_EXIT = time(15, 20)
_DONE = ("CLOSED", "FAILED")
_SPOT_WITHIN = timedelta(seconds=15)  # a price that a level may act on
_WARN_BEFORE = timedelta(minutes=10)
_FILL_WITHIN = timedelta(minutes=1)  # an entry that has not filled by then is cancelled
_BLIND_AFTER = timedelta(minutes=1)  # without a live price, while a stop or target is set
_LEASE_MS = 90_000
_SETTLING = timedelta(seconds=30)  # a fresh fill can take a moment to show in Dhan's positions
_LOST_AFTER = timedelta(minutes=10)  # no order on record: the server stopped before sending it
_LOOK_EVERY = timedelta(seconds=30)
_ENTRY_POLL = timedelta(seconds=2)

_TROUBLE = (RuntimeError, ValueError, httpx.HTTPError, SQLAlchemyError, OSError)


class _Busy(IntradayError):
    """Another copy of the server is working on this trade."""


@dataclass(slots=True)
class _Orders:
    """What became of the orders sent under one or more keys."""

    sent: bool = False
    quantity: int = 0
    value: Decimal = Decimal(0)
    working: list[str] = field(default_factory=list)  # Dhan order ids that can still fill
    unsure: bool = False
    priced: bool = True
    error: str | None = None
    slips: list[tuple[float | None, float]] = field(default_factory=list)

    def add(self, result: ExecutionResultSchema | None, contract_id: str) -> None:
        if result is None:
            return
        for fill in result.fills:
            if fill.is_parent or fill.contract_id != contract_id:  # a set shares one order
                continue
            self.sent = True
            self.quantity += fill.filled_qty
            self.value += fill.fill_price * fill.filled_qty
            self.slips.append((fill.slippage_pct, float(fill.fill_price) * fill.filled_qty))
            self.priced = self.priced and (fill.price_known or not fill.filled_qty)
            self.error = fill.oms_error or self.error
            if fill.status in WORKING_STATUSES and fill.broker_order_id:
                self.working.append(fill.broker_order_id)
            elif fill.status not in FINAL_STATUSES:
                self.unsure = True

    @property
    def price(self) -> Decimal | None:
        if not self.quantity or not self.value or not self.priced:
            return None
        return (self.value / self.quantity).quantize(Decimal("0.01"))

    @property
    def unfinished(self) -> bool:
        return bool(self.working) or self.unsure


def _expiry(contract_id: str) -> date:
    contract = parse_contract_id(contract_id)
    if contract.kind not in ("CE", "PE") or contract.expiry is None:
        raise IntradayError("Choose a call or a put.")
    return contract.expiry


def _stops_trading(contract_id: str, day: date) -> time:
    return contract_close(_expiry(contract_id), day, parse_contract_id(contract_id).symbol)


def _tradeable(contract_id: str, now: datetime) -> bool:
    close = _stops_trading(contract_id, now.date())
    return is_trading_day(now.date()) and _OPEN <= now.time() < close


def _settled(contract_id: str, now: datetime) -> bool:
    return trading_ends(parse_contract_id(contract_id).symbol, _expiry(contract_id)) <= now


def _clock(text: str) -> time:
    return time.fromisoformat(text)


def _say(moment: time | datetime) -> str:
    return moment.strftime("%I:%M %p").lstrip("0")


def _open_quantity(trade: IntradayTradeModel) -> int:
    return max(0, trade.filled_quantity - trade.closed_quantity - trade.outside_quantity)


def _way(side: str) -> int:
    return 1 if side == "BUY" else -1


def _watches_price(trade: IntradayTradeModel) -> bool:
    return any(p is not None for p in (trade.stop_price, trade.target_price, trade.trail_by))


def _group(trade: IntradayTradeModel) -> UUID:
    """What belongs together: a sold option and what protects it."""
    return trade.run_id or trade.set_id or trade.id


def _tradeable_day(symbol: str, expiry: date, now: datetime) -> bool:
    return is_trading_day(now.date()) and _OPEN <= now.time() < contract_close(expiry, now.date(), symbol)


def _entry_key(trade: IntradayTradeModel) -> UUID:
    return trade.set_id or trade.id


_WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
_AMOUNT_RULES = ("SET_LOSS", "SET_PROFIT", "DAY_LOSS", "DAY_PROFIT")


def _on_that_day(rule: IntradayRule, day: date, expires: bool) -> bool:
    return rule.on and rule.days in ("ALL", "EXPIRY" if expires else "NORMAL", _WEEKDAYS[day.weekday()])


def _earliest(rules: IntradayRulesSchema, kind: str, day: date, expires: bool) -> time | None:
    found = [_clock(r.time) for r in rules.rules if r.kind == kind and r.time and _on_that_day(r, day, expires)]
    return min(found, default=None)


def _premium(trades: Iterable[IntradayTradeModel]) -> float:
    """What these were opened for: paid less received. With both nearly equal, everything together."""
    parts = [float(t.entry_price or 0) * t.filled_quantity * _way(t.side) for t in trades]
    net, gross = abs(sum(parts)), sum(abs(p) for p in parts)
    return net if net >= gross * 0.1 else gross


_Exits = tuple[object, ...]


def _exits_of(trade: IntradayTradeModel) -> _Exits:
    """What should close this trade by itself, to notice when the user changes it."""
    prices = (trade.stop_price, trade.target_price, trade.trail_by)
    return (
        trade.auto_exit,
        _aware(trade.exit_at),
        *(None if p is None else Decimal(p).quantize(Decimal("0.01")) for p in prices),
    )


class _ThenTell:
    """The main account's orders, with a sign as soon as they are placed."""

    def __init__(self, inner: ExecutionProvider, then: Callable[[], None]) -> None:
        self._inner, self._then = inner, then

    async def execute_orders(
        self, session: AsyncSession, req: BatchOrderRequest, idempotency_key: UUID
    ) -> ExecutionResultSchema:
        result = await self._inner.execute_orders(session, req, idempotency_key)
        self._then()
        return result


def _money(price: Decimal) -> str:
    return f"₹{price:,.2f}"


def _price(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value)).quantize(Decimal("0.01"))


def _check_prices(
    side: str, stop: Decimal | None, target: Decimal | None, trail: Decimal | None, now: Decimal | None
) -> None:
    """A stop or target on the wrong side would close the trade at once."""
    way = _way(side)
    below, above = ("below", "above") if way > 0 else ("above", "below")
    if stop is not None and now is not None and (now - stop) * way <= 0:
        raise IntradayError(f"The stop loss must be {below} the price now, {_money(now)}.")
    if target is not None and now is not None and (target - now) * way <= 0:
        raise IntradayError(f"The target must be {above} the price now, {_money(now)}.")
    if stop is not None and target is not None and (target - stop) * way <= 0:
        raise IntradayError(f"The stop loss must be {below} the target.")
    if trail is not None and way > 0 and now is not None and trail >= now:
        raise IntradayError(f"The trailing distance must be smaller than the price now, {_money(now)}.")


def _is_live(trade: IntradayTradeModel) -> bool:
    return trade.trading_mode == "DHAN_LIVE"


def _check_exit_time(clock: time, product: str, live: bool, close: time) -> None:
    """`close` is when the option stops trading that day. An exit needs a minute before it."""
    latest = (datetime.combine(date.min, close) - timedelta(minutes=1)).time()
    if not EARLIEST_EXIT <= clock <= latest:
        raise IntradayError(f"The exit time must be between {_say(EARLIEST_EXIT)} and {_say(latest)}.")
    if live and product == "INTRADAY" and clock > LATEST_MIS_EXIT:
        raise IntradayError(
            f"Dhan closes MIS trades itself at 3:25 PM, so the exit time can be {_say(LATEST_MIS_EXIT)} at the "
            "latest. For a later time, use NRML."
        )


class IntradayDesk:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        hub: AccountHub,
        execution: ExecutionProvider,
        broker: DhanExecutionProvider,
        market: MarketDataProvider,
        tokens: DhanTokenManager,
        tell: Callable[[str, str, str], None],
        clock: Callable[[], datetime] = lambda: datetime.now(IST),
        margin: MarginProvider | None = None,
    ) -> None:
        self.margin = margin
        self.hurry_s, self.patience_s = HURRY_S, _PATIENCE_S
        self.smart = True  # work the price of new trades and of exits that the user asked for
        self._sessions = sessions
        self._hub = hub
        self._execution = execution
        self._broker = broker
        self._market = market
        self._tokens = tokens
        self._tell = tell
        self._clock = clock
        self._opening = asyncio.Lock()  # one new trade at a time, so two can't share a contract
        self._being_placed: set[UUID] = set()
        self._locks: dict[UUID, asyncio.Lock] = {}
        self._leases: dict[UUID, int] = {}
        self._filled_at: dict[UUID, datetime] = {}
        self._entry_look: dict[UUID, datetime | None] = {}  # when to look again; None once it is final
        self._blind: dict[UUID, datetime] = {}  # since when there is no live price to watch
        self._looking: dict[UUID, asyncio.Task[None]] = {}
        self._entry_poll: dict[UUID, datetime] = {}
        self.watching_prices = False
        self._look_now = asyncio.Event()  # a stop was just set: don't sleep through its first seconds
        self._failures: dict[UUID, tuple[int, datetime]] = {}  # how often, and when to try again
        self._looked: dict[UUID, datetime] = {}
        self._stopped_at: datetime | None = None  # the kill switch closed things behind our back
        self.stopped_at: datetime | None = None  # the kill switch was used: levels set before it open nothing
        self.confirm_s = 1.0
        self.sessions, self.now, self.tell, self.order_out = sessions, clock, tell, self._order_out
        self.also_stream: set[str] = set()  # what the buttons would trade
        self.levels = LevelWatch(self)
        self.runs = Runs(self)

    # ------------------------------------------------------ One at a time

    async def _swap(self, trade_id: UUID, old: int | None, new: int) -> bool:
        """Change who works on the trade, only if nobody else did in between."""
        busy = IntradayTradeModel.busy_until
        free = busy < int(clock_time.time() * 1000) if old is None else busy == old
        async with self._sessions() as session:
            done = await session.execute(
                update(IntradayTradeModel).where(IntradayTradeModel.id == trade_id, free).values(busy_until=new)
            )
            await session.commit()
        return bool(done.rowcount)  # type: ignore[attr-defined]

    @staticmethod
    def _lease() -> int:
        return int(clock_time.time() * 1000) + _LEASE_MS

    async def _keep(self, trade_id: UUID) -> None:
        """Before an order: be sure the trade is still ours, and for long enough."""
        until = self._lease()
        if not await self._swap(trade_id, self._leases[trade_id], until):
            raise _Busy("Another copy of the server is working on this trade. Try again in a moment.")
        self._leases[trade_id] = until

    @contextlib.asynccontextmanager
    async def _hold(self, trade_id: UUID) -> AsyncIterator[tuple[AsyncSession, IntradayTradeModel]]:
        """Work on one trade alone, here and across copies of the server."""
        async with self._locks.setdefault(trade_id, asyncio.Lock()):
            until = self._lease()
            if not await self._swap(trade_id, None, until):
                async with self._sessions() as session:
                    await self._get(session, trade_id)
                raise _Busy("Another copy of the server is working on this trade. Try again in a moment.")
            self._leases[trade_id] = until
            try:
                async with self._sessions() as session:
                    yield session, await self._get(session, trade_id)
            finally:
                with contextlib.suppress(SQLAlchemyError, OSError):  # else it runs out by itself
                    await self._swap(trade_id, self._leases.pop(trade_id), 0)

    # ------------------------------------------------- Rules, buttons, stocks

    async def rules(self, session: AsyncSession) -> IntradayRulesSchema:
        saved = await read_setting(session, _RULES_KEY)
        if saved:
            return IntradayRulesSchema.model_validate(saved)
        rules = IntradayRulesSchema()
        old = await read_setting(session, _OLD_SETTINGS_KEY)
        for rule, name in zip(rules.rules, ("exit_time", "expiry_exit_time"), strict=True):
            rule.time = old.get(name) or rule.time
        for kind, name in (("SET_LOSS", "stop_pct"), ("SET_PROFIT", "target_pct")):
            if old.get(name):
                rules.rules.append(IntradayRule(id=name, kind=kind, value=old[name], unit="PCT"))  # type: ignore[arg-type]
        return rules

    async def save_rules(self, session: AsyncSession, new: IntradayRulesSchema) -> IntradayRulesSchema:
        """Loss and profit rules count at once. A trade that is already open keeps the time it was given."""
        today = self._clock().date()
        for rule in new.rules:
            if rule.kind == "CLOSE_AT" and rule.time is not None:
                close = contract_close(today, today) if rule.days == "EXPIRY" else options_close(today)
                _check_exit_time(_clock(rule.time), "MARGIN", False, close)
            elif rule.kind == "LAST_ENTRY" and rule.time is not None and not _OPEN < _clock(rule.time) <= options_close(today):
                raise IntradayError(f"The last time for new trades must be between {_say(_OPEN)} and {_say(options_close(today))}.")
        await write_setting(session, _RULES_KEY, new.model_dump())
        await session.commit()
        self._look_now.set()
        return new

    async def buttons(self, session: AsyncSession) -> IntradayButtonsSchema:
        return IntradayButtonsSchema.model_validate(await read_setting(session, _BUTTONS_KEY))

    async def save_buttons(self, session: AsyncSession, new: IntradayButtonsSchema) -> IntradayButtonsSchema:
        if new.active is not None and new.active not in {p.id for p in new.plans}:
            raise IntradayError("The chosen strategy is not in the list.")
        if new.active is not None and new.active != (await self.buttons(session)).active:
            # The buttons go on with the new one. What runs of the old one stays as it is, until it is ticked again.
            await session.execute(
                update(IntradayRunModel)
                .where(IntradayRunModel.closed_at.is_(None))
                .values(follows=IntradayRunModel.plan_id == new.active)
            )
        await write_setting(session, _BUTTONS_KEY, new.model_dump())
        await session.commit()
        return new

    async def stocks(self, session: AsyncSession) -> IntradayStocksSchema:
        saved = IntradayStocksSchema.model_validate(await read_setting(session, _STOCKS_KEY))
        listed = {s.symbol for s in listed_stocks()}
        return IntradayStocksSchema(symbols=[s for s in saved.symbols if s in listed])

    async def save_stocks(self, session: AsyncSession, new: IntradayStocksSchema) -> IntradayStocksSchema:
        listed = {s.symbol for s in listed_stocks()}
        if unknown := [s for s in new.symbols if s not in listed]:
            raise IntradayError(f"{unknown[0]} is not a stock with options.")
        new = IntradayStocksSchema(symbols=list(dict.fromkeys(new.symbols)))
        await write_setting(session, _STOCKS_KEY, new.model_dump())
        await session.commit()
        return new

    # --------------------------------------------------------------- Opening

    async def open(self, session: AsyncSession, req: IntradayTradeCreate) -> IntradayTradeSchema:
        """One option, with exits of its own."""
        known = await session.get(IntradayTradeModel, req.id)
        if known is not None:  # the same request again: report, never send again
            return (await self._show(session, [known]))[0]
        now = self._clock()
        expiry = _expiry(req.contract_id)
        if not _tradeable(req.contract_id, now):
            raise IntradayError("The market is closed for this option, so nothing was sent.")
        at = await self._exit_at(session, req, expiry, now)
        stop, target, trail = _price(req.stop_price), _price(req.target_price), _price(req.trail_by)
        if req.trading_mode == "DHAN_LIVE" and (req.auto_exit or stop or target or trail):
            until = at if req.auto_exit else datetime.combine(now.date(), _stops_trading(req.contract_id, now.date()), IST)
            self._check_logins(req.account_ids, until)
        async with self._opening:
            await self._check_free(session, req.contract_id, req.trading_mode)
            quotes = await self._live_quotes([req.contract_id], now)
            _check_prices(req.side, stop, target, trail, _price(quotes[req.contract_id]))
            trade = self._new(req.id, req.contract_id, req.side, req.lots, req, at, now, auto_exit=req.auto_exit)
            trade.stop_price, trade.target_price, trade.trail_by = stop, target, trail
            await self._place(session, [trade])
        return (await self._show(session, [trade]))[0]

    async def open_set(
        self, session: AsyncSession, req: IntradaySetCreate, run_id: UUID | None = None
    ) -> IntradayOrdersSchema:
        """Everything that UP, DOWN or SIDEWAYS stands for, as one order: bought options first."""
        if known := await self._of_set(session, req.id):
            return IntradayOrdersSchema(trades=await self._show(session, known))
        now, live = self._clock(), req.trading_mode == "DHAN_LIVE"
        contracts = [leg.contract_id for leg in req.legs]
        if len(set(contracts)) < len(contracts) or len({leg.id for leg in req.legs}) < len(contracts):
            raise IntradayError(
                "Two legs came out at the same strike, so nothing was sent. Move them further apart with Configure."
            )
        if len({parse_contract_id(c).symbol for c in contracts}) > 1:
            raise IntradayError("All legs must be in the same index or stock.")
        expiries = {c: _expiry(c) for c in contracts}
        if not all(_tradeable(c, now) for c in contracts):
            raise IntradayError("The market is closed for these options, so nothing was sent.")
        rules = await self.rules(session)
        follows = rules.real or not live  # real trades leave by themselves only if the user wants that
        await self._check_rules(session, rules, req.trading_mode, follows, min(expiries.values()) == now.date(), now)
        times: dict[str, tuple[bool, datetime]] = {}
        for contract_id, expiry in expiries.items():
            clock = _earliest(rules, "CLOSE_AT", now.date(), expiry == now.date())
            auto, close = follows and clock is not None, _stops_trading(contract_id, now.date())
            latest = (datetime.combine(date.min, close) - timedelta(minutes=1)).time()
            if live and req.product_type == "INTRADAY":
                latest = min(latest, LATEST_MIS_EXIT)
            at = datetime.combine(now.date(), min(clock or _USUAL_EXIT, latest), IST)
            if auto and at <= now + timedelta(minutes=1):
                raise IntradayError(
                    f"Your rules close this trade at {_say(at)}, which has passed or is less than a minute away. "
                    "Change that on the Rules tab, or choose a later expiry. Nothing was sent."
                )
            times[contract_id] = (auto, at)
        if live and follows:
            watched = any(r.on and r.kind in _AMOUNT_RULES for r in rules.rules)
            end = [datetime.combine(now.date(), _stops_trading(c, now.date()), IST) for c in contracts] if watched else []
            if until := [at for auto, at in times.values() if auto] + end:
                self._check_logins(req.account_ids, max(until))
        await self.levels.check_press(session, req, parse_contract_id(contracts[0]).symbol, run_id)
        async with self._opening:
            if known := await self._of_set(session, req.id):
                return IntradayOrdersSchema(trades=await self._show(session, known))
            for leg in req.legs:
                await self._check_free(session, leg.contract_id, req.trading_mode, leg.side if run_id else None)
            await self._live_quotes(contracts, now)
            trades = []
            for leg in sorted(req.legs, key=lambda leg: leg.side != "BUY"):
                auto, at = times[leg.contract_id]
                trade = self._new(uuid.uuid5(req.id, leg.id), leg.contract_id, leg.side, leg.lots, req, at, now, auto)
                trade.set_id, trade.set_name, trade.leg_id, trade.follows_rules = req.id, req.name, leg.id, follows
                trade.run_id = run_id
                trades.append(trade)
            said = await self._place(session, trades)
        problem = await self._half_done(session, trades, said)
        return IntradayOrdersSchema(trades=await self._show(session, trades), problem=problem)

    # ---------------------------------------------------------- For the levels

    def look_soon(self) -> None:
        self._look_now.set()

    def trading_stopped(self) -> None:
        self.stopped_at = self._clock()
        self._look_now.set()

    async def live_spot(self, symbol: str) -> float | None:
        return await self._market.live_spot(symbol, self._clock(), _SPOT_WITHIN)

    async def last_spot(self, symbol: str, expiry: date) -> float:
        """The newest known price, also after hours."""
        chain, _ = await self._market.get_option_chain(symbol, expiry)
        return chain.spot

    def check_login(self, account_ids: list[str], until: datetime) -> None:
        self._check_logins(account_ids, until)

    async def open_trades(self, session: AsyncSession) -> list[IntradayTradeModel]:
        rows = await session.scalars(select(IntradayTradeModel).where(IntradayTradeModel.status.not_in(_DONE)))
        return list(rows.all())

    def is_being_placed(self, trade_id: UUID) -> bool:
        return trade_id in self._being_placed

    def note(self, text: str) -> None:
        logger.info(text)

    def lot_size(self, contract_id: str) -> int:
        return get_instrument_spec(parse_contract_id(contract_id).symbol, _expiry(contract_id)).lot_size

    async def quotes(self, contracts: list[str]) -> dict[str, LegQuoteSchema]:
        """Live prices only."""
        found = await self._market.get_contract_quotes(contracts, as_of=self._clock()) if contracts else {}
        return {c: q for c, q in found.items() if q.is_live and q.ltp > 0}

    async def results(self, trades: list[IntradayTradeModel]) -> dict[UUID, float | None]:
        return await self._results(trades, self._clock())

    async def show_many(self, session: AsyncSession, trades: list[IntradayTradeModel]) -> list[IntradayTradeSchema]:
        return await self._show(session, trades)

    async def chain_now(self, symbol: str, expiry: date) -> MockChainData:
        """The prices of every strike, seen from where the index or share is at this moment."""
        now = self._clock()
        if not _tradeable_day(symbol, expiry, now):
            raise IntradayError("The market is closed for these options, so nothing was sent.")
        chain, spot = await asyncio.gather(self.live_chain(symbol, expiry), self.live_spot(symbol))
        if chain is None or not (spot or chain.spot):
            raise IntradayError("The live option prices are missing right now, so nothing was sent.")
        return replace(chain, spot=spot or chain.spot)

    async def last_chain(self, symbol: str, expiry: date) -> MockChainData:
        """While the market is closed: the last prices that are known."""
        chain, _ = await self._market.get_option_chain(symbol, expiry)
        if not chain.rows or chain.spot <= 0 or chain.expiry != expiry:
            raise IntradayError("There are no prices of this expiry yet")
        return chain

    async def quotes_or_last(self, contracts: list[str], chain: MockChainData | None) -> dict[str, LegQuoteSchema]:
        """Live prices, and while the market is closed the last ones."""
        if self.levels._is_open(self._clock()):
            return await self.quotes(contracts)
        return chain_quotes(chain, contracts, chain.as_of) if chain is not None else {}

    def book_of(self, contract_id: str) -> tuple[int, int] | None:
        return self._market.sizes(contract_id)

    async def _legs_of(self, session: AsyncSession, button: str) -> tuple[IntradayButtonsSchema, list[IntradayPlanLeg]]:
        buttons = await self.buttons(session)
        plan = next((p for p in buttons.plans if p.id == buttons.active), None)
        if plan is None:
            raise IntradayError("Press Configure first and choose the strategy that the buttons should trade.")
        legs = [leg for leg in plan.legs if button == "SIDEWAYS" or (leg.up if button == "UP" else leg.down)]
        if not legs:
            raise IntradayError(f"No legs are linked to {button}. Change that in Configure.")
        return buttons, legs

    async def can_open(self, session: AsyncSession, button: str, expiry: date, day: date) -> None:
        await self._legs_of(session, button)
        if expiry < day:
            raise IntradayError(f"This expiry is over by {day:%d %b}. Choose a later one.")

    async def live_chain(self, symbol: str, expiry: date) -> MockChainData | None:
        return await self._market.live_option_chain(symbol, expiry)

    def is_streamed(self, contract_ids: list[str]) -> bool:
        return self._market.is_streamed(contract_ids)

    @staticmethod
    def _press_of(level: IntradayLevelModel) -> IntradayPress:
        assert level.symbol is not None
        return IntradayPress(
            id=set_id_of(level.id),
            button=level.button,  # type: ignore[arg-type]
            trading_mode=level.trading_mode,  # type: ignore[arg-type]
            symbol=level.symbol,
            expiry=date.fromisoformat(level.setup["expiry"]),
            boost=level.setup["boost"],
            match_premium=level.setup["match_premium"],
            atm_basis=level.setup["atm_basis"],
            account_ids=level.setup["account_ids"],
        )

    async def legs_at(self, level: IntradayLevelModel, chain: MockChainData, spot: float) -> list[IntradaySetLeg]:
        """What the button would trade with the index or share at this price."""
        req = self._press_of(level)
        moves, rows = await self.runs.look_ahead(req, level.run_id)
        legs: list[IntradaySetLeg] = []
        for move in moves:
            legs += (await self.runs.strikes(rows, move, req, replace(chain, spot=spot)))[0]
        return legs

    async def open_by_level(self, level: IntradayLevelModel) -> str:
        """What a press of the button would open right now. Returns what to tell."""
        assert level.symbol is not None
        chain = await self.levels.chain(level, new=False)
        spot = await self.live_spot(level.symbol)
        if spot is None:
            raise IntradayError("The live price is missing.")
        await self.levels.stream(level, [leg.contract_id for leg in await self.legs_at(level, chain, spot)])
        async with self._sessions() as session:
            done = await self.runs.press(session, self._press_of(level), level.run_id)
        opened = [t for t in done.trades if t.exit_reason is None]
        if not opened and done.problem:
            raise IntradayError(done.problem)
        legs = [IntradaySetLeg(id=str(n), contract_id=t.contract_id, side=t.side, lots=t.lots) for n, t in enumerate(opened)]
        return f"{level.button} was traded: {legs_text(legs)}." + (f" {done.problem}" if done.problem else "")

    async def was_opened(self, level_id: UUID) -> bool:
        async with self._sessions() as session:
            return await self.runs.was_pressed(session, set_id_of(level_id))

    async def result_of(self, trades: list[IntradayTradeModel], now: datetime) -> float | None:
        """Profit or loss of these, with the parts of their baskets that are closed already. None if unknown."""
        every = {t.id: t for t in trades}
        async with self._sessions() as session:
            for set_id in {t.set_id for t in trades if t.set_id}:
                every |= {t.id: t for t in await self._of_set(session, set_id)}
        results = await self._results([t for t in every.values() if t.filled_quantity], now)
        parts = [r for r in results.values() if r is not None]
        return sum(parts) if parts and len(parts) == len(results) else None

    async def _of_set(self, session: AsyncSession, set_id: UUID) -> list[IntradayTradeModel]:
        rows = await session.scalars(select(IntradayTradeModel).where(IntradayTradeModel.set_id == set_id))
        return list(rows.all())

    async def _half_done(
        self, session: AsyncSession, trades: list[IntradayTradeModel], said: str | None
    ) -> str | None:
        """What to tell when not every leg is open. Takes the bought ones back if the user wants that."""
        if all(t.status in ("OPEN", "WAITING") and (t.status == "WAITING" or t.filled_quantity) for t in trades):
            return None if all(t.status == "OPEN" for t in trades) else "Some orders are still waiting to fill."
        bought = [t for t in trades if t.side == "BUY" and t.status not in _DONE]
        sold = [t for t in trades if t.side == "SELL"]
        refused = bool(sold) and all(t.status == "FAILED" and not t.filled_quantity for t in sold)
        why = said or next((t.message for t in trades if t.message), None) or "Not every option was filled."
        if not bought or not refused:
            return why
        names = ", ".join(contract_name(t.contract_id) for t in bought)
        if (await self.buttons(session)).undo:
            await self._order_out([t.id for t in bought], "Undone: the sold options were refused")
            return f"The sold options were not placed, so {names} is being sold again. {why}"
        return f"Only the bought options are open: {names}. Close them if you don't want them alone. {why}"

    async def _check_rules(
        self, session: AsyncSession, rules: IntradayRulesSchema, mode: str, follows: bool, expires: bool, now: datetime
    ) -> None:
        """Rules that hold back a new trade."""
        last = _earliest(rules, "LAST_ENTRY", now.date(), expires)
        if last is not None and now.time() >= last:
            raise IntradayError(f"Your rule allows no new trades after {_say(last)}. Nothing was sent.")
        limits = [int(r.value) for r in rules.rules if r.on and r.kind == "MAX_TRADES" and r.value]
        if limits:
            rows = await self._opened_today(session, mode, now)
            done = len({_entry_key(t) for t in rows if t.status != "FAILED"})
            if done >= min(limits):
                raise IntradayError(f"Your rule allows {min(limits)} trades a day, and you have made {done}. Nothing was sent.")
        if follows:
            reached = (await read_setting(session, _REACHED_KEY)).get(mode) or {}
            still_on = {r.id for r in rules.rules if r.on}
            if reached.get("day") == now.date().isoformat() and reached.get("rule") in still_on:
                raise IntradayError(
                    f"{reached['text']} today, so your rule allows no new trades until tomorrow. Nothing was sent."
                )

    async def _opened_today(self, session: AsyncSession, mode: str, now: datetime) -> list[IntradayTradeModel]:
        midnight = datetime.combine(now.date(), time(0), IST).astimezone(UTC)
        rows = await session.scalars(
            select(IntradayTradeModel).where(
                IntradayTradeModel.trading_mode == mode, IntradayTradeModel.opened_at >= midnight
            )
        )
        return list(rows.all())

    async def _live_quotes(self, contracts: list[str], now: datetime) -> dict[str, float]:
        quotes = await self._market.get_contract_quotes(contracts, as_of=now)
        prices = {c: q.ltp for c, q in quotes.items() if q.is_live and q.ltp > 0}
        if missing := [contract_name(c) for c in contracts if c not in prices]:
            raise IntradayError(f"There is no live price for {', '.join(missing)} right now, so nothing was sent.")
        return prices

    @staticmethod
    def _new(
        trade_id: UUID,
        contract_id: str,
        side: str,
        lots: int,
        req: IntradayTradeCreate | IntradaySetCreate,
        at: datetime,
        now: datetime,
        auto_exit: bool,
    ) -> IntradayTradeModel:
        return IntradayTradeModel(
            id=trade_id,
            contract_id=contract_id,
            side=side,
            lots=lots,
            lot_size=get_instrument_spec(parse_contract_id(contract_id).symbol, _expiry(contract_id)).lot_size,
            trading_mode=req.trading_mode,
            product_type=req.product_type,
            auto_exit=auto_exit,
            follows_rules=False,
            exit_at=at.astimezone(UTC),
            status="OPENING",
            exits=0,
            filled_quantity=0,
            closed_quantity=0,
            outside_quantity=0,
            copy_ids=list(dict.fromkeys(req.account_ids)),
            copies=[],
            busy_until=0,
            opened_at=now.astimezone(UTC),
        )

    async def _exit_at(
        self, session: AsyncSession, req: IntradayTradeCreate, expiry: date, now: datetime
    ) -> datetime:
        live = req.trading_mode == "DHAN_LIVE"
        if req.exit_time is not None:
            clock = _clock(req.exit_time)
            if req.auto_exit:
                _check_exit_time(clock, req.product_type, live, _stops_trading(req.contract_id, now.date()))
        else:
            clock = _earliest(await self.rules(session), "CLOSE_AT", now.date(), expiry == now.date()) or _USUAL_EXIT
            if live and req.product_type == "INTRADAY":
                clock = min(clock, LATEST_MIS_EXIT)
        at = datetime.combine(now.date(), clock, IST)
        if req.auto_exit and at <= now + timedelta(minutes=1):
            raise IntradayError(
                f"The timed exit is set to {_say(clock)}, which has passed or is less than a minute away. Choose a later "
                "time or switch it off."
            )
        return at

    def _check_logins(self, account_ids: list[str], until: datetime) -> None:
        """An exit that is promised now needs a login that still works then."""
        logins = [("Your", self._tokens)] + [
            (f"{a.name}'s", a.tokens) for i in account_ids if (a := self._hub.accounts.get(i)) and a.live_orders
        ]
        for whose, tokens in logins:
            ends = _aware(tokens.expires_at).astimezone(IST) if tokens.expires_at else None
            if ends is not None and ends <= until:
                raise IntradayError(
                    f"{whose} Dhan login ends at {_say(ends)}, before this trade would be closed. Renew the login "
                    "first. Nothing was sent."
                )

    async def _others_in(self, session: AsyncSession, contract_id: str, mode: str, but: UUID | None = None) -> list[IntradayTradeModel]:
        rows = await session.scalars(
            select(IntradayTradeModel).where(
                IntradayTradeModel.contract_id == contract_id,
                IntradayTradeModel.trading_mode == mode,
                IntradayTradeModel.status.not_in(_DONE),
            )
        )
        return [t for t in rows.all() if t.id != but]

    async def _check_free(self, session: AsyncSession, contract_id: str, mode: str, side: str | None = None) -> None:
        """Dhan keeps one position per contract. Two strategies may share it on the same side: their sum is compared."""
        name = contract_name(contract_id)
        taken = await self._others_in(session, contract_id, mode)
        if taken and side is None:
            raise IntradayError(f"You already have an open trade in {name}. Close it first.")
        if any(t.side != side for t in taken):
            raise IntradayError(
                f"{name} is already open the other way round. Dhan counts both as one and they would cancel each other "
                "out, so nothing was sent."
            )
        ours = sum(_open_quantity(t) * _way(t.side) for t in taken)
        if mode == "DHAN_LIVE" and await self._hub.main_position(contract_id) != ours:
            raise IntradayError(
                f"Your Dhan account already holds {name}. The app could not tell the two apart, so choose "
                "another strike or close that position first."
            )

    async def _place(self, session: AsyncSession, trades: list[IntradayTradeModel]) -> str | None:
        """Send these as one order. Returns what Dhan or the paper desk had to say about it."""
        first = trades[0]
        key, ids = _entry_key(first), {t.id for t in trades}
        self._being_placed |= ids
        try:
            session.add_all(trades)
            await session.commit()  # on record before the order goes out, so its exit can't be lost
            order = BatchOrderRequest(
                trading_mode=first.trading_mode,  # type: ignore[arg-type]
                action="OPEN_LEGS",
                product_type=first.product_type,  # type: ignore[arg-type]
                order_type="LIMIT",
                limit_buffer_pct=_ENTRY_ROOM_PCT,
                smart=SmartRule(patience_s=self.patience_s, max_worse_pct=_ENTRY_ROOM_PCT) if self.smart else None,
                account_ids=first.copy_ids,
                all_or_nothing=len(trades) > 1,
                legs=[
                    OrderLegInstruction(contract_id=t.contract_id, side=t.side, lots=t.lots, lot_size=t.lot_size)  # type: ignore[arg-type]
                    for t in trades
                ],
            )
            # As soon as the main order is on record the trade can be watched and closed. A slow account must not
            # hold that up.
            main = _ThenTell(self._execution, lambda: self._being_placed.difference_update(ids))
            done: list[AccountCopySchema] = []
            said: str | None = None
            try:
                async with self._sessions() as orders:
                    result = await self._hub.execute(orders, order, key, main)
                    done, said = result.accounts, result.message
            except _TROUBLE as exc:
                if await self._result(first, key) is None:
                    for trade in trades:
                        trade.status, trade.message = "FAILED", _reason(exc)
                        trade.closed_at = self._clock().astimezone(UTC)
                    await session.commit()
                    raise
                said = _reason(exc)
                logger.error("Intraday entry ended with an error: %s", said)
            if len(trades) > 1:  # the lots of all options together say nothing about one of them
                done = [d.model_copy(update={"lots": 0}) for d in done]
            for trade in trades:
                with contextlib.suppress(_Busy):
                    async with self._hold(trade.id) as (own, row):  # it may have been closed meanwhile
                        told = {c["account_id"] for c in row.copies}
                        self._note(row, [d for d in done if d.account_id not in told])
                        if row.status not in _DONE:
                            await self._refresh(own, row, all_sent=True)
                        await own.commit()
                await session.refresh(trade)
            return said
        finally:
            self._being_placed -= ids
            self._look_now.set()

    # ------------------------------------------------------- What is it now

    async def _result(self, trade: IntradayTradeModel, key: UUID) -> ExecutionResultSchema | None:
        async with self._sessions() as orders:
            if _is_live(trade):
                return await self._broker.batch_status(orders, key)
            row = await orders.scalar(select(VirtualOrderModel).where(VirtualOrderModel.idempotency_key == key))
            cached = row.metadata_json.get("cached_result") if row is not None else None
            return ExecutionResultSchema.model_validate(cached) if cached else None

    @staticmethod
    def _exit_key(trade: IntradayTradeModel, number: int) -> UUID:
        return uuid.uuid5(trade.id, f"exit:{number}")

    async def _refresh(
        self, session: AsyncSession, trade: IntradayTradeModel, all_sent: bool = False
    ) -> tuple[_Orders, _Orders]:
        """Bring the trade in line with its orders. `all_sent`: no more orders of its set will follow."""
        entry, exits = _Orders(), _Orders()
        entry.add(await self._result(trade, _entry_key(trade)), trade.contract_id)
        for number in range(trade.exits):
            exits.add(await self._result(trade, self._exit_key(trade, number)), trade.contract_id)
        if entry.quantity > trade.filled_quantity:
            self._filled_at[trade.id] = self._clock()
        trade.filled_quantity, trade.closed_quantity = entry.quantity, exits.quantity
        trade.entry_price, trade.exit_price = entry.price, exits.price
        trade.slippage_pct = together([*entry.slips, *exits.slips])
        if not entry.sent:
            if all_sent:
                self._finish(trade, "FAILED", "Not sent, because an option before it did not go through.")
            elif self._clock() - _aware(trade.opened_at) > _LOST_AFTER:
                self._finish(trade, "FAILED", "The order was never sent.")
        elif _open_quantity(trade):
            trade.status = "CLOSING" if exits.unfinished else "OPEN"
        elif entry.unfinished:
            trade.status = "WAITING"
        elif not exits.unfinished:
            await self._end(trade, entry.error)
        await session.commit()
        return entry, exits

    async def _end(self, trade: IntradayTradeModel, error: str | None = None) -> None:
        """The main account has nothing open any more. Finished only if the copies are closed too."""
        filled = bool(trade.filled_quantity)
        left = await self._hub.still_open(
            trade.contract_id, trade.side, _is_live(trade), self._own_orders(trade)
        )
        if left:
            names = ", ".join(left.values())
            what = "Closed in your own account" if filled else "Did not fill in your own account"
            if trade.status != "COPIES" and not trade.exits and trade.closing_since is None:
                self._tell(
                    "RISK" if _is_live(trade) else "PAPER",
                    f"⚠️ {contract_name(trade.contract_id)}: {what[0].lower()}{what[1:]}, but still open for {names}. "
                    "Close it on the Assisted Execution page if they should leave too.",
                    f"intraday-copies:{trade.id}",
                )
            trade.status, trade.message = "COPIES", f"{what}, but still open for {names}."
            return
        if trade.exits or trade.closing_since is not None:
            trade.copies = [
                {**c, "status": "DONE", "message": "Closed."} if c["status"] in ("WAITING", "PROBLEM") else c
                for c in trade.copies
            ]
        if filled:
            self._finish(trade, "CLOSED", None)
        else:
            self._finish(trade, "FAILED", error or "The order did not fill, so it was cancelled.")

    def _finish(self, trade: IntradayTradeModel, status: str, message: str | None) -> None:
        if status == "CLOSED" and trade.closing_since is not None:
            self._report(trade)
        trade.status, trade.message = status, message
        trade.closed_at = trade.closed_at or self._clock().astimezone(UTC)
        for memory in (self._failures, self._looked, self._filled_at, self._entry_look, self._entry_poll, self._blind):
            memory.pop(trade.id, None)

    @staticmethod
    def _note(trade: IntradayTradeModel, done: Iterable[AccountCopySchema]) -> None:
        """Keep what each other account did last, also for after a restart."""
        known = {c["account_id"]: c for c in trade.copies}
        known |= {d.account_id: d.model_dump(mode="json") for d in done}
        trade.copies = list(known.values())

    async def _drop_what_is_gone(self, session: AsyncSession, trade: IntradayTradeModel) -> None:
        """Part of it may have been closed by the kill switch, by Dhan or in the Dhan app.

        Only when no order of the trade can still fill: a fill in between would be counted twice.
        """
        ours = _open_quantity(trade)
        if not _is_live(trade) or not ours:
            return

        # Another strategy may hold the same option: what is missing is taken off one of them, not off both.
        async def held() -> int:
            async with self._sessions() as own:
                others = await self._others_in(own, trade.contract_id, trade.trading_mode, but=trade.id)
            theirs = sum(_open_quantity(t) for t in others if t.side == trade.side)
            return min(ours, max(0, _way(trade.side) * await self._hub.main_position(trade.contract_id) - theirs))

        # The kill switch made sure at Dhan that nothing is open any more.
        stopped = self._stopped_at is not None and self._stopped_at >= _aware(trade.opened_at)
        left = await held()
        if left < ours:
            if not stopped and self._clock() - self._filled_at.get(trade.id, _aware(trade.opened_at)) < _SETTLING:
                raise IntradayError("Dhan does not show this position yet. Try again in a few seconds.")
            # Giving a trade up can't be undone, so one wrong answer must not be enough.
            await asyncio.sleep(self.confirm_s)
            left = max(left, await held())
        if left == ours:
            return
        trade.outside_quantity += ours - left
        if left == 0:
            if not trade.exits:  # nothing was sent from here
                trade.exit_reason = "Closed by the kill switch" if stopped else "Closed outside this page"
                if not trade.copy_ids:
                    trade.closing_since = None
            await self._end(trade)
        await session.commit()

    # ----------------------------------------------------------- Closing one

    async def close(
        self,
        trade_id: UUID,
        reason: str,
        lots: int | None = None,
        out_of: int | None = None,
        by_itself: bool = False,
        still: Callable[[IntradayTradeModel], bool] | None = None,
        patience_s: float | None = None,
    ) -> None:
        """Close what is still open of this trade, or some lots of it, and nothing else.

        `out_of`: the open lots the user saw, so that asking twice doesn't close two parts.
        `still`: whether an automatic exit is still wanted, asked once nobody else can change the trade.
        """
        if trade_id in self._being_placed:
            raise IntradayError("The order is still being placed. Try again in a few seconds.")
        async with self._hold(trade_id) as (session, trade):
            if trade.status in _DONE or (still is not None and not still(trade)):
                return
            if by_itself and trade.closing_since is None:
                trade.closing_since = self._clock().astimezone(UTC)
                trade.exit_reason = trade.exit_reason or reason
                await session.commit()
            try:
                await self._withdraw(session, trade)
                await self._drop_what_is_gone(session, trade)
            except (RuntimeError, ValueError, httpx.HTTPError):
                if lots is None:  # their logins may work although ours does not
                    await self._exit_copies(session, trade)
                raise
            if trade.status in _DONE:
                return
            if trade.status == "OPENING":
                raise IntradayError("The order is still being placed. Try again in a few seconds.")
            if not _tradeable(trade.contract_id, self._clock()):
                raise IntradayError("The market is closed for this option, so it can't be closed now.")
            held = _open_quantity(trade) // trade.lot_size
            if not held:
                await self._exit_copies(session, trade)
                await self._refresh(session, trade)
                if trade.status not in _DONE:
                    raise IntradayError(trade.message or "The exit has not filled yet.")
                return
            if lots is not None and out_of is not None and held != out_of:
                raise IntradayError(f"{held} lot(s) are open now, not {out_of}, so nothing more was sent.")
            # By itself at once, as a market order. If that did not work: with a limit far enough from the price.
            how = None if not by_itself and self.smart else "LIMIT" if trade_id in self._failures or not by_itself else "MARKET"
            await self._send_exit(session, trade, reason, min(lots or held, held), held, how, patience_s)

    async def exit_all(
        self, session: AsyncSession, req: IntradayExitRequest, reason: str = "Closed by you", patience_s: float | None = None
    ) -> IntradayOrdersSchema:
        """Close everything that is open here, sold options first. What protects one that stays is kept."""
        if req.set_id is None and req.run_id is None:
            await self.levels.call_off(session, req.trading_mode, CLOSED_ALL)
        elif req.run_id is not None:
            await self.levels.call_off(session, req.trading_mode, FINISHED, run_id=req.run_id)
        query = select(IntradayTradeModel).where(
            IntradayTradeModel.trading_mode == req.trading_mode, IntradayTradeModel.status.not_in(_DONE)
        )
        if req.set_id is not None:
            query = query.where(IntradayTradeModel.set_id == req.set_id)
        if req.run_id is not None:
            query = query.where(IntradayTradeModel.run_id == req.run_id)
        rows = list((await session.scalars(query)).all())
        problems = await self.leave(rows, reason, patience_s)
        for trade in rows:
            await session.refresh(trade)
        text = " ".join(f"{contract_name(t.contract_id)}: {why}" for t, why in problems.items())
        return IntradayOrdersSchema(trades=await self._show(session, rows), problem=text or None)

    async def leave(
        self, rows: list[IntradayTradeModel], reason: str, patience_s: float | None = None
    ) -> dict[IntradayTradeModel, str]:
        """Close these now, sold ones first. Returns what is still open, and why."""
        if waiting := [t for t in rows if t.id in self._being_placed]:
            self._broker.board.cancel_entries(_is_live(waiting[0]))
            end = asyncio.get_running_loop().time() + _LET_GO_S
            while any(t.id in self._being_placed for t in waiting) and asyncio.get_running_loop().time() < end:
                await asyncio.sleep(0.1)
        problems: dict[IntradayTradeModel, str] = {}
        uncovered: set[UUID] = set()

        async def one(trade: IntradayTradeModel) -> None:
            try:
                await self.close(trade.id, reason, patience_s=patience_s)
            except _TROUBLE as exc:
                problems[trade] = _reason(exc)
                if trade.side == "SELL":
                    uncovered.add(_group(trade))

        await asyncio.gather(*(one(t) for t in rows if t.side == "SELL"))
        kept = [t for t in rows if t.side == "BUY" and _group(t) in uncovered]
        await asyncio.gather(*(one(t) for t in rows if t.side == "BUY" and t not in kept))
        for trade in kept:
            problems[trade] = "It stays open for now, because it protects a sold option that is not closed yet. Press again."
        return problems

    async def _order_out(self, trade_ids: Iterable[UUID], reason: str, by_rule: bool = False) -> None:
        """Mark these for closing. The watch then closes them, and tries again until they are."""
        for trade_id in trade_ids:
            with contextlib.suppress(_Busy):
                async with self._hold(trade_id) as (own, trade):
                    if trade.status in _DONE or trade.closing_since is not None:
                        continue
                    if by_rule and not trade.follows_rules:  # taken out of the rules a moment ago
                        continue
                    trade.closing_since, trade.exit_reason = self._clock().astimezone(UTC), reason
                    await own.commit()
        self._look_now.set()

    async def _send_exit(
        self,
        session: AsyncSession,
        trade: IntradayTradeModel,
        reason: str,
        lots: int,
        held: int,
        how: str | None,
        patience_s: float,
    ) -> None:
        if not _is_live(trade):
            quotes = await self._market.get_contract_quotes([trade.contract_id], as_of=self._clock())
            if (quote := quotes.get(trade.contract_id)) is None or not quote.is_live:
                raise IntradayError("There is no live price to close it at right now.")
        await self._keep(trade.id)
        number = trade.exits
        trade.exits = number + 1
        if lots == held:
            trade.exit_reason = reason
        await session.commit()  # counted before it is sent, so it is always looked up later
        problem: str | None = None
        try:
            async with self._sessions() as orders:
                result = await self._hub.execute(
                    orders,
                    self._exit_order(trade, lots, how, patience_s),
                    self._exit_key(trade, number),
                    self._execution,
                    self._own_orders(trade),
                )
            self._note(trade, result.accounts)
            problem = result.message
        except IntegrityError:
            problem = "Another copy of the server is closing it."
        await self._refresh(session, trade)
        if _open_quantity(trade) > (held - lots) * trade.lot_size:
            raise IntradayError(problem or "The exit has not filled yet.")
        if lots == held and trade.status not in _DONE:
            raise IntradayError(trade.message or "The exit has not filled yet.")

    def _own_orders(self, trade: IntradayTradeModel) -> TradeOrders:
        """The other accounts may hold the same option from the Builder. That is not ours to close."""
        return TradeOrders(
            trade=trade.id,
            entry=_entry_key(trade),
            exits=tuple(self._exit_key(trade, n) for n in range(trade.exits)),
            account_ids=tuple(trade.copy_ids),
            open_quantity=_open_quantity(trade),
        )

    def _exit_order(
        self, trade: IntradayTradeModel, lots: int, how: str | None = "LIMIT", patience_s: float | None = None
    ) -> BatchOrderRequest:
        """`how`: LIMIT or MARKET; without it the price is worked, see services/smart_order."""
        return BatchOrderRequest(
            trading_mode=trade.trading_mode,  # type: ignore[arg-type]
            action="SQUARE_OFF_ALL",
            order_type="MARKET" if how == "MARKET" else "LIMIT",
            smart=SmartRule(patience_s=patience_s or self.patience_s) if how is None else None,
            legs=[
                OrderLegInstruction(
                    contract_id=trade.contract_id,
                    side="SELL" if trade.side == "BUY" else "BUY",
                    lots=lots,
                    lot_size=trade.lot_size,
                    entry_price=trade.entry_price,
                    product_type=trade.product_type,  # type: ignore[arg-type]
                )
            ],
        )

    async def _exit_copies(self, session: AsyncSession, trade: IntradayTradeModel) -> None:
        if not trade.copy_ids or not _tradeable(trade.contract_id, self._clock()):
            return
        await self._keep(trade.id)
        self._note(trade, await self._hub.exit_copies(self._exit_order(trade, trade.lots), self._own_orders(trade)))
        await session.commit()

    async def _withdraw(self, session: AsyncSession, trade: IntradayTradeModel, entry_too: bool = True) -> None:
        """Cancel every order of this trade that could still fill, and make sure of it."""
        entry, exits = await self._refresh(session, trade)
        working = (entry.working if entry_too else []) + exits.working
        for order_id in working:
            try:
                await self._broker.cancel_order("LIVE", order_id)
            except (DhanBrokerError, DhanAuthError) as exc:
                logger.warning("Cancel before exit: %s", _reason(exc))  # it may just have filled
            async with self._sessions() as orders:
                await self._hub.follow(orders, order_id, None, None)
        if working:
            entry, exits = await self._refresh(session, trade)
        if exits.unfinished or (entry_too and entry.unfinished):
            raise IntradayError(
                "Dhan has not confirmed an earlier order of this trade, so another one could trade it twice. "
                "It is checked again every few seconds. You can also look in the Dhan app."
            )

    # -------------------------------------------------------------- The clock

    async def tick(self) -> None:
        """One look at every trade, until all of them are done."""
        await asyncio.gather(*await self.look_round())

    async def pause(self) -> None:
        """Between two rounds: a second while a price is watched, longer without."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._look_now.wait(), 1.0 if self.watching_prices else 5.0)
        self._look_now.clear()

    async def look_round(self) -> list[asyncio.Task[None]]:
        """Look at every trade. Each on its own: an exit that takes long must not hold up another one's stop."""
        now = self._clock()
        async with self._sessions() as session:
            rows = (
                await session.scalars(select(IntradayTradeModel).where(IntradayTradeModel.status.not_in(_DONE)))
            ).all()
        try:
            await self.levels.look(list(rows), now)
        except _TROUBLE as exc:
            logger.warning("Could not check the levels: %s", _reason(exc))
        try:
            await self.runs.look(list(rows), now)
        except _TROUBLE as exc:
            logger.warning("Could not check the running strategies: %s", _reason(exc))
        self.watching_prices = self.levels.watching or any(
            (_watches_price(t) or t.follows_rules or t.closing_since is not None) and _tradeable(t.contract_id, now)
            for t in rows
        )
        self._market.keep_streaming(
            {t.contract_id for t in rows if not _settled(t.contract_id, now)} | self.levels.streams | self.also_stream
        )
        try:
            await self._judge(rows, now)
        except _TROUBLE as exc:
            logger.warning("Could not check the intraday rules: %s", _reason(exc))
        begun = []
        for trade in rows:
            if (task := self._looking.get(trade.id)) is not None and not task.done():
                continue
            self._looking[trade.id] = task = asyncio.create_task(self._look(trade, now))
            task.add_done_callback(functools.partial(self._looked_at, trade.id))
            begun.append(task)
        return begun

    async def _judge(self, rows: Iterable[IntradayTradeModel], now: datetime) -> None:
        """The loss and profit rules: what one press opened, and the whole day."""
        watched = [t for t in rows if t.follows_rules and _tradeable(t.contract_id, now)]
        if not watched:
            return
        async with self._sessions() as session:
            book = await self.rules(session)
            amounts = [r for r in book.rules if r.on and r.kind in _AMOUNT_RULES and r.value]
            if not amounts:
                return
            for mode in {t.trading_mode for t in watched}:
                if mode == "DHAN_LIVE" and not book.real:
                    continue
                today = [t for t in await self._opened_today(session, mode, now) if t.follows_rules]
                known = {t.id for t in today}
                today += [t for t in watched if t.trading_mode == mode and t.id not in known]  # held overnight
                still = [t for t in today if t.status not in _DONE and t.closing_since is None]
                results = await self._results(today, now)
                if any(results[t.id] is None for t in still):
                    self._say_blind(mode, now)
                else:
                    self._blind.pop(uuid.uuid5(uuid.NAMESPACE_OID, mode), None)
                for rule in amounts:
                    assert rule.value is not None
                    if rule.kind in ("DAY_LOSS", "DAY_PROFIT"):
                        await self._judge_day(session, rule, mode, today, still, results, now)
                        continue
                    for key in {_entry_key(t) for t in still}:
                        mine = [t for t in today if _entry_key(t) == key]
                        parts = [results[t.id] for t in mine if t.filled_quantity]
                        if not parts or any(p is None for p in parts):
                            continue
                        limit = rule.value if rule.unit == "INR" else rule.value / 100 * _premium(mine)
                        total = sum(p for p in parts if p is not None)
                        if limit > 0 and (total <= -limit if rule.kind == "SET_LOSS" else total >= limit):
                            what = "Loss" if rule.kind == "SET_LOSS" else "Profit"
                            of = f" ({rule.value:g}% of the premium)" if rule.unit == "PCT" else ""
                            await self._order_out([t.id for t in mine if t in still], f"{what} rule: ₹{indian(limit)}{of} reached", by_rule=True)

    async def _judge_day(
        self,
        session: AsyncSession,
        rule: IntradayRule,
        mode: str,
        today: list[IntradayTradeModel],
        still: list[IntradayTradeModel],
        results: dict[UUID, float | None],
        now: datetime,
    ) -> None:
        parts = [results[t.id] for t in today if t.filled_quantity]
        if not still or not parts or any(p is None for p in parts):
            return
        total, limit = sum(p for p in parts if p is not None), rule.value or 0
        if not (total <= -limit if rule.kind == "DAY_LOSS" else total >= limit):
            return
        text = f"Your {'loss' if rule.kind == 'DAY_LOSS' else 'profit'} limit of ₹{indian(limit)} was reached"
        reached = await read_setting(session, _REACHED_KEY)
        reached[mode] = {"day": now.date().isoformat(), "rule": rule.id, "text": text}
        await write_setting(session, _REACHED_KEY, reached)
        await session.commit()
        await self._order_out([t.id for t in still], text.replace("Your", "Day", 1).replace(" was", ""), by_rule=True)

    async def _results(self, trades: list[IntradayTradeModel], now: datetime) -> dict[UUID, float | None]:
        """Profit or loss of each trade now, before charges. None where a price is not known."""
        contracts = [t.contract_id for t in trades if _open_quantity(t) and t.status not in _DONE]
        quotes = await self._market.get_contract_quotes(contracts, as_of=now) if contracts else {}
        return {t.id: self._result_now(t, quotes.get(t.contract_id)) for t in trades}

    def _say_blind(self, mode: str, now: datetime) -> None:
        since = self._blind.setdefault(uuid.uuid5(uuid.NAMESPACE_OID, mode), now)
        if now - since >= _BLIND_AFTER:
            self._tell(
                "RISK" if mode == "DHAN_LIVE" else "PAPER",
                f"⚠️ A live price is missing since {_say(since)}, so your loss and profit rules are NOT being watched. "
                "Check the Dhan connection, or watch the trade in the Dhan app.",
                f"intraday-rules-blind:{mode}:{since:%H%M}",
            )

    async def _protects(self, trade: IntradayTradeModel, now: datetime) -> str | None:
        """A sold option of the same set that is on its way out too. It must be closed first."""
        if trade.side != "BUY" or _group(trade) == trade.id:
            return None
        async with self._sessions() as session:
            others = await self.runs.trades(session, [trade.run_id]) if trade.run_id else await self._of_set(session, _group(trade))
            for other in others:
                leaving = other.closing_since is not None or (other.auto_exit and _aware(other.exit_at) <= now)
                if other.side == "SELL" and other.status not in _DONE and leaving:
                    return contract_name(other.contract_id)
        return None

    def _looked_at(self, trade_id: UUID, task: asyncio.Task[None]) -> None:
        if self._looking.get(trade_id) is task:
            del self._looking[trade_id]
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error("Watching an intraday trade failed: %s", _reason(exc))

    async def _look(self, trade: IntradayTradeModel, now: datetime) -> None:
        name, at = contract_name(trade.contract_id), _aware(trade.exit_at).astimezone(IST)
        lock = self._locks.get(trade.id)
        if trade.id in self._being_placed or (lock is not None and lock.locked()):
            return
        try:
            if _settled(trade.contract_id, now):
                await self._settle(trade.id)
                return
            open_now = _tradeable(trade.contract_id, now)
            begun = _aware(trade.closing_since).astimezone(IST) if trade.closing_since else None
            due = trade.auto_exit and (now >= at or at.date() < now.date())
            if (begun or due) and (not open_now or (begun or at).date() < now.date()):
                await self._missed(trade.id, name, begun or at)
                return
            if not open_now:
                return
            if _is_live(trade):
                await self._end_entry(trade, name, now)
            seen = _exits_of(trade)
            reason: str | None = None
            if begun:
                reason = trade.exit_reason or "Closed by the app"
            elif due:
                reason = f"Timed exit at {_say(at)}"
            elif _watches_price(trade) or trade.follows_rules or trade.id in self.levels.covers:
                if trade.status in ("OPENING", "WAITING"):
                    await self._has_it_filled(trade.id, now)
                if _watches_price(trade):
                    reason, seen = await self._price_says(trade.id, name, now)
                    if await self._only_asks(trade, reason, name):
                        return
            if reason is not None and (first := await self._protects(trade, now)) is not None:
                logger.info("%s waits until %s is closed", name, first)
                return
        except _Busy:
            return
        except _TROUBLE as exc:
            logger.warning("Could not check an intraday trade: %s", _reason(exc))
            return
        if reason is None:
            login = self._tokens.has_live_credentials()
            if trade.auto_exit and _is_live(trade) and at - now <= _WARN_BEFORE and not login:
                self._tell(
                    "RISK",
                    f"⚠️ {name} should close at {_say(at)}, but Dhan is not connected. Connect it now, or close "
                    "the trade in the Dhan app.",
                    f"intraday-login:{trade.id}",
                )
            return
        tries, again = self._failures.get(trade.id, (0, now))
        if now < again:
            return
        try:
            # The user may have changed or removed this exit a moment ago.
            await self.close(
                trade.id,
                reason,
                by_itself=True,
                still=lambda t: t.closing_since is not None if begun else _exits_of(t) == seen,
            )
        except _Busy:
            return
        except _TROUBLE as exc:
            await self._failed(trade, name, tries, now, _reason(exc))

    async def _only_asks(self, trade: IntradayTradeModel, reason: str | None, name: str) -> bool:
        """What the strategy's mode makes of a stop or target that was reached. True: it is not closed by the app."""
        how = self.levels.how.get(trade.run_id) if trade.run_id else None
        if how in (None, "AUTOMATIC"):
            return False
        if (reason is None) == (trade.alert is None):
            return reason is not None
        async with self._sessions() as session:
            row = await self._get(session, trade.id)
            if reason is None:
                row.alert = None  # the price came back: the next time counts again
            else:
                state = "ASKING" if how == "ASSISTED" else "SEEN"
                row.alert = {"text": reason, "state": state, "at": self._clock().astimezone(UTC).isoformat()}
            await session.commit()
        if reason is not None:
            self._tell(
                "ORDERS" if _is_live(trade) else "PAPER",
                f"🔔 {name}: {reason}. " + ("Press Exit now in the app to close it." if how == "ASSISTED" else "Nothing was closed."),
                f"intraday-asks:{trade.id}",
            )
        return reason is not None

    async def _has_it_filled(self, trade_id: UUID, now: datetime) -> None:
        """A stop counts from the first fill, also when the order had to wait and no screen is open."""
        if now - self._entry_poll.get(trade_id, now - _ENTRY_POLL) < _ENTRY_POLL:
            return
        self._entry_poll[trade_id] = now
        async with self._hold(trade_id) as (session, trade):
            if trade.status not in _DONE:
                await self._refresh(session, trade)

    async def _end_entry(self, trade: IntradayTradeModel, name: str, now: datetime) -> None:
        """An entry that waits for hours would fill when nobody expects it any more."""
        look = self._entry_look.get(trade.id, _aware(trade.opened_at) + _FILL_WITHIN)
        if look is None or now < look:
            return
        self._entry_look[trade.id] = now + timedelta(seconds=10)
        async with self._hold(trade.id) as (session, row):
            if row.status in _DONE:
                return
            entry, _ = await self._refresh(session, row)
            if not entry.unfinished:
                if entry.sent:
                    self._entry_look[trade.id] = None
                return
            for order_id in entry.working:
                with contextlib.suppress(DhanBrokerError, DhanAuthError):  # it may just have filled
                    await self._broker.cancel_order("LIVE", order_id)
                async with self._sessions() as orders:
                    await self._hub.follow(orders, order_id, None, None)
            entry, _ = await self._refresh(session, row)
            if entry.unfinished:
                return
            self._entry_look[trade.id] = None
            filled = row.filled_quantity // row.lot_size
        self._tell(
            "ORDERS",
            f"{name}: {filled} of {row.lots} lot(s) filled within a minute. The rest was cancelled.",
            f"intraday-entry:{trade.id}",
        )

    async def _price_says(self, trade_id: UUID, name: str, now: datetime) -> tuple[str | None, _Exits]:
        """Why the price means that this trade should close now, if it does, and the exits that say so.

        Moves the trailing stop.
        """
        async with self._locks.setdefault(trade_id, asyncio.Lock()), self._sessions() as session:
            trade = await self._get(session, trade_id)
            if trade.status not in ("OPEN", "CLOSING", "COPIES"):
                return None, _exits_of(trade)
            quote = (await self._market.get_contract_quotes([trade.contract_id], as_of=now)).get(trade.contract_id)
            if quote is None or not quote.is_live or quote.ltp <= 0:
                since = self._blind.setdefault(trade_id, now)
                if now - since >= _BLIND_AFTER:
                    self._tell(
                        "RISK" if _is_live(trade) else "PAPER",
                        f"⚠️ No live price for {name} since {_say(since)}, so its stop loss or target is NOT being "
                        "watched. Check the Dhan connection, or watch the trade in the Dhan app.",
                        f"intraday-blind:{trade_id}:{since:%H%M}",
                    )
                return None, _exits_of(trade)
            self._blind.pop(trade_id, None)
            price, way = Decimal(str(quote.ltp)), _way(trade.side)
            if trade.trail_by is not None and (start := trade.best_price or trade.entry_price) is not None:
                best = max(start, price) if way > 0 else min(start, price)
                follow = max(Decimal("0.05"), best - way * trade.trail_by)
                if trade.stop_price is None or (follow - trade.stop_price) * way > 0:
                    trade.stop_price = follow
                trade.best_price = best
                await session.commit()  # writes nothing when nothing moved
            reason = None
            if trade.stop_price is not None and (price - trade.stop_price) * way <= 0:
                kind = "Trailing stop" if trade.trail_by is not None else "Stop loss"
                reason = f"{kind} at {_money(trade.stop_price)}"
            elif trade.target_price is not None and (price - trade.target_price) * way >= 0:
                reason = f"Target of {_money(trade.target_price)} reached"
            return reason, _exits_of(trade)

    async def _failed(self, trade: IntradayTradeModel, name: str, tries: int, now: datetime, why: str) -> None:
        self._failures[trade.id] = (tries + 1, now + timedelta(seconds=min(20, 5 * 2**tries)))
        logger.error("An exit of %s did not finish: %s", name, why)
        async with self._sessions() as session:
            row = await session.get(IntradayTradeModel, trade.id)
            if row is not None and row.status not in _DONE:
                row.message = f"Not closed yet, trying again: {why}"
                await session.commit()
        if tries >= 1:  # the first retry often settles it
            self._tell(
                "RISK" if _is_live(trade) else "PAPER",
                f"⚠️ {name} is not closed yet: {why} It is tried again every few seconds. "
                + (
                    "If you close it in the Dhan app, cancel its waiting order there first, so it is not closed twice."
                    if _is_live(trade)
                    else ""
                ),
                f"intraday-stuck:{trade.id}",
            )

    def _report(self, trade: IntradayTradeModel) -> None:
        result = self._booked(trade)
        ending = f" Result before charges: ₹{indian(result)}." if result is not None else ""
        self._tell(
            "ORDERS" if _is_live(trade) else "PAPER",
            f"{contract_name(trade.contract_id)} is closed ({trade.exit_reason}).{ending}",
            f"intraday-closed:{trade.id}",
        )

    async def _missed(self, trade_id: UUID, name: str, at: datetime) -> None:
        async with self._hold(trade_id) as (session, trade):
            if trade.status in _DONE or not (trade.auto_exit or trade.closing_since):
                return
            try:
                entry, exits = await self._refresh(session, trade)
                if not entry.unfinished and not exits.unfinished:
                    await self._drop_what_is_gone(session, trade)
            except _TROUBLE as exc:
                logger.warning("Could not check a missed exit: %s", _reason(exc))
            if trade.status in _DONE:
                return
            trade.auto_exit, trade.closing_since, trade.exit_reason = False, None, None
            trade.stop_price = trade.target_price = trade.trail_by = trade.best_price = None
            trade.message = f"Still open: it was not closed at {_say(at)} on {at:%d %b}. Close it yourself."
            await session.commit()
        self._tell(
            "RISK" if _is_live(trade) else "PAPER",
            f"🛑 {name} was NOT closed at {_say(at)} and may still be open. Its automatic exits are now off. Close "
            "it yourself when the market is open.",
            f"intraday-missed:{trade_id}",
        )

    async def _settle(self, trade_id: UUID) -> None:
        async with self._hold(trade_id) as (session, trade):
            if trade.status in _DONE:
                return
            try:
                await self._refresh(session, trade)
            except _TROUBLE as exc:
                logger.warning("Could not check an expired trade: %s", _reason(exc))
            if trade.status not in _DONE:
                trade.outside_quantity += _open_quantity(trade)
                trade.closing_since, trade.exit_reason = None, "Held to expiry"
                self._finish(trade, "CLOSED" if trade.filled_quantity else "FAILED", None)
                await session.commit()

    # ------------------------------------------------------------ The screen

    async def change(self, session: AsyncSession, trade_id: UUID, req: IntradayTradeUpdate) -> IntradayTradeSchema:
        """New exits for a trade. A running exit is stopped first: what the user says now counts."""
        given = req.model_fields_set
        async with self._hold(trade_id) as (own, trade):
            if trade.status in _DONE:
                raise IntradayError("This trade is already closed.")
            now, live = self._clock(), _is_live(trade)
            auto = trade.auto_exit if req.auto_exit is None else req.auto_exit
            clock = _clock(req.exit_time) if req.exit_time else _aware(trade.exit_at).astimezone(IST).time()
            at = datetime.combine(now.date(), clock, IST)
            if auto and given & {"auto_exit", "exit_time"}:
                close = _stops_trading(trade.contract_id, now.date())
                _check_exit_time(clock, trade.product_type, live, close)
                if at <= now:
                    raise IntradayError(f"{_say(clock)} has passed. Choose a later time, or close the trade now.")
            prices = {
                name: _price(getattr(req, name)) if name in given else getattr(trade, name)
                for name in ("stop_price", "target_price", "trail_by")
            }
            if given & set(prices):
                quotes = await self._market.get_contract_quotes([trade.contract_id], as_of=now)
                quote = quotes.get(trade.contract_id)
                seen = _price(quote.ltp) if quote is not None and quote.is_live and quote.ltp > 0 else None
                new = any(p is not None and p != getattr(trade, name) for name, p in prices.items())
                if seen is None and new:
                    raise IntradayError(
                        "There is no live price right now, so a new stop or target can't be checked against it. Try "
                        "again in a moment. You can still remove one."
                    )
                _check_prices(trade.side, prices["stop_price"], prices["target_price"], prices["trail_by"], seen)
                trade.best_price = trade.best_price if seen is None else seen
            if trade.closing_since is not None:
                await self._withdraw(own, trade, entry_too=False)
                if trade.status in _DONE:
                    raise IntradayError("This trade has just closed.")
                trade.closing_since = trade.exit_reason = None
            if given & {"auto_exit", "exit_time"}:
                trade.auto_exit, trade.exit_at = auto, at.astimezone(UTC)
            if req.follows_rules is not None:
                trade.follows_rules = req.follows_rules
            trade.stop_price, trade.target_price, trade.trail_by = prices.values()
            trade.message = None
            self._failures.pop(trade.id, None)
            await own.commit()
        self._look_now.set()
        return await self.show(session, trade_id)

    async def _get(self, session: AsyncSession, trade_id: UUID) -> IntradayTradeModel:
        trade = await session.get(IntradayTradeModel, trade_id, populate_existing=True)
        if trade is None:
            raise LookupError("This trade does not exist.")
        return trade

    def kill_switch_done(self) -> None:
        """It got flat. Compare every trade with Dhan the next time the page is shown, not half a minute later."""
        self._stopped_at = self._clock()

    async def show(self, session: AsyncSession, trade_id: UUID) -> IntradayTradeSchema:
        return (await self._show(session, [await self._get(session, trade_id)]))[0]

    async def state(self, session: AsyncSession) -> IntradayStateSchema:
        now = self._clock()
        midnight = datetime.combine(now.date(), time(0), IST).astimezone(UTC)
        rows = list(
            (
                await session.scalars(
                    select(IntradayTradeModel)
                    .where(or_(IntradayTradeModel.status.not_in(_DONE), IntradayTradeModel.closed_at >= midnight))
                    .order_by(IntradayTradeModel.opened_at.desc())
                )
            ).all()
        )
        for trade in rows:
            lock = self._locks.setdefault(trade.id, asyncio.Lock())
            if trade.status in _DONE or trade.id in self._being_placed or lock.locked():
                continue
            try:
                last = self._looked.get(trade.id, _aware(trade.opened_at))
                if now - last >= _LOOK_EVERY or (self._stopped_at is not None and last < self._stopped_at):
                    self._looked[trade.id] = now
                    async with self._hold(trade.id) as (own, row):
                        if row.status not in _DONE:
                            entry, exits = await self._refresh(own, row)
                            if not entry.unfinished and not exits.unfinished:
                                await self._drop_what_is_gone(own, row)
                    await session.refresh(trade)
                else:
                    async with lock:
                        await session.refresh(trade)
                        if trade.status not in _DONE:
                            await self._refresh(session, trade)
            except _TROUBLE as exc:
                logger.warning("Could not check an intraday trade: %s", _reason(exc))
        buttons = await self.buttons(session)
        return IntradayStateSchema(
            rules=await self.rules(session),
            buttons=buttons,
            runs=await self.runs.show(session, buttons),
            stocks=(await self.stocks(session)).symbols,
            levels=await self.levels.show(session, now),
            trades=await self._show(session, rows),
        )

    @staticmethod
    def _booked(trade: IntradayTradeModel) -> float | None:
        """Result of what was closed. Unknown when part of it was closed at a price we don't have."""
        if trade.outside_quantity or trade.entry_price is None or (trade.closed_quantity and trade.exit_price is None):
            return None
        move = (trade.exit_price or Decimal(0)) - trade.entry_price
        return float(move if trade.side == "BUY" else -move) * trade.closed_quantity

    def _result_now(self, trade: IntradayTradeModel, quote: LegQuoteSchema | None) -> float | None:
        """What was booked, and what the open part would bring at the last price."""
        result, left = self._booked(trade), _open_quantity(trade) if trade.status not in _DONE else 0
        if not left or result is None:
            return result
        if quote is None or not quote.is_live or quote.ltp <= 0 or trade.entry_price is None:
            return None
        return result + (quote.ltp - float(trade.entry_price)) * _way(trade.side) * left

    def _working(self, trade: IntradayTradeModel) -> IntradayWorking | None:
        work = None if trade.status in _DONE else self._broker.board.of(trade.contract_id, _is_live(trade))
        mine = trade.id in self._being_placed or trade.id in self._leases
        if work is None or not mine or work.opening != (work.side == trade.side):
            return None
        return IntradayWorking(
            side=work.side,  # type: ignore[arg-type]
            price=round(work.price, 2),
            step=work.step,
            steps=STEPS,
            waiting=work.waiting,
            since=work.since,
        )

    async def hurry(self, session: AsyncSession, trade_id: UUID, what: Literal["FILL", "CANCEL"]) -> None:
        """Fill the order that is being worked right now, or take it back."""
        trade = await self._get(session, trade_id)
        work = self._broker.board.of(trade.contract_id, _is_live(trade))
        if work is None or self._working(trade) is None:
            raise IntradayError("This order is not waiting any more.")
        work.asked = what

    async def keep_open(self, session: AsyncSession, trade_id: UUID) -> None:
        """The user saw that the stop or target was reached and does not want to leave."""
        trade = await self._get(session, trade_id)
        if trade.alert:
            trade.alert = {**trade.alert, "state": "SEEN"}
            await session.commit()

    async def _show(self, session: AsyncSession, trades: list[IntradayTradeModel]) -> list[IntradayTradeSchema]:
        wanted = [t.contract_id for t in trades if _open_quantity(t) and t.status not in _DONE]
        quotes = await self._market.get_contract_quotes(wanted, as_of=self._clock()) if wanted else {}
        shown = []
        for t in trades:
            quote = quotes.get(t.contract_id)
            price = quote.ltp if quote is not None and quote.is_live and quote.ltp > 0 else None
            pnl, left = self._result_now(t, quote), _open_quantity(t) if t.status not in _DONE else 0
            shown.append(
                IntradayTradeSchema(
                    id=t.id,
                    set_id=t.set_id,
                    set_name=t.set_name,
                    leg_id=t.leg_id,
                    run_id=t.run_id,
                    alert=IntradayAlert.model_validate(t.alert) if t.alert and t.status not in _DONE else None,
                    working=self._working(t),
                    slippage_pct=t.slippage_pct,
                    follows_rules=t.follows_rules,
                    contract_id=t.contract_id,
                    name=contract_name(t.contract_id),
                    side=t.side,  # type: ignore[arg-type]
                    lots=t.lots,
                    open_lots=left // t.lot_size,
                    filled_lots=t.filled_quantity // t.lot_size,
                    stop_price=float(t.stop_price) if t.stop_price is not None else None,
                    target_price=float(t.target_price) if t.target_price is not None else None,
                    trail_by=float(t.trail_by) if t.trail_by is not None else None,
                    trading_mode=t.trading_mode,  # type: ignore[arg-type]
                    product_type=t.product_type,  # type: ignore[arg-type]
                    auto_exit=t.auto_exit,
                    exit_at=_aware(t.exit_at),
                    status=t.status,  # type: ignore[arg-type]
                    entry_price=float(t.entry_price) if t.entry_price is not None else None,
                    exit_price=float(t.exit_price) if t.exit_price is not None else None,
                    last_price=price,
                    pnl=round(pnl, 2) if pnl is not None and t.filled_quantity else None,
                    exit_reason=t.exit_reason,
                    message=t.message,
                    opened_at=_aware(t.opened_at),
                    closed_at=_aware(t.closed_at) if t.closed_at else None,
                    accounts=[AccountCopySchema.model_validate(c) for c in t.copies],
                )
            )
        return shown
