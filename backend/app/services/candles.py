"""Candles of an index or a share for the live charts: 5 seconds, 1 minute and 5 minutes.

Dhan has nothing shorter than a minute, so the 5-second bars are built here from its live prices and
saved. A bar is [start in unix seconds, open, high, low, close]. Without prices there is no bar.
"""

from __future__ import annotations

import asyncio
import time
from bisect import bisect_left
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as day_time
from itertools import groupby

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.calendar import IST
from app.core.contracts import build_spot_contract_id
from app.db.models import SecondCandlesModel

Bar = list[float]  # [t, open, high, low, close]; t is a whole number
AskMinutes = Callable[[str, date, date], Awaitable[list[Bar] | None]]

STEP_S = 5
KEEP_DAYS = 20
_MINUTES_KEPT_S = 60.0  # Dhan is asked for the same symbol once a minute at most
_LIVE_WITHIN_S = 15.0
_EARLIER_BARS = 360  # half an hour of the day before, so that the chart is not empty at the open
_SYMBOLS_KEPT = 12


def _midnight(day: date) -> int:
    return int(datetime.combine(day, day_time(), tzinfo=IST).timestamp())


def _start(bar: Bar) -> float:
    return bar[0]


def group(bars: Iterable[Bar], seconds: int) -> list[Bar]:
    """Longer bars out of shorter ones."""
    out: list[Bar] = []
    for bar in bars:
        start = bar[0] // seconds * seconds
        if out and out[-1][0] == start:
            last = out[-1]
            last[2], last[3], last[4] = max(last[2], bar[2]), min(last[3], bar[3]), bar[4]
        else:
            out.append([start, *bar[1:]])
    return out


def _after(bars: list[Bar], since: int | None, seconds: int) -> list[Bar]:
    """The bars from `since` on, with the one it falls into: that one is still changing."""
    return bars if since is None else bars[bisect_left(bars, since // seconds * seconds, key=_start) :]


class SecondBars:
    """Today's 5-second bars, in memory."""

    def __init__(self) -> None:
        self.day: date | None = None
        self.bars: dict[str, list[Bar]] = {}
        self.unsaved: set[tuple[str, int]] = set()  # symbol and minute

    def start_day(self, day: date) -> None:
        if day != self.day:
            self.day = day
            self.bars = {}

    def add(self, symbol: str, price: float, now: datetime) -> None:
        self.start_day(now.date())
        t = int(now.timestamp()) // STEP_S * STEP_S
        bars = self.bars.setdefault(symbol, [])
        if bars and bars[-1][0] >= t:
            last = bars[-1]
            last[2], last[3], last[4] = max(last[2], price), min(last[3], price), price
        else:
            bars.append([t, price, price, price, price])
        self.unsaved.add((symbol, int(bars[-1][0]) // 60 * 60))

    def put_back(self, symbol: str, saved: list[Bar]) -> None:
        """Bars from before a restart. What has come in since then counts more."""
        both = {b[0]: b for b in saved} | {b[0]: b for b in self.bars.get(symbol, [])}
        self.bars[symbol] = [both[t] for t in sorted(both)]


@dataclass
class _Minutes:
    """Dhan's 1-minute candles of the last two trading days."""

    bars: list[Bar] = field(default_factory=list)
    day: date | None = None
    asked: float = float("-inf")  # monotonic
    fetched: float = 0.0  # unix seconds
    task: asyncio.Task[None] | None = None


class CandleService:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], seconds: SecondBars, ask_minutes: AskMinutes
    ) -> None:
        self._sessions = sessions
        self._seconds = seconds
        self._ask_minutes = ask_minutes
        self._minutes: dict[str, _Minutes] = {}
        self._earlier: dict[str, tuple[date, list[Bar]]] = {}
        self._restored: date | None = None
        self._tidied: date | None = None
        self._lock = asyncio.Lock()

    # --- What the page asks for ---

    async def read(self, symbol: str, since: int | None) -> tuple[bool, list[Bar], list[Bar], list[Bar]]:
        from app.services.market_schedule import get_market_schedule

        now = datetime.now(IST)
        self._seconds.start_day(now.date())
        history = await self._dhan_minutes(symbol, now)
        # What is saved matters only for a whole answer: a page that asks for the rest has it already.
        before = await self._earlier_bars(symbol, now.date()) if since is None else []
        today = self._seconds.bars.get(symbol, [])
        is_open = get_market_schedule().is_market_open_at(now)[0]
        live = bool(is_open and today and now.timestamp() - today[-1][0] < _LIVE_WITHIN_S)

        # Dhan's own candles first. The newest minutes, which it does not have yet, from the live prices.
        from_bar = None if since is None else since // 300 * 300
        known_until = history[-1][0] + 60 if history else 0
        fresh = today[bisect_left(today, max(known_until, from_bar or 0), key=_start) :]
        minutes = _after(history, from_bar, 60) + group(fresh, 60)
        seconds = _after(today, since, STEP_S)
        if before:
            seconds = (before[-_EARLIER_BARS:] if today else before) + seconds
        return live, seconds, _after(minutes, since, 60), group(minutes, 300)

    async def _earlier_bars(self, symbol: str, today: date) -> list[Bar]:
        """The last saved day before today."""
        known = self._earlier.get(symbol)
        if known is None or known[0] != today:
            row = SecondCandlesModel
            async with self._sessions() as session:
                newest = await session.scalar(
                    select(func.max(row.minute)).where(row.symbol == symbol, row.minute < _midnight(today))
                )
                bars: list[Bar] = []
                if newest is not None:
                    day = _midnight(datetime.fromtimestamp(newest, IST).date())
                    rows = await session.execute(
                        select(row.minute, row.bars)
                        .where(row.symbol == symbol, row.minute >= day, row.minute <= newest)
                        .order_by(row.minute)
                    )
                    bars = [[minute + s, *prices] for minute, saved in rows for s, *prices in saved]
            known = (today, bars)
            while len(self._earlier) >= _SYMBOLS_KEPT:
                self._earlier.pop(next(iter(self._earlier)))
            self._earlier[symbol] = known
        return known[1]

    async def _dhan_minutes(self, symbol: str, now: datetime) -> list[Bar]:
        from app.services.market_schedule import get_market_schedule

        sched = get_market_schedule()
        close = sched.last_session_close_at(now)  # now, while the market is open
        kept = self._minutes.get(symbol)
        if kept is None:
            while len(self._minutes) >= _SYMBOLS_KEPT:
                self._minutes.pop(next(iter(self._minutes)))
            kept = self._minutes[symbol] = _Minutes()
        whole = kept.day == close.date() and kept.fetched > close.timestamp() + 90
        if not whole and kept.task is None and time.monotonic() - kept.asked >= _MINUTES_KEPT_S:
            before = close.date() - timedelta(days=1)
            for _ in range(15):
                if sched.is_trading_day(before):
                    break
                before -= timedelta(days=1)
            kept.asked = time.monotonic()
            kept.task = asyncio.create_task(self._ask(kept, symbol, before, close.date()))
        if kept.task is not None and not kept.bars:
            await asyncio.shield(kept.task)  # the first time; later the page gets what is there
        return kept.bars

    async def _ask(self, kept: _Minutes, symbol: str, first: date, last: date) -> None:
        try:
            asked_at = time.time()
            bars = await self._ask_minutes(symbol, first, last)
            if bars:
                # A minute that is not over yet still changes.
                kept.bars = [b for b in bars if b[0] + 60 <= asked_at]
                kept.day, kept.fetched = last, asked_at
        finally:
            kept.task = None

    # --- Saving ---

    async def restore(self) -> None:
        """Today's bars from before a restart."""
        today = datetime.now(IST).date()
        if self._restored == today:
            return
        row = SecondCandlesModel
        async with self._sessions() as session:
            found = await session.execute(
                select(row.symbol, row.minute, row.bars)
                .where(row.minute >= _midnight(today))
                .order_by(row.symbol, row.minute)
            )
            rows = found.all()
        self._seconds.start_day(today)
        for symbol, minutes in groupby(rows, key=lambda r: r[0]):
            self._seconds.put_back(
                symbol, [[minute + s, *prices] for _, minute, saved in minutes for s, *prices in saved]
            )
        self._restored = today

    async def save(self, everything: bool = False) -> None:
        """Store the minutes that are over, or all of them before the server stops."""
        async with self._lock:
            await self.restore()  # first: a minute from before a restart must not be replaced by its rest
            now = datetime.now(IST)
            due = {k for k in self._seconds.unsaved if everything or k[1] + 60 <= now.timestamp()}
            async with self._sessions() as session:
                for symbol, minute in sorted(due):
                    bars = self._seconds.bars.get(symbol, [])
                    first = bisect_left(bars, minute, key=_start)
                    last = bisect_left(bars, minute + 60, key=_start)
                    if first < last:
                        saved = [[int(b[0]) - minute, *b[1:]] for b in bars[first:last]]
                        await session.merge(SecondCandlesModel(symbol=symbol, minute=minute, bars=saved))
                if self._tidied != now.date():
                    too_old = _midnight(now.date() - timedelta(days=KEEP_DAYS))
                    await session.execute(delete(SecondCandlesModel).where(SecondCandlesModel.minute < too_old))
                await session.commit()
            self._tidied = now.date()
            self._seconds.unsaved -= due


def spot_symbol(contract_id: str) -> str | None:
    """The symbol, if this is an index or a share itself and not one of its contracts."""
    parts = contract_id.split(":")
    return parts[1] if len(parts) == 3 and build_spot_contract_id(parts[1]) == contract_id else None
