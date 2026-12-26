"""Questions about a tested strategy: was the setting lucky, and does it add to the others?"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date
from itertools import product
from pathlib import Path
from statistics import StatisticsError, correlation

from app.schemas.domain import (
    BacktestEquityPoint,
    BacktestLegRule,
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestTradeRecord,
    CompareRequest,
    CompareResponse,
    CompareVariant,
    PeriodStats,
    TogetherMember,
    TogetherRequest,
    TogetherResponse,
    VaryField,
)
from app.services.backtest_engine import run_many

# Long calculations share a small server with the live terminal, so they wait for each other.
heavy_work = asyncio.Lock()

MAX_VARIANTS = 24
EARLIER_SHARE = 0.7  # the rest is kept aside to check the choice

Value = float | str | None


def _legs(req: BacktestRunRequest, change: Callable[[BacktestLegRule], dict[str, object]]) -> BacktestRunRequest:
    return req.model_copy(update={"legs": [leg.model_copy(update=change(leg)) for leg in req.legs]})


def _leg_percent(req: BacktestRunRequest, name: str, value: Value) -> BacktestRunRequest:
    """Change the legs that already have one, or every sold leg (or every leg) when none has."""
    having = [getattr(leg, name) is not None for leg in req.legs]
    if not any(having):
        sold = [leg.side == "SELL" for leg in req.legs]
        having = sold if any(sold) else [True] * len(sold)
    legs = [
        leg.model_copy(update={name: value}) if yes else leg for leg, yes in zip(req.legs, having, strict=True)
    ]
    return req.model_copy(update={"legs": legs})


def _breakout(req: BacktestRunRequest, name: str, value: Value) -> BacktestRunRequest:
    if req.breakout is None:
        raise ValueError("This setting needs a strategy with a breakout entry.")
    return req.model_copy(update={"breakout": req.breakout.model_copy(update={name: value})})


def with_setting(req: BacktestRunRequest, field: VaryField, value: Value) -> BacktestRunRequest:
    if field in ("stop_loss_pct", "target_pct"):
        changed = _leg_percent(req, field, value)
    elif field in ("range_until", "buffer_pct", "breakout_stop"):
        changed = _breakout(req, "stop_at" if field == "breakout_stop" else field, value)
    elif field == "strike_shift":
        steps = int(value or 0)
        if any(leg.strike_selection != "ATM_OFFSET" for leg in req.legs):
            raise ValueError("Moving strikes works only when every leg is chosen by its distance from ATM.")
        changed = _legs(
            req, lambda leg: {"strike_offset": leg.strike_offset + (steps if leg.option_type == "CE" else -steps)}
        )
    elif field == "days_to_expiry":
        changed = req.model_copy(update={"days_to_expiry": None if value is None else [int(value)]})
    else:
        changed = req.model_copy(update={field: value})
    # model_copy does not check values, so read the result back through the schema.
    return BacktestRunRequest.model_validate(changed.model_dump())


def stats_of(results: Iterable[float]) -> PeriodStats:
    total = peak = fall = 0.0
    values = list(results)
    for value in values:
        total += value
        peak = max(peak, total)
        fall = max(fall, peak - total)
    return PeriodStats(
        trades=len(values),
        net_pnl=round(total, 2),
        win_rate_pct=round(100 * sum(v > 0 for v in values) / len(values), 1) if values else 0.0,
        max_drawdown=round(fall, 2),
    )


def test_strategy(parquet_dir: str | Path, req: BacktestRunRequest) -> BacktestRunResponse:
    """The backtest, plus the same days again with worse fills, since fills decide most results."""
    worse = req.model_copy(update={"slippage_pct": req.slippage_pct + 1.0})
    result, worse_result = run_many(parquet_dir, [req, worse])
    return result.model_copy(update={"worse_fills_pnl": worse_result.total_pnl})


def compare_settings(parquet_dir: str | Path, req: CompareRequest) -> CompareResponse:
    """Run every combination, choose on the earlier dates and check the choice on the later ones."""
    fields = [v.field for v in req.vary]
    if len(set(fields)) != len(fields):
        raise ValueError("Choose two different settings.")
    combos = list(product(*(list(dict.fromkeys(v.values)) for v in req.vary)))
    base = BacktestRunRequest.model_validate(req.base.model_dump())
    made: list[tuple[list[Value], BacktestRunRequest]] = []
    for combo in combos:
        changed = base
        for field, value in zip(fields, combo, strict=True):
            changed = with_setting(changed, field, value)
        made.append((list(combo), changed))
    if len(made) > MAX_VARIANTS:
        raise ValueError(f"That is {len(made)} tests. Choose at most {MAX_VARIANTS}.")

    results = run_many(parquet_dir, [r for _, r in made])
    days = sorted({t.trade_date for res in results for t in res.trades})
    later_from = days[min(len(days) - 1, int(len(days) * EARLIER_SHARE))] if days else None
    variants = []
    for (values, changed), res in zip(made, results, strict=True):
        early = [t.net_pnl for t in res.trades if later_from is not None and t.trade_date < later_from]
        late = [t.net_pnl for t in res.trades if later_from is not None and t.trade_date >= later_from]
        variants.append(
            CompareVariant(
                values=values, is_yours=changed == base, earlier=stats_of(early), later=stats_of(late)
            )
        )
    tradable = [i for i, v in enumerate(variants) if v.earlier.trades]
    best = max(tradable, key=lambda i: variants[i].earlier.net_pnl, default=None)
    rank = (
        None
        if best is None
        else 1 + sum(v.later.net_pnl > variants[best].later.net_pnl for v in variants)
    )
    return CompareResponse(
        fields=fields, later_from=later_from, variants=variants, best_earlier=best, best_earlier_later_rank=rank
    )


def _by_day(trades: list[BacktestTradeRecord]) -> dict[date, float]:
    days: dict[date, float] = defaultdict(float)
    for t in trades:
        days[t.exit_date or t.trade_date] += t.net_pnl
    return days


def _likeness(a: dict[date, float], b: dict[date, float]) -> float | None:
    days = sorted(a.keys() | b.keys())
    if len(days) < 10:
        return None
    try:
        return round(correlation([a.get(d, 0.0) for d in days], [b.get(d, 0.0) for d in days]), 2)
    except StatisticsError:  # one of them never changed
        return None


def run_together(parquet_dir: str | Path, req: TogetherRequest) -> TogetherResponse:
    """Add up the daily results of several strategies run side by side."""
    dates = {"from_date": req.from_date, "to_date": req.to_date}
    results = run_many(parquet_dir, [s.request.model_copy(update=dates) for s in req.strategies])
    daily = [_by_day(res.trades) for res in results]
    total: dict[date, float] = defaultdict(float)
    for days in daily:
        for day, value in days.items():
            total[day] += value
    ordered = sorted(total.items())
    curve, cum, peak = [], 0.0, 0.0
    for day, value in ordered:
        cum += value
        peak = max(peak, cum)
        curve.append(
            BacktestEquityPoint(
                trade_date=day, daily_pnl=round(value, 2), cumulative_pnl=round(cum, 2), drawdown=round(cum - peak, 2)
            )
        )
    return TogetherResponse(
        members=[
            TogetherMember(
                name=s.name,
                stats=stats_of(t.net_pnl for t in res.trades),
                estimated_capital=res.estimated_capital,
            )
            for s, res in zip(req.strategies, results, strict=True)
        ],
        combined=stats_of(value for _, value in ordered),
        likeness=[[1.0 if i == j else _likeness(a, b) for j, b in enumerate(daily)] for i, a in enumerate(daily)],
        equity_curve=curve,
    )



