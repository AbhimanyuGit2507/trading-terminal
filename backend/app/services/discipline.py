"""Rules the trader sets while calm, enforced on every new trade later in the day.

Rules only ever stop new risk. Exits, and buying cover for an uncovered short, always go through.
Making a rule stricter works at once; loosening one waits until the next day, because the moment
a rule gets in the way is the moment it was made for.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from statistics import median

from app.core.calendar import get_instrument_spec
from app.core.contracts import parse_contract_id
from app.core.money import indian
from app.schemas.domain import DisciplineRules
from app.services.trades import OPENED_TOGETHER, Trade

_USUAL_SIZE_FROM = 5  # trades needed before "bigger than usual" means anything
_LOOK_BACK = 60  # trades a rule can depend on

NewLeg = tuple[str, str, int]  # contract, side, quantity


@dataclass(frozen=True, slots=True)
class NewTrade:
    at: datetime
    symbol: str
    lots: float
    legs: tuple[NewLeg, ...]


@dataclass(frozen=True, slots=True)
class Waiting:
    """The part of an order that is at the exchange and has not filled."""

    contract_id: str
    side: str
    quantity: int
    at: datetime


def stricter(field: str, a: object, b: object) -> object:
    """Whichever value of a rule allows less."""
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) or bool(b)
    if a is None or b is None:
        return b if a is None else a
    return max(a, b) if field in ("pause_after_loss_min", "no_entry_before") else min(a, b)  # type: ignore[type-var]


def split_change(current: DisciplineRules, wanted: DisciplineRules) -> tuple[DisciplineRules, bool]:
    """The rules that apply today, and whether part of the change has to wait until tomorrow."""
    if not current.enabled:
        return wanted, False
    today = DisciplineRules.model_validate(
        {
            name: stricter(name, getattr(current, name), getattr(wanted, name))
            for name in DisciplineRules.model_fields
        }
    )
    return today, today != wanted


def _uncovered(legs: Iterable[NewLeg]) -> dict[tuple[str, str], int]:
    """Quantity sold without a bought option of the same type that lasts at least as long."""
    held: dict[tuple[str, str], list[tuple[date, int]]] = defaultdict(list)
    for contract_id, side, quantity in legs:
        c = parse_contract_id(contract_id)
        if c.kind in ("CE", "PE") and c.expiry is not None:
            held[(c.symbol, c.kind)].append((c.expiry, quantity if side == "SELL" else -quantity))
    result: dict[tuple[str, str], int] = {}
    for key, rows in held.items():
        running = worst = 0
        for expiry in sorted({e for e, _ in rows}, reverse=True):
            running += sum(q for e, q in rows if e == expiry)
            worst = max(worst, running)
        if worst > 0:
            result[key] = worst
    return result


def _open_legs(trades: Iterable[Trade]) -> list[NewLeg]:
    return [
        (leg.contract_id, leg.side, leg.open_quantity)
        for trade in trades
        for leg in trade.legs
        if leg.status == "OPEN"
    ]


def _opening(waiting: Iterable[Waiting], held: list[NewLeg]) -> list[Waiting]:
    """Waiting orders without the part that would only close something held."""
    can_close: dict[tuple[str, str], int] = defaultdict(int)
    for contract_id, side, quantity in held:
        can_close[(contract_id, "SELL" if side == "BUY" else "BUY")] += quantity
    result = []
    for order in waiting:
        key = (order.contract_id, order.side)
        closing = min(order.quantity, can_close[key])
        can_close[key] -= closing
        if order.quantity > closing:
            result.append(replace(order, quantity=order.quantity - closing))
    return result


def lots_after(history: list[Trade], waiting: Iterable[Waiting], new: NewTrade) -> float:
    """The largest position in one contract once this fills, so splitting an order changes nothing."""
    held = _open_legs(history)
    total: dict[tuple[str, str], int] = defaultdict(int)
    for contract_id, side, quantity in new.legs:
        total[(contract_id, side)] += quantity
    already = [*held, *((w.contract_id, w.side, w.quantity) for w in _opening(waiting, held))]
    for contract_id, side, quantity in already:
        if (contract_id, side) in total:
            total[(contract_id, side)] += quantity
    sizes = []
    for (contract_id, _), quantity in total.items():
        c = parse_contract_id(contract_id)
        sizes.append(quantity / get_instrument_spec(c.symbol, c.expiry or new.at.date()).lot_size)
    return max(sizes)


def only_covers(history: list[Trade], waiting: Iterable[Waiting], new: NewTrade) -> bool:
    """True when every leg buys protection for something already sold and not covered."""
    held = [*_open_legs(history), *((w.contract_id, w.side, w.quantity) for w in waiting)]
    bare = _uncovered(held)
    if not bare or any(side != "BUY" for _, side, _ in new.legs):
        return False
    bought: dict[tuple[str, str], int] = defaultdict(int)
    for contract_id, _, quantity in new.legs:
        c = parse_contract_id(contract_id)
        bought[(c.symbol, c.kind)] += quantity
    if any(quantity > bare.get(key, 0) for key, quantity in bought.items()):
        return False
    after = _uncovered([*held, *new.legs])
    return all(after.get(key, 0) <= bare[key] - quantity for key, quantity in bought.items())


def _hhmm(value: str) -> time:
    return time.fromisoformat(value)


def _results(history: list[Trade], today: date) -> list[tuple[datetime, float]]:
    """When each trade ended today and what it made. A trade still partly open counts once every
    leg has been cut, so keeping one lot does not hide a loss and one side of a spread is not one."""
    results = []
    for t in history:
        exits = t.exits_on(today)
        if exits and (t.status == "CLOSED" or all(leg.exits for leg in t.legs)):
            results.append((max(e.at for e in exits), sum(e.net for leg in t.legs for e in leg.exits)))
    return sorted(results)


def _opened(history: list[Trade], waiting: list[Waiting], today: date) -> list[tuple[str, datetime]]:
    """Index and time of every trade opened today, including those still waiting to fill."""
    opened = [(t.symbol, t.opened_at) for t in history if t.opened_at.date() == today]
    for order in sorted(_opening(waiting, _open_legs(history)), key=lambda w: w.at):
        symbol = parse_contract_id(order.contract_id).symbol
        if not any(s == symbol and abs(order.at - at) <= OPENED_TOGETHER for s, at in opened):
            opened.append((symbol, order.at))
    return opened


def broken_rules(
    rules: DisciplineRules, history: list[Trade], new: NewTrade, waiting: Iterable[Waiting] = ()
) -> list[str]:
    """Why this trade may not be opened, in words the trader can act on. Empty = go ahead."""
    waiting = list(waiting)
    if not rules.enabled or only_covers(history, waiting, new):
        return []
    today = new.at.date()
    opened = _opened(history, waiting, today)
    results = _results(history, today)
    losses = [at for at, net in results if net < 0]
    reasons: list[str] = []

    joins_last = any(
        symbol == new.symbol and timedelta(0) <= new.at - at <= OPENED_TOGETHER for symbol, at in opened
    )
    if rules.max_trades_per_day is not None and not joins_last and len(opened) >= rules.max_trades_per_day:
        reasons.append(f"you have already opened {len(opened)} trade{'s' * (len(opened) != 1)} today")
    if rules.max_losses_per_day is not None and len(losses) >= rules.max_losses_per_day:
        reasons.append(f"you have closed {len(losses)} losing trade{'s' * (len(losses) != 1)} today")
    lost = -sum(e.net for t in history for e in t.exits_on(today))
    if rules.stop_after_loss_inr is not None and lost >= rules.stop_after_loss_inr:
        reasons.append(f"you have locked in a loss of ₹{indian(lost)} today")
    if rules.pause_after_loss_min is not None and losses:
        resume = losses[-1] + timedelta(minutes=rules.pause_after_loss_min)
        if losses[-1] <= new.at < resume:
            reasons.append(f"your last trade was a loss, so new trades wait until {resume:%H:%M}")
    if rules.no_bigger_after_loss and results and results[-1][1] < 0:
        recent = [t.size for t in history if t.opened_at < new.at][-20:]
        if len(recent) >= _USUAL_SIZE_FROM and new.lots > median(recent):
            reasons.append(
                f"your last trade was a loss and {new.lots:g} lots is more than your usual {median(recent):g}"
            )
    if rules.no_entry_before is not None and new.at.time() < _hhmm(rules.no_entry_before):
        reasons.append(f"you don't open trades before {rules.no_entry_before}")
    if rules.no_entry_after is not None and new.at.time() >= _hhmm(rules.no_entry_after):
        reasons.append(f"you don't open trades after {rules.no_entry_after}")
    if rules.no_expiry_day and any(parse_contract_id(c).expiry == today for c, _, _ in new.legs):
        reasons.append("you don't trade contracts on the day they expire")
    if rules.no_uncovered_sells:
        # A waiting sell may fill at any time. A waiting buy may never fill, so it is not cover yet.
        sold = [(w.contract_id, w.side, w.quantity) for w in waiting if w.side == "SELL"]
        held = [*_open_legs(history), *sold]
        before, after = _uncovered(held), _uncovered([*held, *new.legs])
        if any(quantity > before.get(key, 0) for key, quantity in after.items()):
            reasons.append("it sells options without buying cover")
    return reasons


def as_new_trade(trade: Trade) -> NewTrade:
    legs = tuple((leg.contract_id, leg.side, leg.first_quantity) for leg in trade.legs)
    lots = max(leg.first_quantity / leg.lot_size for leg in trade.legs)
    return NewTrade(trade.opened_at, trade.symbol, lots, legs)


def _as_seen_at(trade: Trade, moment: datetime) -> Trade:
    """The trade as it stood then, before its later exits were known."""
    legs = [
        leg
        if leg.closed_at is not None and leg.closed_at <= moment
        else replace(leg, status="OPEN", closed_at=None, exits=[e for e in leg.exits if e.at <= moment])
        for leg in trade.legs
        if leg.opened_at <= moment
    ]
    return Trade(trade.symbol, legs)


def replay(rules: DisciplineRules, trades: list[Trade]) -> tuple[list[Trade], list[Trade]]:
    """What these rules would have kept and blocked. A blocked trade never happened, so it does
    not count towards the ones after it."""
    kept: list[Trade] = []
    blocked: list[Trade] = []
    for trade in trades:
        seen = [_as_seen_at(t, trade.opened_at) for t in kept[-_LOOK_BACK:]]
        (blocked if broken_rules(rules, seen, as_new_trade(trade)) else kept).append(trade)
    return kept, blocked
