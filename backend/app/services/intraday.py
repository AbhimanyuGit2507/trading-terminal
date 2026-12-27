"""Trades from the Intraday page, and their exits: at a set time, a stop loss, a target or a trailing stop.

This is the one place where the clock or a price may close a real position. The rules it keeps:
- It never opens a trade by itself, and acts only on trades where the user set such an exit.
- A trade is finished only when it is closed in the main account and in every account that copied it.
- One copy of the server works on a trade at a time, also while a new version is starting.
- It closes no more than the trade itself opened, checked against what Dhan says is held.
- An order that may still fill is cancelled and looked up before another one is sent. While Dhan
  can't say what became of an order, nothing more is sent and the user is told.
- An exit that was missed while the server was off is made up for on the same day only. Later it
  is up to the user, because they may have decided to keep the trade.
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
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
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
from app.core.security import redact_secrets
from app.db.models import IntradayTradeModel, VirtualOrderModel
from app.providers.base import ExecutionProvider, MarketDataProvider
from app.providers.dhan_broker import (
    FINAL_STATUSES,
    WORKING_STATUSES,
    DhanBrokerError,
    DhanExecutionProvider,
)
from app.schemas.domain import (
    AccountCopySchema,
    BatchOrderRequest,
    ExecutionResultSchema,
    IntradaySettingsSchema,
    IntradayStateSchema,
    IntradayTradeCreate,
    IntradayTradeSchema,
    IntradayTradeUpdate,
    OrderLegInstruction,
)
from app.services.accounts import AccountHub, TradeOrders
from app.services.app_settings import read_setting, write_setting
from app.services.dhan_auth import DhanAuthError, DhanTokenManager

logger = logging.getLogger(__name__)

_SETTINGS_KEY = "intraday_v1"
_OPEN = time(9, 15)
EARLIEST_EXIT = time(9, 20)
# Dhan closes MIS positions itself at 15:25. Two exits at the same moment could both fill.
LATEST_MIS_EXIT = time(15, 20)
_DONE = ("CLOSED", "FAILED")
_WARN_BEFORE = timedelta(minutes=10)
_FILL_WITHIN = timedelta(minutes=1)  # an entry that has not filled by then is cancelled
_BLIND_AFTER = timedelta(minutes=1)  # without a live price, while a stop or target is set
_LEASE_MS = 90_000
_SETTLING = timedelta(seconds=30)  # a fresh fill can take a moment to show in Dhan's positions
_LOST_AFTER = timedelta(minutes=10)  # no order on record: the server stopped before sending it
_LOOK_EVERY = timedelta(seconds=30)
_ENTRY_POLL = timedelta(seconds=2)

_TROUBLE = (RuntimeError, ValueError, httpx.HTTPError, SQLAlchemyError, OSError)


class IntradayError(ValueError):
    """The request can't be carried out; the text is for the user."""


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

    def add(self, result: ExecutionResultSchema | None) -> None:
        if result is None:
            return
        for fill in result.fills:
            if fill.is_parent:
                continue
            self.sent = True
            self.quantity += fill.filled_qty
            self.value += fill.fill_price * fill.filled_qty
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


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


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


def _reason(exc: BaseException) -> str:
    return redact_secrets(str(exc)) or exc.__class__.__name__


def _open_quantity(trade: IntradayTradeModel) -> int:
    return max(0, trade.filled_quantity - trade.closed_quantity - trade.outside_quantity)


def _way(side: str) -> int:
    return 1 if side == "BUY" else -1


def _watches_price(trade: IntradayTradeModel) -> bool:
    return any(p is not None for p in (trade.stop_price, trade.target_price, trade.trail_by))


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
    ) -> None:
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
        self.confirm_s = 1.0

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

    # --------------------------------------------------------------- Settings

    async def settings(self, session: AsyncSession) -> IntradaySettingsSchema:
        return IntradaySettingsSchema.model_validate(await read_setting(session, _SETTINGS_KEY))

    async def save_settings(self, session: AsyncSession, new: IntradaySettingsSchema) -> IntradaySettingsSchema:
        """For new trades. A trade that is already open keeps the time it was given."""
        today = self._clock().date()
        _check_exit_time(_clock(new.exit_time), "MARGIN", False, options_close(today))
        _check_exit_time(_clock(new.expiry_exit_time), "MARGIN", False, contract_close(today, today))
        await write_setting(session, _SETTINGS_KEY, new.model_dump())
        await session.commit()
        return new

    # ----------------------------------------------------------- Opening one

    async def open(self, session: AsyncSession, req: IntradayTradeCreate) -> IntradayTradeSchema:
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
            await self._check_free(session, req)
            quote = (await self._market.get_contract_quotes([req.contract_id], as_of=now)).get(req.contract_id)
            if quote is None or not quote.is_live or quote.ltp <= 0:
                raise IntradayError(
                    f"There is no live price for {contract_name(req.contract_id)} right now, so nothing was sent."
                )
            _check_prices(req.side, stop, target, trail, _price(quote.ltp))
            trade = IntradayTradeModel(
                id=req.id,
                contract_id=req.contract_id,
                side=req.side,
                lots=req.lots,
                lot_size=get_instrument_spec(parse_contract_id(req.contract_id).symbol, expiry).lot_size,
                trading_mode=req.trading_mode,
                product_type=req.product_type,
                auto_exit=req.auto_exit,
                exit_at=at.astimezone(UTC),
                status="OPENING",
                exits=0,
                filled_quantity=0,
                closed_quantity=0,
                outside_quantity=0,
                stop_price=stop,
                target_price=target,
                trail_by=trail,
                copy_ids=list(dict.fromkeys(req.account_ids)),
                copies=[],
                busy_until=0,
                opened_at=now.astimezone(UTC),
            )
            self._being_placed.add(req.id)
            try:
                session.add(trade)
                await session.commit()  # on record before the order goes out, so its exit can't be lost
                await self._place(session, trade, req)
            finally:
                self._being_placed.discard(req.id)
                self._look_now.set()
        return (await self._show(session, [trade]))[0]

    async def _exit_at(
        self, session: AsyncSession, req: IntradayTradeCreate, expiry: date, now: datetime
    ) -> datetime:
        live = req.trading_mode == "DHAN_LIVE"
        if req.exit_time is not None:
            clock = _clock(req.exit_time)
            if req.auto_exit:
                _check_exit_time(clock, req.product_type, live, _stops_trading(req.contract_id, now.date()))
        else:
            chosen = await self.settings(session)
            clock = _clock(chosen.expiry_exit_time if expiry == now.date() else chosen.exit_time)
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

    async def _check_free(self, session: AsyncSession, req: IntradayTradeCreate) -> None:
        """Dhan keeps one position per contract, so a second trade in it could not be closed apart."""
        name = contract_name(req.contract_id)
        taken = await session.scalar(
            select(IntradayTradeModel.id).where(
                IntradayTradeModel.contract_id == req.contract_id,
                IntradayTradeModel.trading_mode == req.trading_mode,
                IntradayTradeModel.status.not_in(_DONE),
            )
        )
        if taken is not None:
            raise IntradayError(f"You already have an open trade in {name}. Close it first.")
        if req.trading_mode == "DHAN_LIVE" and await self._hub.main_position(req.contract_id):
            raise IntradayError(
                f"Your Dhan account already holds {name}. A timed exit could not tell the two apart, so choose "
                "another strike or close that position first."
            )

    async def _place(self, session: AsyncSession, trade: IntradayTradeModel, req: IntradayTradeCreate) -> None:
        order = BatchOrderRequest(
            trading_mode=trade.trading_mode,  # type: ignore[arg-type]
            action="OPEN_LEGS",
            product_type=req.product_type,
            order_type="LIMIT",
            account_ids=req.account_ids,
            legs=[
                OrderLegInstruction(
                    contract_id=trade.contract_id, side=req.side, lots=trade.lots, lot_size=trade.lot_size
                )
            ],
        )
        # As soon as the main order is on record the trade can be watched and closed. A slow account must not
        # hold that up.
        main = _ThenTell(self._execution, lambda: self._being_placed.discard(trade.id))
        done: list[AccountCopySchema] = []
        try:
            async with self._sessions() as orders:
                done = (await self._hub.execute(orders, order, trade.id, main)).accounts
        except _TROUBLE as exc:
            if await self._result(trade, trade.id) is None:
                trade.status, trade.message = "FAILED", _reason(exc)
                trade.closed_at = self._clock().astimezone(UTC)
                await session.commit()
                raise
            logger.error("Intraday entry ended with an error: %s", _reason(exc))
        with contextlib.suppress(_Busy):
            async with self._hold(trade.id) as (own, row):  # it may have been closed meanwhile
                told = {c["account_id"] for c in row.copies}
                self._note(row, [d for d in done if d.account_id not in told])
                if row.status not in _DONE:
                    await self._refresh(own, row)
                await own.commit()
        await session.refresh(trade)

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

    async def _refresh(self, session: AsyncSession, trade: IntradayTradeModel) -> tuple[_Orders, _Orders]:
        """Bring the trade in line with its orders."""
        entry, exits = _Orders(), _Orders()
        entry.add(await self._result(trade, trade.id))
        for number in range(trade.exits):
            exits.add(await self._result(trade, self._exit_key(trade, number)))
        if entry.quantity > trade.filled_quantity:
            self._filled_at[trade.id] = self._clock()
        trade.filled_quantity, trade.closed_quantity = entry.quantity, exits.quantity
        trade.entry_price, trade.exit_price = entry.price, exits.price
        if not entry.sent:
            if self._clock() - _aware(trade.opened_at) > _LOST_AFTER:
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
                    "Close it on the Intraday page if they should leave too.",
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

        async def held() -> int:
            return min(ours, max(0, _way(trade.side) * await self._hub.main_position(trade.contract_id)))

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
            await self._send_exit(session, trade, reason, min(lots or held, held), held)

    async def _send_exit(
        self, session: AsyncSession, trade: IntradayTradeModel, reason: str, lots: int, held: int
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
                    self._exit_order(trade, lots),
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
            entry=trade.id,
            exits=tuple(self._exit_key(trade, n) for n in range(trade.exits)),
            account_ids=tuple(trade.copy_ids),
            open_quantity=_open_quantity(trade),
        )

    @staticmethod
    def _exit_order(trade: IntradayTradeModel, lots: int) -> BatchOrderRequest:
        return BatchOrderRequest(
            trading_mode=trade.trading_mode,  # type: ignore[arg-type]
            action="SQUARE_OFF_ALL",
            order_type="LIMIT",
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
        self.watching_prices = any(_watches_price(t) and _tradeable(t.contract_id, now) for t in rows)
        self._market.keep_streaming({t.contract_id for t in rows if not _settled(t.contract_id, now)})
        begun = []
        for trade in rows:
            if (task := self._looking.get(trade.id)) is not None and not task.done():
                continue
            self._looking[trade.id] = task = asyncio.create_task(self._look(trade, now))
            task.add_done_callback(functools.partial(self._looked_at, trade.id))
            begun.append(task)
        return begun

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
            elif _watches_price(trade):
                if trade.status in ("OPENING", "WAITING"):
                    await self._has_it_filled(trade.id, now)
                reason, seen = await self._price_says(trade.id, name, now)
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
        ending = f" Result before charges: ₹{result:,.0f}." if result is not None else ""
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
        return IntradayStateSchema(settings=await self.settings(session), trades=await self._show(session, rows))

    @staticmethod
    def _booked(trade: IntradayTradeModel) -> float | None:
        """Result of what was closed. Unknown when part of it was closed at a price we don't have."""
        if trade.outside_quantity or trade.entry_price is None or (trade.closed_quantity and trade.exit_price is None):
            return None
        move = (trade.exit_price or Decimal(0)) - trade.entry_price
        return float(move if trade.side == "BUY" else -move) * trade.closed_quantity

    async def _show(self, session: AsyncSession, trades: list[IntradayTradeModel]) -> list[IntradayTradeSchema]:
        wanted = [t.contract_id for t in trades if _open_quantity(t) and t.status not in _DONE]
        quotes = await self._market.get_contract_quotes(wanted, as_of=self._clock()) if wanted else {}
        shown = []
        for t in trades:
            quote = quotes.get(t.contract_id)
            price = quote.ltp if quote is not None and quote.is_live and quote.ltp > 0 else None
            pnl, left = self._booked(t), _open_quantity(t) if t.status not in _DONE else 0
            if left and pnl is not None:
                move = None if price is None or t.entry_price is None else price - float(t.entry_price)
                pnl = None if move is None else pnl + (move if t.side == "BUY" else -move) * left
            shown.append(
                IntradayTradeSchema(
                    id=t.id,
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
