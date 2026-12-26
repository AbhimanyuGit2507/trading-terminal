"""Trades from the Intraday page, and the exit at a set time.

This is the one place where the clock may close a real position. The rules it keeps:
- It never opens a trade by itself, and acts only on trades whose timed exit the user switched on.
- It closes no more than the trade itself opened, checked against what Dhan says is held.
- An order that may still fill is cancelled and looked up before another one is sent. While Dhan
  can't say what became of an order, nothing more is sent and the user is told.
- A time that was missed while the server was off is made up for on the same day only. Later it
  is up to the user, because they may have decided to keep the trade.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import httpx
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.calendar import IST, get_instrument_spec, is_trading_day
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
from app.services.accounts import AccountHub
from app.services.app_settings import read_setting, write_setting
from app.services.dhan_auth import DhanAuthError, DhanTokenManager

logger = logging.getLogger(__name__)

_SETTINGS_KEY = "intraday_v1"
_OPEN = time(9, 15)
# Since 7 December 2026: index options trade until 15:45, and until 15:30 on their expiry day.
_CLOSE, _EXPIRY_CLOSE = time(15, 45), time(15, 30)
EARLIEST_EXIT, LATEST_EXIT = time(9, 20), time(15, 29)
# Dhan closes MIS positions itself at 15:25. Two exits at the same moment could both fill.
LATEST_MIS_EXIT = time(15, 20)
_DONE = ("CLOSED", "FAILED")
_WARN_BEFORE = timedelta(minutes=10)
_SETTLING = timedelta(seconds=30)  # a fresh fill can take a moment to show in Dhan's positions
_LOST_AFTER = timedelta(minutes=10)  # no order on record: the server stopped before sending it
_LOOK_EVERY = timedelta(seconds=30)

_TROUBLE = (RuntimeError, ValueError, httpx.HTTPError, SQLAlchemyError, OSError)


class IntradayError(ValueError):
    """The request can't be carried out; the text is for the user."""


@dataclass(slots=True)
class _Orders:
    """What became of the orders sent under one or more keys."""

    sent: bool = False
    quantity: int = 0
    value: Decimal = Decimal(0)
    working: list[str] = field(default_factory=list)  # Dhan order ids that can still fill
    unsure: bool = False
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
            self.error = fill.oms_error or self.error
            if fill.status in WORKING_STATUSES and fill.broker_order_id:
                self.working.append(fill.broker_order_id)
            elif fill.status not in FINAL_STATUSES:
                self.unsure = True

    @property
    def price(self) -> Decimal | None:
        if not self.quantity or not self.value:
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


def _tradeable(contract_id: str, now: datetime) -> bool:
    close = _EXPIRY_CLOSE if _expiry(contract_id) == now.date() else _CLOSE
    return is_trading_day(now.date()) and _OPEN <= now.time() < close


def _settled(contract_id: str, now: datetime) -> bool:
    return datetime.combine(_expiry(contract_id), _EXPIRY_CLOSE, IST) <= now


def _clock(text: str) -> time:
    return time.fromisoformat(text)


def _say(moment: time | datetime) -> str:
    return moment.strftime("%I:%M %p").lstrip("0")


def _reason(exc: BaseException) -> str:
    return redact_secrets(str(exc)) or exc.__class__.__name__


def _open_quantity(trade: IntradayTradeModel) -> int:
    return max(0, trade.filled_quantity - trade.closed_quantity - trade.outside_quantity)


def _is_live(trade: IntradayTradeModel) -> bool:
    return trade.trading_mode == "DHAN_LIVE"


def _check_exit_time(clock: time, product: str, live: bool) -> None:
    if not EARLIEST_EXIT <= clock <= LATEST_EXIT:
        raise IntradayError(f"The exit time must be between {_say(EARLIEST_EXIT)} and {_say(LATEST_EXIT)}.")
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
        self._copies: dict[UUID, list[AccountCopySchema]] = {}
        self._failures: dict[UUID, tuple[int, datetime]] = {}  # how often, and when to try again
        self._looked: dict[UUID, datetime] = {}
        self.confirm_s = 1.0

    # --------------------------------------------------------------- Settings

    async def settings(self, session: AsyncSession) -> IntradaySettingsSchema:
        return IntradaySettingsSchema.model_validate(await read_setting(session, _SETTINGS_KEY))

    async def save_settings(self, session: AsyncSession, new: IntradaySettingsSchema) -> IntradaySettingsSchema:
        """For new trades. A trade that is already open keeps the time it was given."""
        for value in (new.exit_time, new.expiry_exit_time):
            _check_exit_time(_clock(value), "MARGIN", False)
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
        async with self._opening:
            await self._check_free(session, req)
            quote = (await self._market.get_contract_quotes([req.contract_id], as_of=now)).get(req.contract_id)
            if quote is None or not quote.is_live or quote.ltp <= 0:
                raise IntradayError(
                    f"There is no live price for {contract_name(req.contract_id)} right now, so nothing was sent."
                )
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
                opened_at=now.astimezone(UTC),
            )
            self._being_placed.add(req.id)
            try:
                session.add(trade)
                await session.commit()  # on record before the order goes out, so its exit can't be lost
                await self._place(session, trade, req)
            finally:
                self._being_placed.discard(req.id)
        return (await self._show(session, [trade]))[0]

    async def _exit_at(
        self, session: AsyncSession, req: IntradayTradeCreate, expiry: date, now: datetime
    ) -> datetime:
        live = req.trading_mode == "DHAN_LIVE"
        if req.exit_time is not None:
            clock = _clock(req.exit_time)
            if req.auto_exit:
                _check_exit_time(clock, req.product_type, live)
        else:
            chosen = await self.settings(session)
            clock = _clock(chosen.expiry_exit_time if expiry == now.date() else chosen.exit_time)
            if live and req.product_type == "INTRADAY":
                clock = min(clock, LATEST_MIS_EXIT)
        at = datetime.combine(now.date(), clock, IST)
        if req.auto_exit and at <= now + timedelta(minutes=1):
            raise IntradayError(
                f"The timed exit is set to {_say(clock)}, which has passed. Choose a later time or switch it off."
            )
        return at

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
        try:
            async with self._sessions() as orders:
                result = await self._hub.execute(orders, order, trade.id, self._execution)
        except _TROUBLE as exc:
            if await self._result(trade, trade.id) is None:
                trade.status, trade.message = "FAILED", _reason(exc)
                trade.closed_at = self._clock().astimezone(UTC)
                await session.commit()
                raise
            logger.error("Intraday entry ended with an error: %s", _reason(exc))
        else:
            self._copies[trade.id] = result.accounts
        await self._refresh(session, trade)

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
        trade.filled_quantity, trade.closed_quantity = entry.quantity, exits.quantity
        trade.entry_price, trade.exit_price = entry.price, exits.price
        if not entry.sent:
            if self._clock() - _aware(trade.opened_at) > _LOST_AFTER:
                self._finish(trade, "FAILED", "The order was never sent.")
        elif _open_quantity(trade):
            trade.status = "CLOSING" if exits.unfinished else "OPEN"
        elif entry.unfinished:
            trade.status = "WAITING"
        elif not entry.quantity:
            self._finish(trade, "FAILED", entry.error or "The order did not fill.")
        elif not exits.unfinished:
            self._finish(trade, "CLOSED", None)
        await session.commit()
        return entry, exits

    def _finish(self, trade: IntradayTradeModel, status: str, message: str | None) -> None:
        trade.status, trade.message = status, message
        trade.closed_at = trade.closed_at or self._clock().astimezone(UTC)
        self._failures.pop(trade.id, None)
        self._looked.pop(trade.id, None)

    async def _drop_what_is_gone(self, session: AsyncSession, trade: IntradayTradeModel) -> None:
        """Part of it may have been closed by the kill switch, by Dhan or in the Dhan app."""
        ours = _open_quantity(trade)
        if not _is_live(trade) or not ours:
            return
        sign = 1 if trade.side == "BUY" else -1

        async def held() -> int:
            return min(ours, max(0, sign * await self._hub.main_position(trade.contract_id)))

        left = await held()
        if left < ours:
            if self._clock() - _aware(trade.opened_at) < _SETTLING:
                raise IntradayError("Dhan does not show this position yet. Try again in a few seconds.")
            # Giving a trade up can't be undone, so one wrong answer must not be enough.
            await asyncio.sleep(self.confirm_s)
            left = max(left, await held())
        if left == ours:
            return
        trade.outside_quantity += ours - left
        if left == 0:
            trade.exit_reason = trade.exit_reason or "Closed outside this page"
            self._finish(trade, "CLOSED", None)
        await session.commit()

    # ----------------------------------------------------------- Closing one

    async def close(self, trade_id: UUID, reason: str) -> None:
        """Close what is still open of this trade, and nothing else."""
        async with self._locks.setdefault(trade_id, asyncio.Lock()), self._sessions() as session:
            trade = await session.get(IntradayTradeModel, trade_id)
            if trade is None or trade.status in _DONE:
                return
            if trade_id in self._being_placed:
                raise IntradayError("The order is still being placed. Try again in a few seconds.")
            await self._withdraw(session, trade)
            await self._drop_what_is_gone(session, trade)
            lots = _open_quantity(trade) // trade.lot_size
            if trade.status in _DONE or not lots:
                return
            if not _tradeable(trade.contract_id, self._clock()):
                raise IntradayError("The market is closed for this option, so it can't be closed now.")
            if not _is_live(trade):
                quotes = await self._market.get_contract_quotes([trade.contract_id], as_of=self._clock())
                if (quote := quotes.get(trade.contract_id)) is None or not quote.is_live:
                    raise IntradayError("There is no live price to close it at right now.")
            number = trade.exits
            trade.exits, trade.exit_reason = number + 1, reason
            await session.commit()  # counted before it is sent, so it is always looked up later
            order = BatchOrderRequest(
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
            problem: str | None = None
            try:
                async with self._sessions() as orders:
                    result = await self._hub.execute(
                        orders, order, self._exit_key(trade, number), self._execution
                    )
                self._copies[trade.id] = result.accounts
                problem = result.message
            except IntegrityError:
                problem = "Another copy of the server is closing it."
            await self._refresh(session, trade)
            if trade.status != "CLOSED":
                raise IntradayError(problem or "The exit has not filled yet.")

    async def _withdraw(self, session: AsyncSession, trade: IntradayTradeModel) -> None:
        """Cancel every order of this trade that could still fill, and make sure of it."""
        entry, exits = await self._refresh(session, trade)
        for order_id in entry.working + exits.working:
            try:
                await self._broker.cancel_order("LIVE", order_id)
            except (DhanBrokerError, DhanAuthError) as exc:
                logger.warning("Cancel before exit: %s", _reason(exc))  # it may just have filled
            async with self._sessions() as orders:
                await self._hub.follow(orders, order_id, None, None)
        if entry.working or exits.working:
            entry, exits = await self._refresh(session, trade)
        if entry.working or exits.unfinished:
            raise IntradayError(
                "Dhan has not confirmed an earlier order of this trade, so another exit could close it twice. "
                "Check it in the Dhan app."
            )

    # -------------------------------------------------------------- The clock

    async def tick(self) -> None:
        now = self._clock()
        async with self._sessions() as session:
            rows = (
                await session.scalars(select(IntradayTradeModel).where(IntradayTradeModel.status.not_in(_DONE)))
            ).all()
        await asyncio.gather(*(self._look(trade, now) for trade in rows))

    async def _look(self, trade: IntradayTradeModel, now: datetime) -> None:
        name, at = contract_name(trade.contract_id), _aware(trade.exit_at).astimezone(IST)
        if _settled(trade.contract_id, now):
            await self._settle(trade.id)
            return
        if not trade.auto_exit:
            return
        if at.date() < now.date() or (now >= at and not _tradeable(trade.contract_id, now)):
            await self._missed(trade.id, name, at)
            return
        if now < at:
            if _is_live(trade) and at - now <= _WARN_BEFORE and not self._tokens.has_live_credentials():
                self._tell(
                    "RISK",
                    f"⚠️ {name} should close at {_say(at)}, but Dhan is not connected. Connect it now, or close "
                    "the trade in the Dhan app.",
                    f"intraday-login:{trade.id}",
                )
            return
        tries, again = self._failures.get(trade.id, (0, now))
        lock = self._locks.get(trade.id)
        if now < again or (lock is not None and lock.locked()):
            return
        try:
            await self.close(trade.id, f"Timed exit at {_say(at)}")
        except _TROUBLE as exc:
            await self._failed(trade, name, tries, now, _reason(exc))
            return
        await self._report(trade.id, name)

    async def _failed(self, trade: IntradayTradeModel, name: str, tries: int, now: datetime, why: str) -> None:
        self._failures[trade.id] = (tries + 1, now + timedelta(seconds=min(60, 5 * 2**tries)))
        logger.error("Timed exit of %s did not finish: %s", name, why)
        async with self._sessions() as session:
            row = await session.get(IntradayTradeModel, trade.id)
            if row is not None and row.status not in _DONE:
                row.message = f"Not closed yet, trying again: {why}"
                await session.commit()
        if tries >= 1:  # the first retry often settles it
            self._tell(
                "RISK" if _is_live(trade) else "PAPER",
                f"⚠️ {name} is not closed yet: {why} I keep trying. "
                + ("Close it in the Dhan app if you can." if _is_live(trade) else ""),
                f"intraday-stuck:{trade.id}",
            )

    async def _report(self, trade_id: UUID, name: str) -> None:
        async with self._sessions() as session:
            trade = await session.get(IntradayTradeModel, trade_id)
        if trade is None or trade.status != "CLOSED":
            return
        result = self._booked(trade)
        ending = f" Result before charges: ₹{result:,.0f}." if result is not None else ""
        self._tell(
            "ORDERS" if _is_live(trade) else "PAPER",
            f"{name} is closed ({trade.exit_reason}).{ending}",
            f"intraday-closed:{trade_id}",
        )

    async def _missed(self, trade_id: UUID, name: str, at: datetime) -> None:
        async with self._locks.setdefault(trade_id, asyncio.Lock()), self._sessions() as session:
            trade = await session.get(IntradayTradeModel, trade_id)
            if trade is None or trade.status in _DONE or not trade.auto_exit:
                return
            try:
                await self._refresh(session, trade)
                await self._drop_what_is_gone(session, trade)
            except _TROUBLE as exc:
                logger.warning("Could not check a missed exit: %s", _reason(exc))
            if trade.status in _DONE:
                return
            trade.auto_exit = False
            trade.message = f"Still open: it was not closed at {_say(at)} on {at:%d %b}. Close it yourself."
            await session.commit()
        self._tell(
            "RISK" if _is_live(trade) else "PAPER",
            f"🛑 {name} was NOT closed at {_say(at)} and may still be open. Its timed exit is now off. Close it "
            "yourself when the market is open.",
            f"intraday-missed:{trade_id}",
        )

    async def _settle(self, trade_id: UUID) -> None:
        async with self._locks.setdefault(trade_id, asyncio.Lock()), self._sessions() as session:
            trade = await session.get(IntradayTradeModel, trade_id)
            if trade is None or trade.status in _DONE:
                return
            try:
                await self._refresh(session, trade)
            except _TROUBLE as exc:
                logger.warning("Could not check an expired trade: %s", _reason(exc))
            if trade.status not in _DONE:
                trade.outside_quantity += _open_quantity(trade)
                trade.exit_reason = "Held to expiry"
                self._finish(trade, "CLOSED" if trade.filled_quantity else "FAILED", None)
                await session.commit()

    # ------------------------------------------------------------ The screen

    async def change(self, session: AsyncSession, trade_id: UUID, req: IntradayTradeUpdate) -> IntradayTradeSchema:
        async with self._locks.setdefault(trade_id, asyncio.Lock()):
            trade = await self._get(session, trade_id)
            if trade.status in _DONE:
                raise IntradayError("This trade is already closed.")
            now = self._clock()
            clock = _clock(req.exit_time) if req.exit_time else _aware(trade.exit_at).astimezone(IST).time()
            at = datetime.combine(now.date(), clock, IST)
            if req.auto_exit:
                _check_exit_time(clock, trade.product_type, _is_live(trade))
                if at <= now:
                    raise IntradayError(f"{_say(clock)} has passed. Choose a later time, or close the trade now.")
            trade.auto_exit, trade.exit_at, trade.message = req.auto_exit, at.astimezone(UTC), None
            self._failures.pop(trade.id, None)
            await session.commit()
        return (await self._show(session, [trade]))[0]

    async def _get(self, session: AsyncSession, trade_id: UUID) -> IntradayTradeModel:
        trade = await session.get(IntradayTradeModel, trade_id, populate_existing=True)
        if trade is None:
            raise LookupError("This trade does not exist.")
        return trade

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
            async with lock:
                await session.refresh(trade)
                if trade.status in _DONE:
                    continue
                try:
                    await self._refresh(session, trade)
                    if now - self._looked.get(trade.id, _aware(trade.opened_at)) >= _LOOK_EVERY:
                        self._looked[trade.id] = now
                        await self._drop_what_is_gone(session, trade)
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
                    accounts=self._copies.get(t.id, []),
                )
            )
        return shown
