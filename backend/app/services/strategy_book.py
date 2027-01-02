"""The legs of a saved strategy, and what an order changes about them. The same as lib/orders/book.ts."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from app.db.models import StrategyModel
from app.providers.dhan_broker import FINAL_STATUSES
from app.schemas.domain import (
    ClosedLegRecordSchema,
    ExecutionResultSchema,
    OptionSide,
    OrderFillSchema,
    StrategyLegSchema,
)

REAL = ("DHAN_LIVE", "LIVE")
_PRICE_WITHIN = timedelta(minutes=5)  # Dhan may report a fill a moment before its price


@dataclass(slots=True)
class Book:
    legs: list[StrategyLegSchema]
    closed: list[ClosedLegRecordSchema]
    realized: float

    @classmethod
    def of(cls, row: StrategyModel) -> Book:
        return cls(
            [StrategyLegSchema.model_validate(leg) for leg in row.legs_json],
            [ClosedLegRecordSchema.model_validate(c) for c in row.closed_legs_json],
            float(row.realized_pnl),
        )

    def write(self, row: StrategyModel) -> None:
        row.legs_json = [leg.model_dump(mode="json") for leg in self.legs]
        row.closed_legs_json = [c.model_dump(mode="json") for c in self.closed]
        row.realized_pnl = Decimal(str(self.realized)).quantize(Decimal("0.01"))

    def leg(self, leg_id: str | None) -> StrategyLegSchema | None:
        return next((leg for leg in self.legs if leg.leg_id == leg_id), None)


@dataclass(slots=True)
class Applied:
    """What the answer to an exit changed."""

    final: bool = False
    lots: int = 0
    realized: float = 0.0
    problems: list[str] = field(default_factory=list)


def leg_name(leg: StrategyLegSchema) -> str:
    return f"{leg.symbol} FUT" if leg.option_type == "FUT" else f"{leg.strike:g} {leg.option_type}"


def closing_side(side: OptionSide) -> OptionSide:
    return "SELL" if side == "BUY" else "BUY"


def leg_pnl(leg: StrategyLegSchema, price: float, lots: int | None = None) -> float:
    way = 1 if leg.side == "BUY" else -1
    return round((price - leg.entry_price) * way * (lots or leg.lots) * leg.lot_size, 2)


def is_pending(leg: StrategyLegSchema, key: UUID) -> bool:
    return leg.pending_action == "EXIT" and leg.pending_key == key


def mark_exit(book: Book, lots: Mapping[str, int], key: UUID) -> None:
    for leg in book.legs:
        if leg.leg_id in lots:
            leg.pending_action, leg.pending_key, leg.pending_lots = "EXIT", key, lots[leg.leg_id]


def _settle(leg: StrategyLegSchema) -> None:
    leg.pending_action = leg.pending_key = leg.pending_lots = None


def release(book: Book, key: UUID) -> None:
    """Nothing was sent: the legs are as they were."""
    for leg in book.legs:
        if is_pending(leg, key):
            _settle(leg)


def _is_final(fill: OrderFillSchema) -> bool:
    if fill.status not in FINAL_STATUSES:
        return False
    at = fill.executed_at if fill.executed_at.tzinfo else fill.executed_at.replace(tzinfo=UTC)
    return fill.price_known or not fill.filled_qty or datetime.now(UTC) - at > _PRICE_WITHIN


def apply_exit(book: Book, key: UUID, result: ExecutionResultSchema) -> Applied:
    """Book what the exit sent under this key has closed. Changes nothing while any of it may still fill."""
    mine = [leg for leg in book.legs if is_pending(leg, key)]
    fills = [f for f in result.fills if not f.is_parent]
    wanted = {(leg.contract_id, closing_side(leg.side)) for leg in mine}
    if not all(_is_final(f) for f in fills if (f.contract_id, f.side) in wanted):
        return Applied()

    done = Applied(final=True)
    left: dict[tuple[str, str], int] = {}
    for leg in mine:
        what = (leg.contract_id, closing_side(leg.side))
        own = [f for f in fills if (f.contract_id, f.side) == what]
        quantity = sum(f.filled_qty for f in own)
        asked = min(leg.pending_lots or leg.lots, leg.lots)
        take = min(left.setdefault(what, quantity), asked * leg.lot_size)
        left[what] -= take
        lots = take // leg.lot_size
        if lots < asked:
            why = next((f.oms_error for f in own if f.oms_error), None) or ("not sent" if not own else None)
            got = f"only {lots} of {asked} lots closed" if lots else "not closed"
            done.problems.append(f"{leg_name(leg)} {got}{f' ({why})' if why else ''}")
        if lots:
            price = round(float(sum(f.fill_price * f.filled_qty for f in own)) / quantity, 2)
            pnl = leg_pnl(leg, price, lots)
            done.lots += lots
            done.realized = round(done.realized + pnl, 2)
            book.closed.insert(0, ClosedLegRecordSchema(
                leg_id=leg.leg_id, contract_id=leg.contract_id, symbol=leg.symbol, expiry=leg.expiry,
                strike=leg.strike, option_type=leg.option_type, side=leg.side, lots_closed=lots,
                lot_size=leg.lot_size, entry_price=leg.entry_price, exit_price=price, realized_pnl=pnl,
                closed_at=next(f.executed_at for f in own if f.filled_qty), entry_time=leg.entry_time,
                placed_mode=leg.placed_mode, exit_key=key,
            ))
        _settle(leg)
        _reduce(book, leg, lots)
    book.realized = round(book.realized + done.realized, 2)
    return done


def _reduce(book: Book, leg: StrategyLegSchema, lots: int) -> None:
    if leg.lots <= lots:
        book.legs.remove(leg)
    else:
        leg.lots -= lots


def keep_exits(saved: Book, new: Book, running: Iterable[UUID]) -> None:
    """Before `new` takes the place of `saved`: a screen that has not heard of an exit must not undo it.

    What was closed stays closed, and what is being closed stays marked, so it is not closed a second time.
    """
    known = {(c.exit_key, c.leg_id) for c in new.closed}
    for record in reversed(saved.closed):
        if record.exit_key is None or (record.exit_key, record.leg_id) in known:
            continue
        new.closed.insert(0, record)
        new.realized = round(new.realized + record.realized_pnl, 2)
        if (leg := new.leg(record.leg_id)) is not None:
            if leg.pending_key == record.exit_key:
                _settle(leg)
            _reduce(new, leg, record.lots_closed)
    for key in running:
        booked = {c.leg_id for c in new.closed if c.exit_key == key}
        for before in saved.legs:
            leg = new.leg(before.leg_id)
            if is_pending(before, key) and leg is not None and leg.leg_id not in booked:
                leg.pending_action, leg.pending_key, leg.pending_lots = "EXIT", key, before.pending_lots
