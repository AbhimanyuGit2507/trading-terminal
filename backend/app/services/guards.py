"""Stop losses and targets of saved strategies, watched on the server whether or not a screen is open.

One strategy has one mode: MANUAL only shows that a level is reached, ASSISTED asks with one button, AUTOMATIC
closes at the market. The rules it keeps:
- It only ever closes. A real exit is no larger than what Dhan holds, and opens nothing.
- The level of the whole strategy counts before those of its options.
- Real money is closed by itself only while the user has allowed that in the Admin window. Otherwise it asks.
- Only live prices count. When one is missing for a minute, the user is told that nothing is watched.
- The legs are marked as being closed, under the key of the order, before the order is sent. So no second
  exit is sent for them by another copy of the server, by a screen or after a restart: what became of the
  first one is looked up by its key.
- Once answered ("Keep it") or closed, a level is silent until the price was on its safe side again.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from app.core.calendar import IST, contract_close, is_trading_day, trading_ends
from app.core.contracts import parse_contract_id
from app.core.money import indian
from app.db.models import StrategyGuardModel, StrategyModel, VirtualOrderModel
from app.providers.base import ExecutionProvider, MarginProvider, MarketDataProvider
from app.providers.dhan_broker import EXIT_ACTIONS, FINAL_STATUSES, DhanExecutionProvider
from app.quant.payoff import PayoffLeg
from app.schemas.domain import (
    BatchOrderRequest,
    ExecutionResultSchema,
    LegQuoteSchema,
    OrderLegInstruction,
    StrategyLegSchema,
)
from app.schemas.guards import (
    GuardAlertSchema,
    GuardLegSchema,
    GuardLevel,
    GuardLevelSchema,
    GuardsStateSchema,
    GuardUpdate,
    StrategyGuardSchema,
)
from app.services.accounts import AccountHub
from app.services.automatic import automatic_real
from app.services.dhan_sync import intraday_open
from app.services.intraday_base import aware, reason_of
from app.services.strategy_book import (
    REAL,
    Applied,
    Book,
    apply_exit,
    closing_side,
    is_pending,
    keep_exits,
    leg_name,
    leg_pnl,
    mark_exit,
    release,
)

logger = logging.getLogger(__name__)

WATCHED = ("PAPER_LIVE", "DHAN_LIVE")  # replayed days have no live price, and Dhan's sandbox no real position
WHOLE = "strategy:"
BY_USER = "user"  # the exit of a screen, kept so that the app does not close the same legs
_OPEN = time(9, 15)
_BLIND_AFTER = timedelta(minutes=1)
_LOST_AFTER = timedelta(seconds=90)  # no order on record: the server stopped before sending it
_SEND_WITHIN = timedelta(seconds=30)
_KEEP_EXITS = 20
_TROUBLE = (RuntimeError, ValueError, httpx.HTTPError, SQLAlchemyError, OSError)


class GuardError(ValueError):
    """The request can't be carried out; the text is for the user."""


class _NotHeld(GuardError):
    """Dhan does not have it."""


@dataclass(frozen=True, slots=True)
class Level:
    id: str
    kind: str  # "stop" or "target"
    limit: float  # a price, or rupees for the whole strategy
    leg_id: str | None = None


@dataclass(slots=True)
class _Seen:
    """What the prices say about one strategy."""

    reached: dict[Level, str] = field(default_factory=dict)  # with the sentence for the user
    safe: set[Level] = field(default_factory=set)
    blind: str | None = None


@dataclass(slots=True)
class _Plan:
    """What should happen now: the alerts as they should be, what to tell, and the level to close at."""

    alerts: dict[str, dict[str, Any]]
    tell: list[tuple[str, str]] = field(default_factory=list)
    close: Level | None = None


@dataclass(slots=True)
class _Work:
    session: AsyncSession
    strategy: StrategyModel
    guard: StrategyGuardModel
    book: Book


@dataclass(slots=True)
class _Sent:
    key: UUID
    mode: str
    lots: dict[str, int]
    at: datetime


def _rupees(value: float) -> str:
    return f"₹{indian(abs(value))}"


def _price(value: float) -> str:
    return f"₹{value:,.2f}"


def _clock(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%I:%M %p").lstrip("0")


def _can_trade(contract_id: str, now: datetime) -> bool:
    contract = parse_contract_id(contract_id)
    if contract.expiry is None or not is_trading_day(now.date()) or contract.expiry < now.date():
        return False
    return _OPEN <= now.time() < contract_close(contract.expiry, now.date(), contract.symbol)


def _leg_of(level_id: str) -> str | None:
    return None if level_id.startswith(WHOLE) else level_id.removeprefix("leg:").rsplit(":", 1)[0]


def _expired(contract_id: str, now: datetime) -> bool:
    contract = parse_contract_id(contract_id)
    return contract.expiry is not None and trading_ends(contract.symbol, contract.expiry) <= now


def at_dhan(leg: StrategyLegSchema) -> bool:
    """A super order: Dhan itself watches its stop and its target."""
    return leg.placed_mode in REAL and bool(leg.stop_loss_price) and bool(leg.target_price)


def watched_legs(book: Book) -> list[StrategyLegSchema]:
    return [leg for leg in book.legs if leg.status == "OPEN" and leg.placed_mode in WATCHED]


def _is_real(book: Book) -> bool:
    return any(leg.placed_mode in REAL for leg in watched_legs(book))


def _in_rupees(value: float | None, unit: str, margin: float | None) -> float | None:
    if value is None:
        return None
    return value if unit == "INR" else round(value * (margin or 0) / 100, 2) or None


def levels_of(guard: StrategyGuardModel, book: Book) -> list[Level]:
    """What is watched, the whole strategy first."""
    legs = watched_legs(book)
    if not legs:
        return []
    found = []
    for kind, value, unit in (
        ("stop", guard.stop_value, guard.stop_unit), ("target", guard.target_value, guard.target_unit)
    ):
        if (rupees := _in_rupees(value, unit, guard.margin)) is not None:
            found.append(Level(f"{WHOLE}{kind}", kind, rupees))
    for leg in legs:
        own = guard.legs_json.get(leg.leg_id) or {}
        for kind in ("stop", "target"):
            if own.get(kind) and not at_dhan(leg):
                found.append(Level(f"leg:{leg.leg_id}:{kind}", kind, float(own[kind]), leg.leg_id))
    return found


def _touched(level: Level, leg: StrategyLegSchema, price: float) -> bool:
    above = (leg.side == "BUY") == (level.kind == "target")
    return price >= level.limit if above else price <= level.limit


def result_now(book: Book, prices: dict[str, float]) -> float | None:
    """Profit or loss of the strategy before charges. Only real money counts once any of it is real."""
    real = _is_real(book)
    total = book.realized - sum(
        c.realized_pnl for c in book.closed if c.placed_mode is not None and (c.placed_mode in REAL) != real
    )
    for leg in watched_legs(book):
        if (leg.placed_mode in REAL) != real:
            continue
        if (price := prices.get(leg.contract_id)) is None:
            return None
        total += leg_pnl(leg, price)
    return round(total, 2)


def _reached_text(level: Level, now: float) -> str:
    name = "Stop loss" if level.kind == "stop" else "Target"
    if level.leg_id is not None:
        return f"{name} of {_price(level.limit)} reached, price {_price(now)}"
    return f"{name} of {_rupees(level.limit)} reached, {'loss' if now < 0 else 'profit'} {_rupees(now)}"


def look_at(guard: StrategyGuardModel, book: Book, quotes: dict[str, LegQuoteSchema], now: datetime) -> _Seen:
    """Which levels the live prices have reached."""
    seen = _Seen()
    prices = {c: q.ltp for c, q in quotes.items() if q.is_live and q.ltp > 0}
    missing: set[str] = set()
    for level in levels_of(guard, book):
        if level.leg_id is not None:
            leg = book.leg(level.leg_id)
            if leg is None or not _can_trade(leg.contract_id, now):
                continue
            if (price := prices.get(leg.contract_id)) is None:
                missing.add(leg_name(leg))
                continue
            touched, value = _touched(level, leg, price), price
        else:
            legs = watched_legs(book)
            if not any(_can_trade(leg.contract_id, now) for leg in legs):
                continue
            if (result := result_now(book, prices)) is None:
                missing |= {leg_name(leg) for leg in legs if leg.contract_id not in prices}
                continue
            touched = result <= -level.limit if level.kind == "stop" else result >= level.limit
            value = result
        if touched:
            seen.reached[level] = _reached_text(level, value)
        else:
            seen.safe.add(level)
    if missing:
        seen.blind = f"No live price for {', '.join(sorted(missing))}"
    return seen


def _asking(mode: str) -> str:
    return "REACHED" if mode == "MANUAL" else "RINGING"


def decide(guard: StrategyGuardModel, book: Book, seen: _Seen, automatic: bool, now: datetime) -> _Plan:
    """What the levels ask for now. Changes nothing itself."""
    plan = _Plan({k: dict(v) for k, v in guard.alerts_json.items()})
    levels = {level.id: level for level in levels_of(guard, book)}
    running = {e["level"] for e in guard.exits_json if e["state"] == "SENT"}
    safe = {level.id for level in seen.safe}

    for level_id, alert in list(plan.alerts.items()):
        if level_id in running:
            continue
        if level_id not in levels:  # closed, or the level was taken away
            del plan.alerts[level_id]
        elif alert["state"] == "EXITING":
            # Its order is done, and something is still open.
            same_day = datetime.fromisoformat(alert["at"]).astimezone(IST).date() == now.date()
            if automatic and same_day:
                if plan.close is None or _leg_of(level_id) is None:
                    plan.close = levels[level_id]
            else:
                alert |= {"state": _asking(guard.mode), "at": now.isoformat()}
                alert["message"] = alert.get("message") or "Not everything was closed."
        elif level_id in safe and alert["state"] != "RINGING":
            del plan.alerts[level_id]

    for level in levels.values():  # the whole strategy comes first
        whole = level.leg_id is None
        alert = plan.alerts.get(level.id)
        if alert is not None or level.id in running:
            if whole and (alert or {}).get("state") in ("RINGING", "EXITING"):
                break
            continue
        if (text := seen.reached.get(level)) is None:
            continue
        if automatic and guard.mode == "AUTOMATIC":
            if plan.close is None or (whole and plan.close.leg_id is not None):
                plan.close = level
        else:
            plan.alerts[level.id] = {"state": _asking(guard.mode), "at": now.isoformat(), "text": text}
            if guard.mode != "MANUAL":
                plan.tell.append((level.id, text))
        if whole and guard.mode != "MANUAL":
            break
    return plan


class StrategyGuards:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        hub: AccountHub,
        execution: ExecutionProvider,
        broker: DhanExecutionProvider,
        market: MarketDataProvider,
        margin: MarginProvider,
        tell: Callable[[str, str, str], None],
        clock: Callable[[], datetime] = lambda: datetime.now(IST),
    ) -> None:
        self._sessions, self._hub, self._execution, self._broker = sessions, hub, execution, broker
        self._market, self._margin, self._tell, self._clock = market, margin, tell, clock
        self._locks: dict[UUID, asyncio.Lock] = {}
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        self._since: dict[tuple[UUID, Level], datetime] = {}  # when a level was first seen reached
        self._blind: dict[UUID, tuple[datetime, str]] = {}
        self._retry: dict[tuple[UUID, str], tuple[int, datetime]] = {}  # how often, and when to try again
        self._next_lookup: dict[str, datetime] = {}
        self._own: set[UUID] = set()  # exits sent by this copy of the server
        self._look_now = asyncio.Event()
        self.watching = False
        # A level must still be reached this long after it was first seen: one wrong price closes nothing.
        self.confirm = timedelta(seconds=1)

    # ------------------------------------------------------------- Changing

    def saving(self, strategy_id: UUID) -> asyncio.Lock:
        """Whoever writes the legs of a strategy holds this, so that no exit is lost in between."""
        return self._locks.setdefault(strategy_id, asyncio.Lock())

    async def keep_exits(self, session: AsyncSession, strategy: StrategyModel, new: Book) -> None:
        """A screen saves this strategy. It may not have heard of an exit yet, which must not be undone."""
        guard = await session.get(StrategyGuardModel, strategy.id)
        if guard is None:
            return
        keep_exits(Book.of(strategy), new, [UUID(e["key"]) for e in guard.exits_json if e["state"] == "SENT"])
        guard.updated_at = datetime.now(IST)  # an exit that is being prepared must look again

    @contextlib.asynccontextmanager
    async def _changing(self, strategy_id: UUID, create: bool = False) -> AsyncIterator[_Work]:
        """Change a strategy and its guard together. Another copy of the server that did so meanwhile wins."""
        async with self.saving(strategy_id), self._sessions() as session:
            strategy = await session.get(StrategyModel, strategy_id, with_for_update=True)
            if strategy is None:
                raise LookupError("This strategy is not saved any more.")
            guard = await session.get(StrategyGuardModel, strategy_id)
            if guard is None:
                if not create:
                    raise LookupError("No stop loss or target is set for this strategy.")
                guard = StrategyGuardModel(
                    strategy_id=strategy_id, mode="ASSISTED", stop_unit="INR", target_unit="INR",
                    legs_json={}, alerts_json={}, exits_json=[], exits_done=0,
                )
                session.add(guard)
            yield _Work(session, strategy, guard, Book.of(strategy))
            guard.updated_at = datetime.now(IST)  # always a new version, see the model
            try:
                await session.commit()
            except (StaleDataError, IntegrityError) as exc:
                raise GuardError("Another screen changed this strategy just now. Try again.") from exc

    # ------------------------------------------------------------- Watching

    async def pause(self) -> None:
        """Between two rounds: a second while a price is watched, longer without."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._look_now.wait(), 1.0 if self.watching else 5.0)
        self._look_now.clear()

    async def tick(self) -> None:
        """One look at everything, until what follows from it is done."""
        await asyncio.gather(*await self.look_round())

    async def look_round(self) -> list[asyncio.Task[None]]:
        now = self._clock()
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(StrategyGuardModel, StrategyModel).join(
                        StrategyModel, StrategyModel.id == StrategyGuardModel.strategy_id
                    )
                )
            ).all()
            real_allowed = await automatic_real(session)
        books: dict[UUID, Book] = {}
        for guard, strategy in rows:
            try:
                books[guard.strategy_id] = Book.of(strategy)
            except ValueError as exc:  # one that can't be read must not stop the others
                logger.error("Strategy %s can't be read: %s", guard.strategy_id, exc.__class__.__name__)
        rows = [row for row in rows if row[0].strategy_id in books]
        contracts = {
            leg.contract_id
            for guard, _ in rows
            if levels_of(guard, books[guard.strategy_id])
            for leg in watched_legs(books[guard.strategy_id])
            if not _expired(leg.contract_id, now)
        }
        self._market.keep_streaming(contracts)
        open_now = sorted(c for c in contracts if _can_trade(c, now))
        running = any(e["state"] == "SENT" for guard, _ in rows for e in guard.exits_json)
        self.watching = bool(open_now) or running
        quotes = await self._market.get_contract_quotes(open_now, as_of=now) if open_now else {}

        begun = []
        for guard, strategy in rows:
            sid, book = guard.strategy_id, books[guard.strategy_id]
            seen = self._confirmed(sid, look_at(guard, book, quotes, now), now)
            self._note_blind(strategy.name, sid, _is_real(book), seen.blind, now)
            if (task := self._tasks.get(sid)) is not None and not task.done():
                continue
            automatic = self._may_close(guard, book, real_allowed)
            plan = decide(guard, book, seen, automatic, now)
            sent = [e for e in guard.exits_json if e["state"] == "SENT"]
            done = not watched_legs(book) and not any(leg.pending_action for leg in book.legs)
            left_over = done and (guard.stop_value or guard.target_value or guard.legs_json)
            if plan.alerts == guard.alerts_json and plan.close is None and not sent and not left_over:
                continue
            self._tasks[sid] = task = asyncio.create_task(self._act(sid, strategy.name, seen, real_allowed, sent, now))
            task.add_done_callback(functools.partial(self._acted, sid))
            begun.append(task)
        return begun

    @staticmethod
    def _may_close(guard: StrategyGuardModel, book: Book, real_allowed: bool) -> bool:
        return guard.mode == "AUTOMATIC" and (real_allowed or not _is_real(book))

    def _confirmed(self, sid: UUID, seen: _Seen, now: datetime) -> _Seen:
        for level in seen.safe:
            self._since.pop((sid, level), None)
        sure = {
            level: text
            for level, text in seen.reached.items()
            if now - self._since.setdefault((sid, level), now) >= self.confirm
        }
        return replace(seen, reached=sure)

    def _note_blind(self, name: str, sid: UUID, real: bool, why: str | None, now: datetime) -> None:
        if why is None:
            self._blind.pop(sid, None)
            return
        since, _ = self._blind.get(sid, (now, ""))
        self._blind[sid] = (since, why)
        if now - since >= _BLIND_AFTER:
            self._tell(
                "RISK" if real else "PAPER",
                f"⚠️ {name}: {why} since {_clock(since)}, so its stop loss and target are NOT being watched. "
                "Check the Dhan connection" + (", or watch the trade in the Dhan app." if real else "."),
                f"guard-blind:{sid}:{since:%Y%m%d%H%M}",
            )

    def _acted(self, sid: UUID, task: asyncio.Task[None]) -> None:
        if self._tasks.get(sid) is task:
            del self._tasks[sid]
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error("Watching a strategy failed: %s", reason_of(exc))

    async def _act(
        self, sid: UUID, name: str, seen: _Seen, real_allowed: bool, sent: list[dict[str, Any]], now: datetime
    ) -> None:
        try:
            for entry in sent:
                if now >= self._next_lookup.get(entry["key"], now):
                    wait = 3 if _OPEN <= now.time() < time(16) else 60
                    self._next_lookup[entry["key"]] = now + timedelta(seconds=wait)
                    await self._settle(sid, UUID(entry["key"]))
            level: Level | None = None
            told: list[tuple[str, str]] = []
            async with self._sessions() as session:
                guard = await session.get(StrategyGuardModel, sid)
                strategy = await session.get(StrategyModel, sid)
                if guard is None or strategy is None:
                    return
                book = Book.of(strategy)
                plan = decide(guard, book, seen, self._may_close(guard, book, real_allowed), now)
                over = not watched_legs(book) and not any(leg.pending_action for leg in book.legs)
                changed = plan.alerts != guard.alerts_json or (
                    over and bool(guard.stop_value or guard.target_value or guard.legs_json)
                )
            if changed:
                async with self._changing(sid) as work:
                    plan = decide(
                        work.guard, work.book, seen, self._may_close(work.guard, work.book, real_allowed), now
                    )
                    work.guard.alerts_json = plan.alerts
                    if over and not watched_legs(work.book):  # the next trade starts without old levels
                        work.guard.stop_value = work.guard.target_value = work.guard.margin = None
                        work.guard.legs_json = {}
                    told = plan.tell
                    real, mode = _is_real(work.book), work.guard.mode
                    names = {leg.leg_id: leg_name(leg) for leg in work.book.legs}
                for level_id, text in told:
                    leg_id = _leg_of(level_id)
                    what = f"{name}, {names.get(leg_id, '')}" if leg_id else name
                    off = " Automatic orders with real money are off, so nothing is sent." if mode == "AUTOMATIC" else ""
                    self._tell(
                        "RISK" if real else "PAPER",
                        f"⚠️ {what}: {text[0].lower()}{text[1:]}.{off} Open the app to press Exit now or Keep it.",
                        f"guard:{sid}:{level_id}:{now.isoformat()}",
                    )
            level = plan.close
            if level is None or now < self._retry.get((sid, level.id), (0, now))[1]:
                return
            await self._close(sid, level.id, by_itself=True, seen=seen, real_allowed=real_allowed)
        except LookupError:  # removed meanwhile
            return
        except _TROUBLE as exc:
            logger.warning("Could not check a strategy: %s", reason_of(exc))

    # -------------------------------------------------------------- Closing

    async def _close(
        self, sid: UUID, level_id: str, by_itself: bool, seen: _Seen | None = None, real_allowed: bool = False
    ) -> None:
        """Close what belongs to a level. By itself: at the market, and it is tried again until it is closed."""
        try:
            parts, missing = await self._prepare(sid, level_id, by_itself, seen, real_allowed)
            problems = [
                problem for part in parts if (problem := await self._send(sid, part, by_itself)) is not None
            ]
            if missing:
                problems.append(f"Dhan does not hold {', '.join(missing)}.")
            if problems:
                raise GuardError(" ".join(problems))
            self._retry.pop((sid, level_id), None)
        except _TROUBLE as exc:
            text = next((t for level, t in seen.reached.items() if level.id == level_id), None) if seen else None
            await self._failed(sid, level_id, by_itself, exc, text or "Level reached")
            if not by_itself:
                raise
        finally:
            self._look_now.set()

    def _legs_at(self, level_id: str, book: Book) -> list[StrategyLegSchema]:
        now = self._clock()
        only = _leg_of(level_id)
        return [
            leg
            for leg in watched_legs(book)
            if not leg.pending_action and only in (None, leg.leg_id)
            and _can_trade(leg.contract_id, now)
        ]

    async def _prepare(
        self, sid: UUID, level_id: str, by_itself: bool, seen: _Seen | None, real_allowed: bool
    ) -> tuple[list[_Sent], list[str]]:
        """Mark the legs as being closed. Returns the orders to send, and the legs that Dhan does not hold."""
        now = self._clock()
        async with self._sessions() as session:
            strategy = await session.get(StrategyModel, sid)
            legs = self._legs_at(level_id, Book.of(strategy)) if strategy is not None else []
            others = await intraday_open(session)
        held = {
            contract: await self._hub.main_position(contract) - others.get(contract, 0)
            for contract in {leg.contract_id for leg in legs if leg.placed_mode in REAL}
        }
        paper = [leg.contract_id for leg in legs if leg.placed_mode not in REAL]
        quotes = await self._market.get_contract_quotes(paper, as_of=now) if paper else {}

        parts: list[_Sent] = []
        missing: list[str] = []
        async with self._changing(sid) as work:
            guard, book = work.guard, work.book
            if by_itself:
                plan = decide(guard, book, seen or _Seen(), self._may_close(guard, book, real_allowed), now)
                if plan.close is None or plan.close.id != level_id:
                    return [], []
            lots: dict[str, dict[str, int]] = {}
            for leg in self._legs_at(level_id, book):
                mode, size = str(leg.placed_mode), leg.lots
                if mode in REAL:
                    way = 1 if leg.side == "BUY" else -1
                    size = min(leg.lots, max(0, held.get(leg.contract_id, 0) * way) // leg.lot_size)
                    held[leg.contract_id] = held.get(leg.contract_id, 0) - way * size * leg.lot_size
                    if size < leg.lots:
                        missing.append(leg_name(leg) + (f" completely ({size} of {leg.lots} lots)" if size else ""))
                elif (quote := quotes.get(leg.contract_id)) is None or not quote.is_live:
                    raise GuardError(f"There is no live price to close {leg_name(leg)} at right now.")
                if size:
                    lots.setdefault(mode, {})[leg.leg_id] = size
            if not lots and missing:
                raise _NotHeld(f"Dhan does not hold {', '.join(missing)}, so there is nothing to close.")
            if not lots and not by_itself and not any(leg.pending_action == "EXIT" for leg in book.legs):
                raise GuardError("The market is closed, so it can't be closed now.")
            level = next((x for x in levels_of(guard, book) if x.id == level_id), None)
            before = guard.alerts_json.get(level_id, {})
            text = (seen.reached.get(level) if seen and level else None) or before.get("text") or "Closed by you"
            for mode in sorted(lots, key=lambda m: m not in REAL):
                part = _Sent(uuid.uuid4(), mode, lots[mode], now)
                self._own.add(part.key)
                mark_exit(book, part.lots, part.key)
                parts.append(part)
            if parts:
                new = [
                    {"key": str(p.key), "level": level_id, "mode": p.mode, "at": now.isoformat(), "state": "SENT",
                     "text": text, "by_itself": by_itself}
                    for p in parts
                ]
                guard.exits_json = _trimmed([*guard.exits_json, *new])
                guard.alerts_json = {
                    **guard.alerts_json,
                    level_id: {"state": "EXITING", "at": now.isoformat(), "text": text, "message": "Being closed."},
                }
                book.write(work.strategy)
        return parts, missing

    async def _send(self, sid: UUID, part: _Sent, by_itself: bool) -> str | None:
        """Send one exit and book what it closed. Returns what went wrong."""
        problem: str | None = None
        try:
            if self._clock() - part.at > _SEND_WITHIN:
                raise GuardError("It took too long to send the exit.")
            async with self._sessions() as session:
                strategy = await session.get(StrategyModel, sid)
                book = Book.of(strategy) if strategy is not None else Book([], [], 0)
                legs = [leg for leg in book.legs if is_pending(leg, part.key)]
                whole = all(part.lots[leg.leg_id] >= leg.lots for leg in legs)
                order = BatchOrderRequest(
                    strategy_id=sid,
                    trading_mode=part.mode,  # type: ignore[arg-type]
                    action="SQUARE_OFF_ALL" if whole else "PARTIAL_EXIT",
                    order_type="MARKET" if by_itself or part.mode not in REAL else "LIMIT",
                    legs=[
                        OrderLegInstruction(
                            leg_id=leg.leg_id, contract_id=leg.contract_id, side=closing_side(leg.side),
                            lots=part.lots[leg.leg_id], lot_size=leg.lot_size, product_type=leg.product_type,
                            entry_price=leg.entry_price,
                        )
                        for leg in legs
                    ],
                )
                result = await self._hub.execute(session, order, part.key, self._execution)
            problem = result.message
        except _TROUBLE as exc:
            problem = reason_of(exc)
        done = await self._settle(sid, part.key, sent=True, why=problem)
        if done is None or done.problems:  # an order that only waits is not a problem
            return " ".join(filter(None, (*(f"{p}." for p in (done.problems if done else [])), problem))) or "No answer yet."
        return None

    async def _result(self, mode: str, key: UUID) -> ExecutionResultSchema | None:
        async with self._sessions() as session:
            if mode in ("DHAN_LIVE", "LIVE", "DHAN_SANDBOX", "SANDBOX"):
                return await self._broker.batch_status(session, key)
            row = await session.scalar(select(VirtualOrderModel).where(VirtualOrderModel.idempotency_key == key))
            cached = row.metadata_json.get("cached_result") if row is not None else None
            return ExecutionResultSchema.model_validate(cached) if cached else None

    async def _settle(self, sid: UUID, key: UUID, sent: bool = False, why: str | None = None) -> Applied | None:
        """Bring the strategy in line with one exit. `sent`: the attempt is over, so no order will follow.

        Returns None when nothing was ever sent under this key.
        """
        async with self._sessions() as session:
            guard = await session.get(StrategyGuardModel, sid)
            entry = next((e for e in guard.exits_json if e["key"] == str(key)), None) if guard is not None else None
        if entry is None or entry["state"] != "SENT":
            return Applied(final=True)
        age = self._clock() - datetime.fromisoformat(entry["at"])
        if key not in self._own and age < _SEND_WITHIN:
            return Applied()  # another copy of the server may be sending it right now
        result = await self._result(entry["mode"], key)
        if result is None and not sent and age < _LOST_AFTER:
            return Applied()
        waiting = _waiting_text(result) if result is not None else None
        if waiting is not None and guard is not None:
            shown = guard.alerts_json.get(entry["level"])
            if shown is None or shown.get("message") == waiting:
                return Applied()

        closed = ""
        async with self._changing(sid) as work:
            guard, name = work.guard, work.strategy.name
            exits = [dict(e) for e in guard.exits_json]
            entry = next((e for e in exits if e["key"] == str(key)), None)
            if entry is None or entry["state"] != "SENT":
                return Applied(final=True)
            alerts = {k: dict(v) for k, v in guard.alerts_json.items()}
            alert = alerts.get(entry["level"])
            if result is None:
                release(work.book, key)
                entry["state"] = "LOST"
                done = None
                if not sent:  # the server stopped before it was sent: look at the prices afresh
                    alerts.pop(entry["level"], None)
                elif alert is not None:
                    alert["message"] = why
            else:
                done = apply_exit(work.book, key, result)
                if done.final:
                    entry["state"] = "DONE"
                    guard.exits_done += 1
                    legs = {leg.leg_id for leg in work.book.legs}
                    guard.legs_json = {k: v for k, v in guard.legs_json.items() if k in legs}
                    if alert is not None:
                        alert["message"] = " ".join(f"{p}." for p in done.problems) or None
                    if done.lots and entry.get("by_itself"):
                        closed = f"{entry['text']}. Closed {done.lots} lot(s), result {'-' if done.realized < 0 else '+'}{_rupees(done.realized)}."
                elif alert is not None:
                    alert["message"] = waiting
            if result is None or done is None or done.final:
                work.book.write(work.strategy)
                self._next_lookup.pop(str(key), None)
                self._own.discard(key)
            guard.exits_json, guard.alerts_json = _trimmed(exits), alerts
        if closed:
            self._tell("ORDERS" if entry["mode"] in REAL else "PAPER", f"{name}: {closed}", f"guard-closed:{key}")
        return done

    async def _failed(self, sid: UUID, level_id: str, by_itself: bool, exc: Exception, text: str) -> None:
        why, now = reason_of(exc), self._clock()
        tries, _ = self._retry.get((sid, level_id), (0, now))
        logger.error("An exit of a strategy did not finish: %s", why)
        given_up = by_itself and isinstance(exc, _NotHeld) and tries >= 3
        with contextlib.suppress(LookupError, *_TROUBLE):
            async with self._changing(sid) as work:
                alerts = {k: dict(v) for k, v in work.guard.alerts_json.items()}
                running = any(e["state"] == "SENT" and e["level"] == level_id for e in work.guard.exits_json)
                name, real = work.strategy.name, _is_real(work.book)
                alert = alerts.get(level_id)
                if alert is None and by_itself and not running:  # refused before anything was marked
                    alert = alerts[level_id] = {"state": "EXITING", "at": now.isoformat(), "text": text}
                if alert is not None and not running:
                    if given_up:
                        alert |= {"state": "KEPT", "message": f"{why} Look at the position in the Dhan app."}
                    elif by_itself:
                        alert |= {"state": "EXITING", "message": f"Not closed yet, trying again: {why}"}
                    else:
                        alert |= {"state": _asking(work.guard.mode), "message": why}
                work.guard.alerts_json = alerts
            if by_itself:
                self._retry[sid, level_id] = (tries + 1, now + timedelta(seconds=min(20, 5 * 2**tries)))
                if given_up:
                    self._retry.pop((sid, level_id), None)
                if given_up or tries >= 1:  # the first retry often settles it
                    again = "Nothing more is sent." if given_up else "It is tried again every few seconds."
                    self._tell(
                        "RISK" if real else "PAPER",
                        f"⚠️ {name} is not closed yet: {why} {again}",
                        f"guard-stuck:{sid}:{level_id}:{now:%Y%m%d%H}:{given_up}",
                    )

    # ---------------------------------------------------- Exits of a screen

    async def claim(self, req: BatchOrderRequest, key: UUID) -> bool:
        """A screen closes legs of a saved strategy. Refused where the app is closing them or has closed them.

        True when the legs are marked now, and `settle` must follow.
        """
        if req.action not in EXIT_ACTIONS or req.strategy_id is None:
            return False
        async with self._sessions() as session:
            if await session.get(StrategyGuardModel, req.strategy_id) is None:
                return False
            if await session.get(StrategyModel, req.strategy_id) is None:
                return False
        now = self._clock()
        async with self._changing(req.strategy_id) as work:
            guard, book = work.guard, work.book
            if any(e["key"] == str(key) for e in guard.exits_json) or any(c.exit_key == key for c in book.closed):
                return True  # the same request again
            sent = {e["key"] for e in guard.exits_json if e["state"] == "SENT"}
            lots: dict[str, int] = {}
            for wanted in req.legs:
                leg = book.leg(wanted.leg_id)
                closed = any(c.leg_id == wanted.leg_id and c.exit_key is not None for c in book.closed)
                if leg is None:
                    if closed:
                        raise GuardError("This option is closed already. Open the strategy again to see it.")
                    continue
                if leg.pending_action == "EXIT" and str(leg.pending_key) in sent:
                    raise GuardError(f"{leg_name(leg)} is being closed right now, so nothing more was sent.")
                if closed and wanted.lots > leg.lots:
                    raise GuardError(f"Only {leg.lots} lot(s) of {leg_name(leg)} are still open. Open the strategy again.")
                lots[leg.leg_id] = min(wanted.lots, leg.lots)
            if not lots:
                return False
            mark_exit(book, lots, key)
            book.write(work.strategy)
            entry = {"key": str(key), "level": BY_USER, "mode": req.trading_mode, "at": now.isoformat(),
                     "state": "SENT", "text": "Closed by you"}
            guard.exits_json = _trimmed([*guard.exits_json, entry])
        self._own.add(key)
        return True

    async def settle(self, strategy_id: UUID, key: UUID) -> None:
        """After an exit of a screen. What is not final yet is followed by the loop."""
        try:
            await self._settle(strategy_id, key, sent=True)
        except (LookupError, *_TROUBLE) as exc:
            logger.warning("An exit is booked a little later: %s", reason_of(exc))
        self._look_now.set()

    async def exit_now(self, strategy_id: UUID, level_id: str) -> None:
        """The button of the alarm: one click, at the same price limits as a square-off."""
        async with self._sessions() as session:
            strategy = await session.get(StrategyModel, strategy_id)
            guard = await session.get(StrategyGuardModel, strategy_id)
            if strategy is None or guard is None:
                raise LookupError("This strategy is not saved any more.")
            if any(e["state"] == "SENT" and e["level"] == level_id for e in guard.exits_json):
                return  # a second click
            if level_id not in {level.id for level in levels_of(guard, Book.of(strategy))}:
                raise GuardError("Nothing is open at this level any more.")
        await self._close(strategy_id, level_id, by_itself=False)

    async def keep(self, strategy_id: UUID, level_id: str) -> None:
        """Not now. It rings again only after the price was on the safe side."""
        async with self._changing(strategy_id) as work:
            alerts = {k: dict(v) for k, v in work.guard.alerts_json.items()}
            if (alert := alerts.get(level_id)) is not None and alert["state"] in ("RINGING", "REACHED"):
                alert |= {"state": "KEPT", "message": None}
                work.guard.alerts_json = alerts
        self._look_now.set()

    # ------------------------------------------------------------- Settings

    async def change(self, strategy_id: UUID, req: GuardUpdate) -> None:
        async with self._sessions() as session:
            strategy = await session.get(StrategyModel, strategy_id)
            if strategy is None:
                raise LookupError("This strategy is not saved any more.")
            book = Book.of(strategy)
        now = self._clock()
        legs = watched_legs(book)
        if not legs:
            raise GuardError("This strategy has no open trade to watch. Practice trades are not watched.")
        quotes = await self._market.get_contract_quotes(sorted({leg.contract_id for leg in legs}), as_of=now)
        prices = {c: q.ltp for c, q in quotes.items() if q.ltp > 0}
        sent = req.model_fields_set
        margin = None
        if any(level is not None and level.unit == "PCT" for level in (req.stop, req.target)):
            margin = await self._margin_of(legs, quotes, now)

        async with self._changing(strategy_id, create=True) as work:
            guard, book = work.guard, work.book
            before = {level.id: level for level in levels_of(guard, book)}
            if margin is not None:
                guard.margin = margin
            if "stop" in sent:
                guard.stop_value, guard.stop_unit = _parts(req.stop)
            if "target" in sent:
                guard.target_value, guard.target_unit = _parts(req.target)
            if "stop" in sent or "target" in sent:
                self._check_whole(guard, result_now(book, prices), sent)
            if req.legs:
                own = dict(guard.legs_json)
                for leg_id, levels in req.legs.items():
                    leg = book.leg(leg_id)
                    if leg is None or leg not in watched_legs(book):
                        raise GuardError("This option is not open any more.")
                    if at_dhan(leg):
                        raise GuardError(f"Dhan watches the stop and target of {leg_name(leg)}. Change them in the Dhan app.")
                    _check_leg(leg, levels.stop, levels.target, prices.get(leg.contract_id))
                    own[leg_id] = {k: v for k, v in levels.model_dump().items() if v is not None}
                guard.legs_json = {k: v for k, v in own.items() if v}

            after = {level.id: level for level in levels_of(guard, book)}
            alerts = {k: v for k, v in guard.alerts_json.items() if before.get(k) == after.get(k)}
            if req.mode is not None and req.mode != guard.mode:
                if not req.confirmed:
                    raise GuardError("Confirm the change of the mode first.")
                live = {c: q for c, q in quotes.items() if q.is_live and q.ltp > 0}
                if req.mode == "AUTOMATIC" and look_at(guard, book, live, now).reached:
                    raise GuardError(
                        "A level is reached right now, so it would close at once. Press Exit now, or change the level first."
                    )
                guard.mode = req.mode
                alerts = {k: v for k, v in alerts.items() if v["state"] == "EXITING"}
            guard.alerts_json = alerts
            for level in before.keys() - {k for k, v in after.items() if v == before.get(k)}:
                self._retry.pop((strategy_id, level), None)
        self._look_now.set()

    @staticmethod
    def _check_whole(guard: StrategyGuardModel, result: float | None, sent: Iterable[str]) -> None:
        stop = _in_rupees(guard.stop_value, guard.stop_unit, guard.margin)
        target = _in_rupees(guard.target_value, guard.target_unit, guard.margin)
        if result is None:
            return
        if "stop" in sent and stop is not None and result <= -stop:
            raise GuardError(f"The loss is {_rupees(result)} already. Choose a larger stop loss.")
        if "target" in sent and target is not None and result >= target:
            raise GuardError(f"The profit is {_rupees(result)} already. Choose a higher target.")

    async def _margin_of(
        self, legs: list[StrategyLegSchema], quotes: dict[str, LegQuoteSchema], now: datetime
    ) -> float:
        spot = next((q.forward_price for q in quotes.values() if q.forward_price > 0), 0.0)
        found = None
        if spot:
            found = await self._margin.estimate_margin(
                [
                    PayoffLeg(
                        leg_id=leg.leg_id, symbol=leg.symbol, expiry=leg.expiry, option_type=leg.option_type,
                        side=leg.side, lots=leg.lots, lot_size=leg.lot_size, entry_price=leg.entry_price,
                        entry_iv=leg.entry_iv, strike=leg.strike, forward_at_base=leg.forward_at_base,
                        exchange=leg.exchange,  # type: ignore[arg-type]
                    )
                    for leg in legs
                    if leg.placed_mode in REAL or not any(x.placed_mode in REAL for x in legs)
                ],
                spot,
                now,
            )
        if found is None or found.total_margin <= 0:
            raise GuardError("The margin is not known right now. Enter the level in rupees.")
        return round(found.total_margin, 2)

    # --------------------------------------------------------------- Showing

    async def state(self, session: AsyncSession) -> GuardsStateSchema:
        allowed = await automatic_real(session)
        rows = (
            await session.execute(
                select(StrategyModel, StrategyGuardModel).outerjoin(
                    StrategyGuardModel, StrategyModel.id == StrategyGuardModel.strategy_id
                )
            )
        ).all()
        shown = [s for strategy, guard in rows if (s := self._show(strategy, guard, allowed)) is not None]
        return GuardsStateSchema(automatic_real=allowed, guards=shown)

    def _show(
        self, strategy: StrategyModel, guard: StrategyGuardModel | None, allowed: bool
    ) -> StrategyGuardSchema | None:
        book = Book.of(strategy)
        legs = watched_legs(book)
        if not legs and (guard is None or not guard.exits_done):
            return None
        real = _is_real(book)
        if guard is None:
            return StrategyGuardSchema(
                strategy_id=strategy.id, name=strategy.name, real=real, mode="ASSISTED", asks_first=False,
                legs=[_shown(leg, {}) for leg in legs], alerts=[], exits=0,
            )
        blind = self._blind.get(strategy.id)
        names = {leg.leg_id: leg_name(leg) for leg in legs}
        alerts = []
        for level_id, alert in guard.alerts_json.items():
            leg_id = _leg_of(level_id)
            if leg_id is None or leg_id in names:
                alerts.append(GuardAlertSchema(
                    level=level_id, kind="stop" if level_id.endswith("stop") else "target", state=alert["state"],
                    leg_id=leg_id, name=names[leg_id] if leg_id else strategy.name, text=alert["text"],
                    at=aware(datetime.fromisoformat(alert["at"])), message=alert.get("message"),
                ))

        def level(value: float | None, unit: str) -> GuardLevelSchema | None:
            rupees = _in_rupees(value, unit, guard.margin)
            return GuardLevelSchema(value=value, unit=unit, rupees=rupees) if value and rupees else None  # type: ignore[arg-type]

        return StrategyGuardSchema(
            strategy_id=strategy.id,
            name=strategy.name,
            real=real,
            mode=guard.mode,  # type: ignore[arg-type]
            asks_first=guard.mode == "AUTOMATIC" and real and not allowed,
            stop=level(guard.stop_value, guard.stop_unit),
            target=level(guard.target_value, guard.target_unit),
            margin=guard.margin,
            legs=[_shown(leg, guard.legs_json.get(leg.leg_id) or {}) for leg in legs],
            alerts=alerts,
            blind=f"{blind[1]} since {_clock(blind[0])}" if blind is not None else None,
            exits=guard.exits_done,
        )


def _shown(leg: StrategyLegSchema, levels: dict[str, float]) -> GuardLegSchema:
    return GuardLegSchema(
        leg_id=leg.leg_id, contract_id=leg.contract_id, side=leg.side, lots=leg.lots, at_dhan=at_dhan(leg), **levels
    )


def _trimmed(exits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    old = [e for e in exits if e["state"] != "SENT"][:-_KEEP_EXITS]
    return [e for e in exits if e not in old]


def _parts(level: GuardLevel | None) -> tuple[float | None, str]:
    return (None, "INR") if level is None else (level.value, level.unit)


def _check_leg(leg: StrategyLegSchema, stop: float | None, target: float | None, price: float | None) -> None:
    """A level on the wrong side would close the option at once."""
    way, name = (1 if leg.side == "BUY" else -1), leg_name(leg)
    lower, higher = ("below", "above") if way > 0 else ("above", "below")
    if stop is not None and target is not None and (target - stop) * way <= 0:
        raise GuardError(f"{name} is {'bought' if way > 0 else 'sold'}: its target must be {higher} its stop loss.")
    if price is None:
        return
    if stop is not None and (price - stop) * way <= 0:
        raise GuardError(f"The stop loss of {name} must be {lower} the price now ({_price(price)}).")
    if target is not None and (target - price) * way <= 0:
        raise GuardError(f"The target of {name} must be {higher} the price now ({_price(price)}).")


def _waiting_text(result: ExecutionResultSchema) -> str | None:
    """How far an order is that can still fill."""
    fills = [f for f in result.fills if not f.is_parent]
    if all(f.status in FINAL_STATUSES for f in fills):
        return None if all(f.price_known or not f.filled_qty for f in fills) else "Closed. Dhan has not sent the price yet."
    done, asked = sum(f.filled_qty for f in fills), sum(f.quantity for f in fills)
    return f"Waiting at Dhan: {done} of {asked} closed."
