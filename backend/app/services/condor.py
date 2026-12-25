"""The weekly iron condor rule, and its test on years of real NSE closing prices.

The same functions decide trades in the test and in paper trading, so what was tested is what runs.

Assumptions, on the pessimistic side where there is a choice:
- Entries and early exits happen at NSE's closing price, made worse by slippage on every leg.
- Stops are only checked at each day's close, so an overnight or intraday jump goes past the stop.
- All years use today's lot size and today's tax rates: "what would this cost me now".
- Held to expiry, each option settles at the index close.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import pairwise, product
from pathlib import Path

import duckdb

from app.core.calendar import get_instrument_spec, is_trading_day
from app.quant.black76 import implied_volatility_black76
from app.quant.charges import estimate_leg_charges
from app.schemas.domain import (
    CondorLegSchema,
    CondorRule,
    CondorStatsSchema,
    CondorTestResponse,
    CondorTradeSchema,
    CondorVariantSchema,
    CondorYearSchema,
)
from app.services.eod_history import EOD_SYMBOL, load_index_closes

REALISED_VOL_DAYS = 20
TRADING_DAYS_PER_YEAR = 252
STRIKE_STEP = 50
_MIN_SLIPPAGE = 0.2  # points per leg, about four ticks
_SLIPPAGE_PCT = 1.0

Prices = Mapping[tuple[float, str], float]
Fill = Callable[[tuple[float, str], str], float]  # (contract, side) -> price actually paid


@dataclass(frozen=True, slots=True)
class MarketView:
    """What option prices say about the move to expiry."""

    forward: float
    move: float  # expected move to expiry as a fraction of the index (one standard deviation)
    implied_vol: float  # percent a year, counted in trading days

    @property
    def points(self) -> float:
        return self.forward * self.move


@dataclass(frozen=True, slots=True)
class CondorPlan:
    legs: tuple[tuple[str, str, float], ...]  # (option type, side, strike)
    entry: tuple[float, ...]  # fill price per leg
    credit: float  # points

    def closing_cost(self, fills: tuple[float, ...]) -> float:
        """Points paid to close: buy back the shorts, sell the longs."""
        return sum(
            px if side == "SELL" else -px for (_, side, _), px in zip(self.legs, fills, strict=True)
        )


class NoTrade(Exception):
    """This rule does not trade now; the message is the reason shown to the user."""


class MissingData(NoTrade):
    """No decision was possible, so it is worth trying again."""


def slipped(price: float, side: str, times: float = 1.0) -> float:
    cost = times * max(_MIN_SLIPPAGE, price * _SLIPPAGE_PCT / 100)
    return round(price + cost if side == "BUY" else max(0.05, price - cost), 2)


def _slipped_from(prices: Prices, times: float = 1.0) -> Fill:
    return lambda contract, side: slipped(prices[contract], side, times)


def realised_vol(closes: list[float]) -> float | None:
    """Percent a year from the last 20 daily moves, or None without enough history."""
    recent = closes[-(REALISED_VOL_DAYS + 1) :]
    if len(recent) <= REALISED_VOL_DAYS:
        return None
    moves = [math.log(b / a) for a, b in pairwise(recent)]
    mean = sum(moves) / len(moves)
    variance = sum((m - mean) ** 2 for m in moves) / (len(moves) - 1)
    return math.sqrt(variance * TRADING_DAYS_PER_YEAR) * 100


def read_market(prices: Prices, spot: float, trading_days_left: float) -> MarketView:
    """Read the expected move from the at-the-money options of one expiry."""
    pairs = [
        (abs(prices[(k, "CE")] - prices[(k, "PE")]), k)
        for k, opt in prices
        if opt == "CE" and (k, "PE") in prices and abs(k / spot - 1) < 0.02
    ]
    if not pairs or trading_days_left <= 0:
        raise MissingData("No prices for the at-the-money options")
    _, strike = min(pairs)
    call, put = prices[(strike, "CE")], prices[(strike, "PE")]
    forward = strike + call - put
    # Solved over one "year" so the result is the whole move to expiry, whatever the calendar.
    option, price = ("CE", call) if forward <= strike else ("PE", put)
    move = implied_volatility_black76(price, forward, strike, 1.0, option, r=0.0)  # type: ignore[arg-type]
    yearly = move * math.sqrt(TRADING_DAYS_PER_YEAR / trading_days_left) * 100
    return MarketView(forward, move, yearly)


def plan_condor(
    rule: CondorRule,
    prices: Prices,
    market: MarketView,
    recent_vol: float | None,
    vix: float | None,
    fill: Fill | None = None,
) -> CondorPlan:
    """The condor this rule wants now, or NoTrade with the reason.

    `fill` gives real bid and ask prices when they are known; otherwise slippage is assumed.
    """
    fill = fill or _slipped_from(prices)
    if rule.min_iv_edge is not None:
        if recent_vol is None:
            raise MissingData("Not enough index history to judge option prices")
        if market.implied_vol - recent_vol < rule.min_iv_edge:
            raise NoTrade("Options too cheap to sell")
    if rule.max_vix is not None:
        if vix is None:
            raise MissingData("India VIX is not available")
        if vix > rule.max_vix:
            raise NoTrade("India VIX above the limit")

    gap = rule.strike_distance * market.points
    short_call = math.ceil((market.forward + gap) / STRIKE_STEP) * STRIKE_STEP
    short_put = math.floor((market.forward - gap) / STRIKE_STEP) * STRIKE_STEP
    legs = (
        ("CE", "BUY", float(short_call + rule.wing_points)),
        ("PE", "BUY", float(short_put - rule.wing_points)),
        ("CE", "SELL", float(short_call)),
        ("PE", "SELL", float(short_put)),
    )
    if any((strike, opt) not in prices for opt, _, strike in legs):
        raise MissingData("A strike had no trades")
    entry = tuple(fill((strike, opt), side) for opt, side, strike in legs)
    credit = -sum(px if side == "BUY" else -px for (_, side, _), px in zip(legs, entry, strict=True))
    if credit <= 0:
        raise NoTrade("The condor would pay nothing")
    return CondorPlan(legs, entry, round(credit, 2))


def exit_signal(rule: CondorRule, plan: CondorPlan, cost_to_close: float) -> str | None:
    profit = plan.credit - cost_to_close
    if rule.stop_loss_x is not None and profit <= -rule.stop_loss_x * plan.credit:
        return "Stop loss"
    if rule.target_pct is not None and profit >= plan.credit * rule.target_pct / 100:
        return "Target"
    return None


def closing_fills(
    plan: CondorPlan, prices: Prices, fill: Fill | None = None
) -> tuple[float, ...] | None:
    fill = fill or _slipped_from(prices)
    if any((strike, opt) not in prices for opt, _, strike in plan.legs):
        return None
    return tuple(
        fill((strike, opt), "BUY" if side == "SELL" else "SELL")
        for opt, side, strike in plan.legs
    )


def settlement_fills(plan: CondorPlan, index_close: float) -> tuple[float, ...]:
    return tuple(
        round(max(0.0, index_close - k if opt == "CE" else k - index_close), 2)
        for opt, _, k in plan.legs
    )


def condor_charges(
    plan: CondorPlan, fills: tuple[float, ...], quantity: int, settled: bool, on: date | None = None
) -> float:
    total = 0.0
    for (opt, side, _), entry, out in zip(plan.legs, plan.entry, fills, strict=True):
        other = "SELL" if side == "BUY" else "BUY"
        total += estimate_leg_charges(entry, quantity, side, opt, on_date=on).total  # type: ignore[arg-type]
        total += estimate_leg_charges(out, quantity, other, opt, on_date=on, settled=settled).total  # type: ignore[arg-type]
    return round(total, 2)


# ------------------------------------------------------------------ the test


@dataclass(slots=True)
class _Tape:
    """Every stored closing price of one expiry, over its last trading days."""

    expiry: date
    prices: dict[date, dict[tuple[float, str], float]] = field(default_factory=dict)
    views: dict[date, MarketView | None] = field(default_factory=dict)


def _iter_tapes(parquet_dir: str | Path, start: date, end: date) -> Iterator[_Tape]:
    """Prices for each expiry, oldest first. Reads three months at a time to stay small in memory."""
    root = Path(parquet_dir) / f"symbol={EOD_SYMBOL}"
    month = start.replace(day=1)
    while month <= end:
        following = (month + timedelta(days=93)).replace(day=1)
        first, last = max(start, month), min(end, following - timedelta(days=1))
        # Entry days can fall in the month before the first expiry.
        wanted = {(month - timedelta(days=1)).replace(day=1)}
        wanted |= {(month + timedelta(days=d)).replace(day=1) for d in range((last - month).days + 1)}
        files = [
            str(f)
            for m in sorted(wanted)
            if (f := root / f"year={m.year}" / f"month={m.month:02d}" / "data.parquet").exists()
        ]
        if files:
            yield from _read_tapes(files, first, last)
        month = following


def _read_tapes(files: list[str], first: date, last: date) -> list[_Tape]:
    with duckdb.connect(":memory:") as con:
        con.execute("SET memory_limit='96MB'; SET threads=1;")
        cursor = con.execute(
            "SELECT expiry, trade_date, strike, option_type, close "
            "FROM read_parquet(?, hive_partitioning=false) "
            "WHERE expiry BETWEEN ? AND ? AND trade_date >= expiry - INTERVAL 14 DAY "
            "AND trade_date < expiry AND volume > 0 AND close > 0 ORDER BY expiry, trade_date",
            [files, first, last],
        )
        tapes: dict[date, _Tape] = {}
        while rows := cursor.fetchmany(10_000):
            for expiry, day, strike, opt, close in rows:
                tape = tapes.setdefault(expiry, _Tape(expiry))
                tape.prices.setdefault(day, {})[(strike, opt)] = close
    return list(tapes.values())


@dataclass(slots=True)
class _Index:
    days: list[date]
    closes: list[float]
    vix: list[float]
    position: dict[date, int]
    vols: list[float | None]

    @classmethod
    def load(cls, parquet_dir: str | Path) -> _Index:
        rows = load_index_closes(parquet_dir)
        closes = [r[1] for r in rows]
        return cls(
            days=[r[0] for r in rows],
            closes=closes,
            vix=[r[2] for r in rows],
            position={r[0]: i for i, r in enumerate(rows)},
            vols=[realised_vol(closes[max(0, i - REALISED_VOL_DAYS) : i + 1]) for i in range(len(rows))],
        )


def _view(tape: _Tape, day: date, index: _Index) -> MarketView:
    if day not in tape.views:
        i = index.position[day]
        try:
            days_left = index.position[tape.expiry] - i
            tape.views[day] = read_market(tape.prices.get(day, {}), index.closes[i], days_left)
        except NoTrade:
            tape.views[day] = None
    view = tape.views[day]
    if view is None:
        raise MissingData("No prices for the at-the-money options")
    return view


def _run_expiry(
    rule: CondorRule, tape: _Tape, index: _Index, quantity: int, slippage_times: float = 1.0
) -> CondorTradeSchema:
    last = index.position.get(tape.expiry)
    if last is None:
        raise NoTrade("The expiry date was moved by a holiday")
    first = last - rule.days_before_expiry
    if first < 0:
        raise MissingData("No stored prices on the entry day")
    day = index.days[first]
    prices = tape.prices.get(day)
    if prices is None:
        raise MissingData("No stored prices on the entry day")
    market = _view(tape, day, index)
    fill = _slipped_from(prices, slippage_times)
    plan = plan_condor(rule, prices, market, index.vols[first], index.vix[first], fill)

    out, reason, settled = last, "Held to expiry", True
    fills = settlement_fills(plan, index.closes[last])
    for i in range(first + 1, last):
        later = tape.prices.get(index.days[i], {})
        closing = closing_fills(plan, later, _slipped_from(later, slippage_times))
        if closing is None:
            continue  # a leg did not trade that day, so nothing could have been closed
        signal = exit_signal(rule, plan, plan.closing_cost(closing))
        if signal is not None:
            out, reason, settled, fills = i, signal, False, closing
            break

    gross = (plan.credit - plan.closing_cost(fills)) * quantity
    charges = condor_charges(plan, fills, quantity, settled)
    return CondorTradeSchema(
        expiry=tape.expiry,
        entry_date=day,
        exit_date=index.days[out],
        spot_entry=round(index.closes[first], 2),
        spot_exit=round(index.closes[out], 2),
        credit=plan.credit,
        max_risk=round((rule.wing_points - plan.credit) * quantity, 2),
        gross_pnl=round(gross, 2),
        charges=charges,
        net_pnl=round(gross - charges, 2),
        exit_reason=reason,
        edge=round(market.implied_vol - (index.vols[first] or market.implied_vol), 2),
        legs=[
            CondorLegSchema(option_type=o, side=s, strike=k, entry_price=e, exit_price=x)  # type: ignore[arg-type]
            for (o, s, k), e, x in zip(plan.legs, plan.entry, fills, strict=True)
        ],
    )


def summarise(results: list[float]) -> CondorStatsSchema:
    wins = [p for p in results if p > 0]
    losses = [p for p in results if p <= 0]
    total = peak = drawdown = 0.0
    for pnl in results:
        total += pnl
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
    return CondorStatsSchema(
        trades=len(results),
        wins=len(wins),
        win_rate_pct=round(100 * len(wins) / len(results), 1) if results else 0.0,
        net_pnl=round(total, 2),
        avg_win=round(sum(wins) / len(wins), 2) if wins else 0.0,
        avg_loss=round(sum(losses) / len(losses), 2) if losses else 0.0,
        worst_trade=round(min(results, default=0.0), 2),
        max_drawdown=round(drawdown, 2),
        profit_factor=round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
    )


def _variants(rule: CondorRule) -> list[CondorRule]:
    """Every nearby setting, so one lucky combination can't pass for an edge."""
    edge = rule.min_iv_edge if rule.min_iv_edge is not None else 0.0
    return [
        rule.model_copy(
            update={
                "days_before_expiry": days,
                "strike_distance": distance,
                "wing_points": wing,
                "min_iv_edge": floor,
            }
        )
        for days, distance, wing, floor in product(
            (1, 2, 3, 4), (1.0, 1.25, 1.5, 1.75), (100, 200, 300), (edge, None)
        )
    ]


def run_condor_test(
    parquet_dir: str | Path, rule: CondorRule, start: date | None = None, end: date | None = None
) -> CondorTestResponse:
    index = _Index.load(parquet_dir)
    if not index.days:
        raise ValueError("No daily NSE prices are stored yet. Download them first.")
    start = max(start or index.days[0], index.days[0])
    end = min(end or index.days[-1], index.days[-1])
    if end <= start:
        raise ValueError("The end date must be after the start date.")
    split = end - timedelta(days=365)
    lot_size = get_instrument_spec("NIFTY").lot_size
    quantity = rule.lots * lot_size

    unfiltered = rule.model_copy(update={"min_iv_edge": None, "max_vix": None})
    rules = [rule, unfiltered, *_variants(rule)]
    main: list[CondorTradeSchema] = []
    results: list[list[tuple[date, float]]] = [[] for _ in rules]  # (expiry, net) for every rule
    worse_fills: list[float] = []
    skipped: Counter[str] = Counter()
    for tape in _iter_tapes(parquet_dir, start, end):
        for i, candidate in enumerate(rules):
            try:
                trade = _run_expiry(candidate, tape, index, quantity)
            except NoTrade as exc:
                if i == 0:
                    skipped[str(exc)] += 1
                continue
            results[i].append((trade.expiry, trade.net_pnl))
            if i == 0:
                main.append(trade)
        with suppress(NoTrade):
            worse_fills.append(
                _run_expiry(rule, tape, index, quantity, slippage_times=3.0).net_pnl
            )

    years: dict[int, list[float]] = {}
    for t in main:
        years.setdefault(t.expiry.year, []).append(t.net_pnl)
    return CondorTestResponse(
        from_date=start,
        to_date=end,
        last_year_from=split,
        lot_size=lot_size,
        overall=summarise([t.net_pnl for t in main]),
        earlier=summarise([t.net_pnl for t in main if t.expiry < split]),
        last_year=summarise([t.net_pnl for t in main if t.expiry >= split]),
        without_filter=summarise([net for _, net in results[1]]),
        worse_fills=summarise(worse_fills),
        years=[
            CondorYearSchema(year=y, trades=len(p), net_pnl=round(sum(p), 2))
            for y, p in sorted(years.items())
        ],
        variants=[
            CondorVariantSchema(
                days_before_expiry=v.days_before_expiry,
                strike_distance=v.strike_distance,
                wing_points=v.wing_points,
                filtered=v.min_iv_edge is not None,
                trades=len(rows),
                earlier_pnl=round(sum(net for expiry, net in rows if expiry < split), 2),
                last_year_pnl=round(sum(net for expiry, net in rows if expiry >= split), 2),
                max_drawdown=summarise([net for _, net in rows]).max_drawdown,
            )
            for v, rows in zip(rules[2:], results[2:], strict=True)
        ],
        skipped=dict(skipped),
        trades=main,
    )


def results_for(
    parquet_dir: str | Path, rule: CondorRule, expiries: list[date]
) -> dict[date, float]:
    """Net result per expiry in the closing-price test, to compare with paper trades."""
    index = _Index.load(parquet_dir)
    quantity = rule.lots * get_instrument_spec("NIFTY").lot_size
    out: dict[date, float] = {}
    for tape in _iter_tapes(parquet_dir, min(expiries), max(expiries)):
        if tape.expiry in expiries:
            try:
                out[tape.expiry] = _run_expiry(rule, tape, index, quantity).net_pnl
            except NoTrade:
                continue
    return out


# ------------------------------------------------------------ is it worth selling?

MIN_DAYS_LEFT = 2  # the check looks at the nearest expiry with at least this much time left


def edge_history(parquet_dir: str | Path) -> list[tuple[date, date, MarketView, float]]:
    """(day, expiry, market view, edge) for every stored day, oldest first."""
    index = _Index.load(parquet_dir)
    if not index.days:
        return []
    out: list[tuple[date, date, MarketView, float]] = []
    seen: set[date] = set()
    for tape in _iter_tapes(parquet_dir, index.days[0], index.days[-1] + timedelta(days=14)):
        for day in tape.prices:
            i = index.position[day]
            recent = index.vols[i]
            if day in seen or recent is None:
                continue
            left = _days_left(index, day, tape.expiry)
            if left < MIN_DAYS_LEFT:
                continue
            seen.add(day)
            try:
                view = read_market(tape.prices[day], index.closes[i], left)
            except NoTrade:
                continue
            out.append((day, tape.expiry, view, view.implied_vol - recent))
    return sorted(out, key=lambda row: row[0])


def _days_left(index: _Index, day: date, expiry: date) -> int:
    if expiry in index.position:
        return index.position[expiry] - index.position[day]
    stored = len(index.days) - 1 - index.position[day]
    last = index.days[-1]
    return stored + sum(
        is_trading_day(last + timedelta(days=i)) for i in range(1, (expiry - last).days + 1)
    )
