"""What trading habits cost, in rupees, worked out from the trader's own trades."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median

from app.schemas.domain import (
    DisciplineRules,
    JournalDaySchema,
    JournalGroupSchema,
    JournalHabitSchema,
    JournalLegSchema,
    JournalSummarySchema,
    JournalTradeSchema,
    RuleReplaySchema,
)
from app.services.discipline import as_new_trade, replay
from app.services.trades import Trade

ENOUGH_TRADES = 10  # below this a habit's result says little
QUICK_MINUTES = 15
_USUAL_TRADES_PER_DAY = 3


@dataclass(frozen=True, slots=True)
class _Context:
    """What the trader knew when a trade was opened."""

    number_today: int
    losses_in_a_row: int  # closed today, most recent first
    since_loss: timedelta | None
    usual_size: float | None


@dataclass(frozen=True, slots=True)
class _Habit:
    key: str
    title: str
    detail: str
    applies: Callable[[Trade, _Context], bool]
    rule: dict[str, object]  # the discipline rule that prevents it


def _uncovered_sell(trade: Trade) -> bool:
    legs = as_new_trade(trade).legs
    sold: dict[str, int] = defaultdict(int)
    for leg, (_, side, quantity) in zip(trade.legs, legs, strict=True):
        if leg.option_type != "FUT":
            sold[leg.option_type] += quantity if side == "SELL" else -quantity
    return any(q > 0 for q in sold.values())


HABITS: tuple[_Habit, ...] = (
    _Habit(
        "quick_after_loss",
        "Rushing back in after a loss",
        f"Opened within {QUICK_MINUTES} minutes of closing a losing trade",
        lambda t, c: c.since_loss is not None and c.since_loss <= timedelta(minutes=QUICK_MINUTES),
        {"pause_after_loss_min": 30},
    ),
    _Habit(
        "after_two_losses",
        "Trading on after two losses",
        "Opened after two losing trades in a row the same day",
        lambda t, c: c.losses_in_a_row >= 2,
        {"max_losses_per_day": 2},
    ),
    _Habit(
        "too_many",
        "Too many trades in a day",
        f"Every trade after the first {_USUAL_TRADES_PER_DAY} of a day",
        lambda t, c: c.number_today > _USUAL_TRADES_PER_DAY,
        {"max_trades_per_day": _USUAL_TRADES_PER_DAY},
    ),
    _Habit(
        "bigger_after_loss",
        "Going bigger to win it back",
        "Larger than your usual size, straight after a loss",
        lambda t, c: c.losses_in_a_row >= 1
        and c.usual_size is not None
        and as_new_trade(t).lots > c.usual_size,
        {"no_bigger_after_loss": True},
    ),
    _Habit(
        "added_to_loser",
        "Adding to a losing trade",
        "Bought or sold more after the price had moved against you",
        lambda t, c: any(leg.added_at_loss for leg in t.legs),
        {},
    ),
    _Habit(
        "expiry_day",
        "Trading on expiry day",
        "Opened contracts on the day they expired",
        lambda t, c: any(leg.expiry == leg.opened_at.date() for leg in t.legs),
        {"no_expiry_day": True},
    ),
    _Habit(
        "uncovered",
        "Selling options without cover",
        "Sold options without buying one of the same type",
        lambda t, c: _uncovered_sell(t),
        {"no_uncovered_sells": True},
    ),
)


def _contexts(trades: list[Trade]) -> list[_Context]:
    result: list[_Context] = []
    for i, trade in enumerate(trades):
        now, day = trade.opened_at, trade.opened_at.date()
        earlier = trades[max(0, i - 60) : i]
        closed = sorted(
            (t for t in earlier if t.closed_at and t.closed_at <= now and t.closed_at.date() == day),
            key=lambda t: t.closed_at or now,
            reverse=True,
        )
        streak = 0
        for t in closed:
            if t.net >= 0:
                break
            streak += 1
        sizes = [t.size for t in earlier[-20:]]
        last_loss = closed[0].closed_at if streak else None
        result.append(
            _Context(
                number_today=1 + sum(t.opened_at.date() == day for t in earlier),
                losses_in_a_row=streak,
                since_loss=now - last_loss if last_loss else None,
                usual_size=median(sizes) if len(sizes) >= 5 else None,
            )
        )
    return result


def _group(label: str, trades: list[Trade]) -> JournalGroupSchema:
    net = sum(t.net for t in trades)
    return JournalGroupSchema(
        label=label,
        trades=len(trades),
        won=sum(t.net > 0 for t in trades),
        net=round(net, 2),
        average=round(net / len(trades), 2) if trades else 0.0,
    )


def _minutes(trades: list[Trade]) -> int | None:
    held = [(t.closed_at - t.opened_at).total_seconds() / 60 for t in trades if t.closed_at]
    return round(median(held)) if held else None


def summarise(trades: list[Trade]) -> JournalSummarySchema:
    done = [t for t in trades if t.status == "CLOSED"]
    wins, losses = [t for t in done if t.net > 0], [t for t in done if t.net <= 0]
    total = worst_fall = peak = 0.0
    for t in sorted(done, key=lambda t: t.closed_at or t.opened_at):
        total += t.net
        peak = max(peak, total)
        worst_fall = max(worst_fall, peak - total)
    return JournalSummarySchema(
        trades=len(done),
        won=len(wins),
        gross=round(sum(t.gross for t in done), 2),
        charges=round(sum(t.charges for t in done), 2),
        net=round(total, 2),
        average_win=round(sum(t.net for t in wins) / len(wins), 2) if wins else None,
        average_loss=round(sum(t.net for t in losses) / len(losses), 2) if losses else None,
        worst_fall=round(worst_fall, 2),
        winners_held_min=_minutes(wins),
        losers_held_min=_minutes(losses),
        open_trades=sum(t.status == "OPEN" for t in trades),
        unknown_trades=sum(t.status == "UNKNOWN" for t in trades),
    )


def find_habits(trades: list[Trade]) -> tuple[list[JournalHabitSchema], dict[int, list[str]]]:
    """Result of each habit, costliest first, and the habits seen in each trade (by position)."""
    contexts = _contexts(trades)
    tags: dict[int, list[str]] = defaultdict(list)
    found: list[JournalHabitSchema] = []
    for habit in HABITS:
        hit: list[Trade] = []
        rest: list[Trade] = []
        for i, (trade, context) in enumerate(zip(trades, contexts, strict=True)):
            applies = habit.applies(trade, context)
            if applies:
                tags[i].append(habit.key)
            if trade.status == "CLOSED":
                (hit if applies else rest).append(trade)
        if not hit:
            continue
        group = _group(habit.title, hit)
        found.append(
            JournalHabitSchema(
                key=habit.key,
                title=habit.title,
                detail=habit.detail,
                trades=group.trades,
                won=group.won,
                net=group.net,
                average=group.average,
                other_average=_group("", rest).average if rest else None,
                enough=group.trades >= ENOUGH_TRADES,
                rule=DisciplineRules.model_validate(habit.rule).model_dump(exclude_defaults=True),
            )
        )
    found.sort(key=lambda h: h.net)
    return found, tags


def by_time_of_day(trades: list[Trade]) -> list[JournalGroupSchema]:
    slots = (("09:15 to 10:00", 10), ("10:00 to 12:00", 12), ("12:00 to 14:00", 14), ("14:00 to 15:30", 24))
    groups: dict[str, list[Trade]] = {label: [] for label, _ in slots}
    for t in trades:
        if t.status == "CLOSED":
            label = next(name for name, end in slots if t.opened_at.hour < end)
            groups[label].append(t)
    return [_group(label, group) for label, group in groups.items() if group]


def by_day(trades: list[Trade]) -> list[JournalDaySchema]:
    """Finished trades, with each part counted on the day it was closed."""
    net: dict[date, float] = defaultdict(float)
    count: dict[date, int] = defaultdict(int)
    for t in trades:
        if t.status != "CLOSED":
            continue
        for day in {e.at.date() for leg in t.legs for e in leg.exits}:
            net[day] += sum(e.net for e in t.exits_on(day))
            count[day] += 1
    return [JournalDaySchema(day=day, trades=count[day], net=round(net[day], 2)) for day in sorted(net)]


def replay_rules(rules: DisciplineRules, trades: list[Trade]) -> RuleReplaySchema:
    """How the closed trades would have ended with these rules on."""
    done = [t for t in trades if t.status == "CLOSED"]
    kept, blocked = replay(rules.model_copy(update={"enabled": True}), done)
    return RuleReplaySchema(
        trades=len(done),
        blocked=len(blocked),
        blocked_won=sum(t.net > 0 for t in blocked),
        net_as_traded=round(sum(t.net for t in done), 2),
        net_with_rules=round(sum(t.net for t in kept), 2),
        enough=len(blocked) >= ENOUGH_TRADES,
    )


def describe(trade: Trade, tags: list[str]) -> JournalTradeSchema:
    return JournalTradeSchema(
        symbol=trade.symbol,
        opened_at=trade.opened_at,
        closed_at=trade.closed_at,
        status=trade.status,
        lots=trade.size,
        gross=trade.gross,
        charges=trade.charges,
        net=trade.net,
        habits=tags,
        legs=[
            JournalLegSchema(
                contract_id=leg.contract_id,
                option_type=leg.option_type,  # type: ignore[arg-type]
                strike=leg.strike,
                expiry=leg.expiry,
                side=leg.side,
                quantity=leg.quantity,
                entry_price=round(leg.entry_price, 2),
                exit_price=round(leg.exit_price, 2) if leg.exit_price is not None else None,
                expired=leg.expired,
            )
            for leg in trade.legs
        ],
    )


def period_start(now: datetime, days: int) -> datetime:
    return (now - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
