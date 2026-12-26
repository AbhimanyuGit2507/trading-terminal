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

from app.core.contracts import parse_contract_id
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


def _only_covers(new: NewTrade, held: list[NewLeg]) -> bool:
    """True when every leg buys protection for something already sold and not covered."""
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


def broken_rules(rules: DisciplineRules, history: list[Trade], new: NewTrade) -> list[str]:
    """Why this trade may not be opened, in words the trader can act on. Empty = go ahead."""
    if not rules.enabled:
        return []
    today = new.at.date()
    held = _open_legs(history)
    if _only_covers(new, held):
        return []
    opened = [t for t in history if t.opened_at.date() == today]
    closed = sorted(
        (t for t in history if t.closed_at is not None and t.closed_at.date() == today),
        key=lambda t: t.closed_at or new.at,
    )
    losses = [t for t in closed if t.net < 0]
    reasons: list[str] = []

    joins_last = any(
        t.symbol == new.symbol and timedelta(0) <= new.at - t.opened_at <= OPENED_TOGETHER
        for t in opened
    )
    if rules.max_trades_per_day is not None and not joins_last and len(opened) >= rules.max_trades_per_day:
        reasons.append(f"you have already opened {len(opened)} trade{'s' * (len(opened) != 1)} today")
    if rules.max_losses_per_day is not None and len(losses) >= rules.max_losses_per_day:
        reasons.append(f"you have closed {len(losses)} losing trade{'s' * (len(losses) != 1)} today")
    lost = -sum(t.net for t in closed)
    if rules.stop_after_loss_inr is not None and lost >= rules.stop_after_loss_inr:
        reasons.append(f"today's closed trades have lost ₹{lost:,.0f}")
    if rules.pause_after_loss_min is not None and losses and losses[-1].closed_at is not None:
        resume = losses[-1].closed_at + timedelta(minutes=rules.pause_after_loss_min)
        if losses[-1].closed_at <= new.at < resume:
            reasons.append(f"your last trade was a loss, so new trades wait until {resume:%H:%M}")
    if rules.no_bigger_after_loss and closed and closed[-1].net < 0:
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
        else replace(leg, status="OPEN", closed_at=None, closed_quantity=0, exit_value=0.0)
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
