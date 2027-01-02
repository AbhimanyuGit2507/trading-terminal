"""Collects the prices of the options that the buttons would trade, and practises on them without any order.

Collect: every second the best buying and selling price, the index and how much is wanted and offered. Packed into
pieces of five minutes and kept for 20 days, because the database is small.
Practise: in the evening, for many moments of the day: what would it have cost to take the far price at once, to go
there in the normal steps, or to wait in the middle first? This only shows what would have been better. How orders
are sent does not change by itself.
"""

from __future__ import annotations

import asyncio
import logging
import zlib
from array import array
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import LiveOrderModel, PracticeDayModel, QuoteSampleModel, VirtualOrderModel
from app.schemas.domain import LegQuoteSchema
from app.schemas.ready import PracticeGroup, PracticeSchema, WayCosts
from app.services.slippage import slip_pct, together
from app.services.smart_order import STEP_S

logger = logging.getLogger(__name__)

PIECE_S = 300
KEEP_DAYS = 20
_COLUMNS = 6  # second, bid, ask, index, delta, wanted minus offered
_EVERY_S = 30  # a case is taken this often
_WAIT_S = 10  # "wait" stays in the middle this long
_LAST_S = 20
WAYS = ("fast", "normal", "wait")

Sample = tuple[int, float, float, float, float, float]


def pack(samples: list[Sample]) -> bytes:
    """Whole numbers, each column as the change from the second before, so that it gets small."""
    rows = [(s, round(b * 20), round(a * 20), round(i * 20), round(d * 1000), round(w * 100)) for s, b, a, i, d, w in samples]
    out = array("i")
    for column in range(_COLUMNS):
        last = 0
        for row in rows:
            out.append(row[column] - last)
            last = row[column]
    return zlib.compress(out.tobytes(), 6)


def unpack(data: bytes) -> list[Sample]:
    flat = array("i")
    flat.frombytes(zlib.decompress(data))
    count = len(flat) // _COLUMNS
    columns = []
    for c in range(_COLUMNS):
        total, column = 0, []
        for change in flat[c * count : (c + 1) * count]:
            total += change
            column.append(total)
        columns.append(column)
    return [(s, b / 20, a / 20, i / 20, d / 1000, w / 100) for s, b, a, i, d, w in zip(*columns, strict=True)]


def _far(sample: Sample, side: str) -> float:
    return sample[2] if side == "BUY" else sample[1]


def _cost(at: Sample, start: Sample, side: str, price: float) -> float:
    """Like services/slippage: against the price at the start, moved along with the index."""
    middle = (start[1] + start[2]) / 2
    fair = middle + start[4] * (at[3] - start[3])
    return (price - fair if side == "BUY" else fair - price) / middle * 100


def try_ways(samples: list[Sample], side: str) -> dict[str, float] | None:
    """What one order would have cost in each way, from the first of these seconds on."""
    start, after = samples[0], samples[1:]
    if not after or after[-1][0] - start[0] < _LAST_S - 2:
        return None
    way = 1 if side == "BUY" else -1
    result = {"fast": _cost(start, start, side, _far(start, side))}
    for name in ("normal", "wait"):
        limit = (start[1] + start[2]) / 2
        done = after[-1]
        for sample in after:
            gone, middle = sample[0] - start[0], (sample[1] + sample[2]) / 2
            far = _far(sample, side)
            if name == "normal":
                step = min(2, int(gone / STEP_S))
                wanted = middle + (far - middle) * step / 2
                limit = max(limit, wanted) if way > 0 else min(limit, wanted)
            if (limit - far) * way >= 0 or (name == "wait" and gone >= _WAIT_S):
                done = sample
                break
        result[name] = _cost(done, start, side, _far(done, side))
    return result


def _group(start: Sample, before: Sample | None, side: str) -> str:
    middle, width = (start[1] + start[2]) / 2, start[2] - start[1]
    pct = width / middle * 100
    gap = "narrow" if pct < 0.5 else "middle" if pct <= 2 else "wide"
    against = 0.0 if before is None else start[4] * (start[3] - before[3]) * (1 if side == "BUY" else -1)
    move = "against" if against > width / 2 else "with" if against < -width / 2 else "calm"
    return f"{gap}|{move}"


def practise(contracts: Iterable[list[Sample]]) -> dict[str, dict[str, float]]:
    """By gap and movement: how many cases, and what each way cost on average."""
    sums: dict[str, dict[str, float]] = {}
    for samples in contracts:
        samples = [s for s in samples if 0 < s[1] <= s[2]]
        next_at = 0
        for i, start in enumerate(samples):
            if start[0] < next_at:
                continue
            next_at = start[0] + _EVERY_S
            end = i
            while end + 1 < len(samples) and samples[end + 1][0] - start[0] <= _LAST_S:
                end += 1
            before = next((s for s in reversed(samples[max(0, i - 10) : i]) if 5 <= start[0] - s[0] <= 8), None)
            for side in ("BUY", "SELL"):
                costs = try_ways(samples[i : end + 1], side)
                if costs is None:
                    continue
                group = sums.setdefault(_group(start, before, side), {"cases": 0, **dict.fromkeys(WAYS, 0.0)})
                group["cases"] += 1
                for name in WAYS:
                    group[name] += costs[name]
    return {
        key: {"cases": g["cases"], **{name: round(g[name] / g["cases"], 4) for name in WAYS}} for key, g in sums.items()
    }


def _add_up(parts: list[dict[str, float]]) -> WayCosts | None:
    cases = sum(p["cases"] for p in parts)
    if not cases:
        return None
    return WayCosts(cases=int(cases), **{n: round(sum(p[n] * p["cases"] for p in parts) / cases, 2) for n in WAYS})


class Collector:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._pieces: dict[tuple[date, str, int], list[Sample]] = {}
        self._finished: date | None = None

    def add(self, contract_id: str, now: datetime, quote: LegQuoteSchema, spot: float, book: tuple[int, int] | None) -> None:
        second = now.hour * 3600 + now.minute * 60 + now.second
        piece = self._pieces.setdefault((now.date(), contract_id, second // PIECE_S * PIECE_S), [])
        if piece and piece[-1][0] >= second:
            return
        wanted = (book[0] - book[1]) / (book[0] + book[1]) if book else 0.0
        piece.append((second, quote.bid, quote.ask, spot, quote.delta, wanted))

    async def save_full(self) -> None:
        """The pieces that are over."""
        if not self._pieces:
            return
        newest = max((day, start) for day, _, start in self._pieces)
        await self._save([k for k in self._pieces if (k[0], k[2]) < newest])

    async def save_all(self) -> None:
        await self._save(list(self._pieces))

    async def _save(self, keys: list[tuple[date, str, int]]) -> None:
        if not keys:
            return
        rows = []
        for key in keys:
            samples = self._pieces.pop(key)
            if len(samples) > 1:
                rows.append(QuoteSampleModel(day=key[0], contract_id=key[1], start=key[2], data=pack(samples)))
        async with self._sessions() as session:
            session.add_all(rows)
            await session.commit()

    async def end_of_day(self, now: datetime) -> None:
        """Once the market is closed: practise on every day that was not done yet, and throw away what is old."""
        if self._finished == now.date() and not self._pieces:
            return
        await self.save_all()
        over = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
        async with self._sessions() as session:
            done = set((await session.scalars(select(PracticeDayModel.day))).all())
            days = set((await session.scalars(select(QuoteSampleModel.day).distinct())).all())
        for day in sorted(d for d in days - done if d <= over):
            await self._practise(day)
        async with self._sessions() as session:
            await session.execute(delete(QuoteSampleModel).where(QuoteSampleModel.day < now.date() - timedelta(days=KEEP_DAYS)))
            await session.commit()
        if now.hour >= 16 or now.date() not in days:
            self._finished = now.date()

    async def _practise(self, day: date) -> None:
        contracts: dict[str, list[Sample]] = {}
        async with self._sessions() as session:
            rows = await session.scalars(
                select(QuoteSampleModel).where(QuoteSampleModel.day == day).order_by(QuoteSampleModel.start, QuoteSampleModel.id)
            )
            packed = [(r.contract_id, r.data) for r in rows]
        for contract_id, data in packed:
            contracts.setdefault(contract_id, []).extend(unpack(data))
        result: dict[str, Any] = await asyncio.to_thread(practise, list(contracts.values()))
        async with self._sessions() as session:
            session.add(PracticeDayModel(day=day, result=result))
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()  # another copy of the server did it
        logger.info("Practised on %s: %d options", day, len(contracts))

    async def show(self) -> PracticeSchema:
        async with self._sessions() as session:
            rows = list((await session.scalars(select(PracticeDayModel).order_by(PracticeDayModel.day.desc()).limit(60))).all())
            first = min((r.day for r in rows), default=None)
            fills = {}
            for name, model in (("real", LiveOrderModel), ("paper", VirtualOrderModel)):
                orders = (
                    await session.execute(
                        select(model.metadata_json, model.side, model.fill_price, model.quantity)
                        .where(model.fill_price.is_not(None), model.parent_order_id.is_(None), model.trading_mode != "SIMULATOR")
                        .order_by(model.created_at.desc())
                        .limit(300)
                    )
                ).all()
                known = [(slip_pct(m, s, p), float(p) * q) for m, s, p, q in orders]
                known = [k for k in known if k[0] is not None]
                fills[name] = (len(known), together(known))
        by_group: dict[str, list[dict[str, float]]] = {}
        for row in rows:
            for key, costs in row.result.items():
                by_group.setdefault(key, []).append(costs)
        groups = []
        for gap in ("narrow", "middle", "wide"):
            for move in ("with", "calm", "against"):
                if (costs := _add_up(by_group.get(f"{gap}|{move}", []))) is not None:
                    groups.append(PracticeGroup(gap=gap, move=move, **costs.model_dump()))  # type: ignore[arg-type]
        return PracticeSchema(
            days=len(rows),
            first_day=first,
            last_day=rows[0].day if rows else None,
            total=_add_up([c for parts in by_group.values() for c in parts]),
            groups=groups,
            real_orders=fills["real"][0],
            real_slippage=fills["real"][1],
            paper_orders=fills["paper"][0],
            paper_slippage=fills["paper"][1],
        )


