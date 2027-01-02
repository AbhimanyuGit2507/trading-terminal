"""Keeps an answer ready for every big button, so that no time is lost when one is pressed.

Once a second while the market is open: which options, at what price, how wide the gap between the buying and the
selling price is, where the index is going, and whether the margin is enough. The signals are only shown and
recorded; how an order is sent does not depend on them yet (see practice.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, date

from sqlalchemy.exc import SQLAlchemyError

from app.core.calendar import round_to_tick, tick_of
from app.core.contracts import contract_name
from app.quant.mock_chain import MockChainData
from app.schemas.domain import IntradayPress, LegQuoteSchema
from app.schemas.ready import Decision, PracticeSchema, ReadyLegSchema, ReadyPlanSchema, ReadySchema
from app.services.app_settings import read_setting, write_setting
from app.services.intraday import IntradayDesk
from app.services.intraday_base import IntradayError, reason_of
from app.services.intraday_runs import Move
from app.services.practice import Collector
from app.services.smart_order import gap, is_wide, start_price, worst

logger = logging.getLogger(__name__)

_KEY = "ready_watch_v1"
_BUTTONS = ("UP", "DOWN", "SIDEWAYS")
_ROOM_PCT = 2.0
_MARGIN_EVERY_S = 20.0

_LOOK_BACK_S = 30
_UP_TO = 10  # options that are streamed and recorded


class Trail:
    """The last half minute of one option, or of the index."""

    def __init__(self) -> None:
        self.points: deque[tuple[float, float, float]] = deque(maxlen=90)  # when, middle price, index

    def add(self, at: float, price: float, spot: float) -> None:
        self.points.append((at, price, spot))

    def moved(self, now: float, seconds: float, price: float) -> float | None:
        """How far it moved in this time. None without a price from then."""
        old = [p for p in self.points if now - p[0] >= seconds]
        return price - old[-1][1] if old and now - old[-1][0] <= seconds + 5 else None

    def fair(self, now: float, delta: float, spot: float) -> float | None:
        """Its average lately, each price moved along with the index since then."""
        lately = [price + delta * (spot - then) for at, price, then in self.points if now - at <= _LOOK_BACK_S]
        return sum(lately) / len(lately) if len(lately) >= 5 else None


def decide_way(side: str, quote: LegQuoteSchema, move_5s: float | None, fair: float | None, wide: bool) -> Decision:
    """FAST: the price is running away. WAIT: it is likely to get better. NORMAL: neither is clear."""
    width = gap(quote)
    if width is None:
        return "NORMAL"
    way = 1 if side == "BUY" else -1
    against = quote.delta * (move_5s or 0) * way  # what the last seconds did to this price
    if against > width / 2:
        return "FAST"
    middle = (quote.bid + quote.ask) / 2
    if wide or against < -width / 2 or (fair is not None and (middle - fair) * way > width / 4):
        return "WAIT"
    return "NORMAL"


def _round(value: float | None, contract_id: str) -> float | None:
    return None if value is None else round(round_to_tick(value, tick_of(contract_id)), 2)


class ReadyPlans:
    def __init__(
        self, desk: IntradayDesk, collector: Collector, funds: Callable[[], Awaitable[float | None]], look_every_s: float = 1.0
    ) -> None:
        self._desk, self._collector, self._funds = desk, collector, funds
        self._every = look_every_s
        self._watch: IntradayPress | None = None
        self._asked = 0.0
        self._last: tuple[float, str, ReadySchema] | None = None
        self._trails: dict[str, Trail] = {}
        self._margins: dict[tuple[object, ...], tuple[float, float | None]] = {}
        self._asking: set[tuple[object, ...]] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._have: tuple[float, float | None] = (0.0, None)
        self._saved: str | None = None
        self._working = asyncio.Lock()

    @staticmethod
    def _name(req: IntradayPress) -> str:
        return req.model_dump_json(exclude={"id", "button"})

    async def get(self, req: IntradayPress) -> ReadySchema:
        """For the page. Keeps being worked out from now on."""
        self._watch, self._asked = req, time.monotonic()
        name = self._name(req)
        if self._last is None or self._last[1] != name or time.monotonic() - self._last[0] > self._every * 2.5:
            await self._refresh(req)
        assert self._last is not None
        return self._last[2]

    async def _refresh(self, req: IntradayPress) -> None:
        async with self._working:
            name = self._name(req)
            if self._last is None or self._last[1] != name or time.monotonic() - self._last[0] > self._every * 0.5:
                self._last = (time.monotonic(), name, await self._work_out(req))

    async def tick(self) -> None:
        """One round of the loop."""
        now = self._desk.now()
        if not self._desk.levels._is_open(now):
            self._desk.also_stream = set()
            await self._collector.end_of_day(now)
            return
        if self._watch is None:
            await self._restore(now.date())
        if self._watch is None:
            return
        if self._watch.expiry < now.date():
            self._watch = None
            return
        try:
            await self._refresh(self._watch)
        finally:
            await self._collector.save_full()
        await self._remember(self._watch)

    async def _restore(self, today: date) -> None:
        """After a restart: what the page showed last, so that the collecting goes on."""
        async with self._desk.sessions() as session:
            saved = await read_setting(session, _KEY)
        with contextlib.suppress(ValueError):
            if saved and date.fromisoformat(str(saved.get("expiry"))) >= today:
                self._watch = IntradayPress(**{**saved, "id": uuid.uuid4(), "button": "UP"})

    async def _remember(self, req: IntradayPress) -> None:
        name = self._name(req)
        if name != self._saved:
            async with self._desk.sessions() as session:
                await write_setting(session, _KEY, req.model_dump(mode="json", exclude={"id", "button", "account_ids"}))
                await session.commit()
            self._saved = name

    # --------------------------------------------------------- One working out

    async def _work_out(self, req: IntradayPress) -> ReadySchema:
        now, clock = self._desk.now(), time.monotonic()
        is_open = self._desk.levels._is_open(now)
        try:
            chain = await (self._desk.chain_now(req.symbol, req.expiry) if is_open else self._desk.last_chain(req.symbol, req.expiry))
        except IntradayError as exc:
            sorry = ReadyPlanSchema(text=reason_of(exc).replace(", so nothing was sent", ""), legs=[], possible=False)
            return ReadySchema(
                at=now.astimezone(UTC), live=False, spot=None, move_5s=None, move_30s=None, plans=dict.fromkeys(_BUTTONS, sorry)  # type: ignore[arg-type]
            )
        spot = chain.spot
        index = self._trails.setdefault(f"spot:{req.symbol}", Trail())
        move_5s, move_30s = (index.moved(clock, s, spot) if is_open else None for s in (5, 30))
        if is_open:
            index.add(clock, spot, spot)
        plans: dict[str, ReadyPlanSchema] = {}
        seen: dict[str, LegQuoteSchema] = {}
        chains = {(req.symbol, req.expiry): chain}
        for button in _BUTTONS:
            press = req.model_copy(update={"button": button, "id": uuid.uuid4(), "boost": req.boost and button != "SIDEWAYS"})
            try:
                plans[button] = await self._one(press, chains, move_5s, is_open, seen, clock)
            except (IntradayError, LookupError) as exc:
                plans[button] = ReadyPlanSchema(text=reason_of(exc).replace(" Nothing was sent.", ""), legs=[], possible=False)
        if is_open:
            self._desk.also_stream = set(list(seen)[:_UP_TO])
            for contract_id, quote in list(seen.items())[:_UP_TO]:
                if gap(quote) is not None:
                    self._trails.setdefault(contract_id, Trail()).add(clock, (quote.bid + quote.ask) / 2, spot)
                    self._collector.add(contract_id, now, quote, spot, self._desk.book_of(contract_id))
        self._trails = {k: t for k, t in self._trails.items() if t.points and clock - t.points[-1][0] < 120}
        return ReadySchema(
            at=now.astimezone(UTC),
            live=is_open,
            spot=spot,
            move_5s=None if move_5s is None else round(move_5s, 2),
            move_30s=None if move_30s is None else round(move_30s, 2),
            plans=plans,  # type: ignore[arg-type]
        )

    async def _one(
        self,
        press: IntradayPress,
        chains: dict[tuple[str, date], MockChainData],
        move_5s: float | None,
        is_open: bool,
        seen: dict[str, LegQuoteSchema],
        clock: float,
    ) -> ReadyPlanSchema:
        moves, rows = await self._desk.runs.look_ahead(press)
        legs: list[ReadyLegSchema] = []
        notes: list[str] = []
        margin_for: list[tuple[str, str, int, float]] = []
        for move in moves:
            key = (move.run.symbol, move.run.expiry)
            if key not in chains and move.opening:
                chains[key] = await (self._desk.chain_now(*key) if is_open else self._desk.last_chain(*key))
            chosen, said = await self._desk.runs.strikes(rows, move, press, chains[key]) if move.opening else ([], [])
            notes += said
            what = [(t.contract_id, "SELL" if t.side == "BUY" else "BUY", self._open_lots(t), True) for t in move.closing]
            what += [(leg.contract_id, leg.side, leg.lots, False) for leg in chosen]
            quotes = await self._desk.quotes_or_last([c for c, *_ in what], chains.get(key))
            seen |= quotes
            for contract_id, side, lots, closes in what:
                legs.append(self._leg(contract_id, side, lots, closes, quotes.get(contract_id), move_5s, chains.get(key), clock))
            margin_for += self._after(move, [(c, s, n * self._desk.lot_size(c), quotes[c].ltp if c in quotes else 0) for c, s, n, closes in what if not closes])
        if not legs:
            return ReadyPlanSchema(text=f"{press.button} is running", legs=[], possible=False)
        decisions = [leg.decision for leg in legs if leg.decision]
        decision: Decision | None = "FAST" if "FAST" in decisions else "WAIT" if "WAIT" in decisions else "NORMAL" if decisions else None
        margin, enough = self._margin(press, margin_for, moves, clock) if is_open and margin_for else (None, None)
        return ReadyPlanSchema(
            text=self._text(legs, decision, is_open),
            legs=legs,
            decision=decision if is_open else None,
            notes=notes,
            margin=margin,
            enough=enough,
        )

    @staticmethod
    def _open_lots(trade: object) -> int:
        filled = trade.filled_quantity - trade.closed_quantity - trade.outside_quantity  # type: ignore[attr-defined]
        return max(1, filled // trade.lot_size)  # type: ignore[attr-defined]

    @staticmethod
    def _after(move: Move, new: list[tuple[str, str, int, float]]) -> list[tuple[str, str, int, float]]:
        staying = [(t.contract_id, t.side, t.filled_quantity - t.closed_quantity, float(t.entry_price or 0)) for t in move.staying]
        return [s for s in staying if s[2] > 0] + new

    def _leg(
        self,
        contract_id: str,
        side: str,
        lots: int,
        closes: bool,
        quote: LegQuoteSchema | None,
        move_5s: float | None,
        chain: MockChainData | None,
        clock: float,
    ) -> ReadyLegSchema:
        width, fair, first, limit, decision = gap(quote), None, None, None, None
        if quote is not None:
            first = start_price(quote)
            limit = None if closes else worst(side, first, _ROOM_PCT)
            trail = self._trails.get(contract_id)
            fair = trail.fair(clock, quote.delta, chain.spot) if trail is not None and chain is not None else None
            decision = decide_way(side, quote, move_5s, fair, is_wide(quote, tick_of(contract_id)))
        return ReadyLegSchema(
            contract_id=contract_id,
            name=contract_name(contract_id),
            side=side,  # type: ignore[arg-type]
            lots=lots,
            closes=closes,
            bid=quote.bid if quote and quote.bid > 0 else None,
            ask=quote.ask if quote and quote.ask > 0 else None,
            gap=None if width is None else round(width, 2),
            fair=None if fair is None else round(fair, 2),
            first_price=_round(first, contract_id),
            limit_price=_round(limit, contract_id),
            decision=decision,
        )

    @staticmethod
    def _text(legs: list[ReadyLegSchema], decision: Decision | None, is_open: bool) -> str:
        def one(leg: ReadyLegSchema) -> str:
            name = " ".join(leg.contract_id.split(":")[3:])
            price = f" at ₹{leg.first_price:g}" if leg.first_price else ""
            return f"{leg.side.lower()} {name}{f' × {leg.lots}' if leg.lots > 1 else ''}{price}"

        first = [leg for leg in legs if leg.closes]
        then = [leg for leg in legs if not leg.closes]
        text = "; ".join(
            [*(["closes " + ", ".join(" ".join(x.contract_id.split(":")[3:]) for x in first)] if first else []), *([", ".join(map(one, then))] if then else [])]
        )
        if not is_open:
            return f"At the last prices: {text}"
        gaps = [leg.gap for leg in legs if leg.gap is not None]
        says = {"FAST": "moving fast", "WAIT": "better wait a moment", "NORMAL": "normal steps", None: "no price"}[decision]
        return f"Ready: {text}{f', gap ₹{max(gaps):g}' if gaps else ''}, {says}"

    # ------------------------------------------------------------------ Margin

    def _margin(
        self, press: IntradayPress, held: list[tuple[str, str, int, float]], moves: list[Move], clock: float
    ) -> tuple[float | None, bool | None]:
        """The last answers; new ones are asked for in the background."""
        key = (press.symbol, tuple(sorted((c, s, q) for c, s, q, _ in held)))
        known = self._margins.get(key)
        if (known is None or clock - known[0] > _MARGIN_EVERY_S) and key not in self._asking:
            self._asking.add(key)
            self._start(self._ask_margin(key, press.symbol, held))
        real = press.trading_mode == "DHAN_LIVE"
        if real and clock - self._have[0] > _MARGIN_EVERY_S:
            self._have = (clock, self._have[1])
            self._start(self._ask_funds())
        needed = known[1] if known else None
        if not real or needed is None or self._have[1] is None:
            return needed, None
        return needed, self._have[1] + sum(m.run.margin or 0 for m in moves if m.closing or m.staying) >= needed

    def _start(self, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ask_margin(self, key: tuple[object, ...], symbol: str, held: list[tuple[str, str, int, float]]) -> None:
        total: float | None = None
        try:
            total = await self._desk.runs.margin_of(symbol, held)
        except Exception as exc:  # noqa: BLE001 - only for the screen
            logger.info("The margin is not known: %s", reason_of(exc))
        finally:
            self._asking.discard(key)
            self._margins = {k: v for k, v in self._margins.items() if time.monotonic() - v[0] < 120}
            self._margins[key] = (time.monotonic(), total)

    async def _ask_funds(self) -> None:
        try:
            self._have = (time.monotonic(), await self._funds())
        except Exception as exc:  # noqa: BLE001 - only for the screen
            logger.info("The available money is not known: %s", reason_of(exc))

    async def practice(self) -> PracticeSchema:
        return await self._collector.show()

    async def close(self) -> None:
        with contextlib.suppress(SQLAlchemyError, OSError):
            await self._collector.save_all()


