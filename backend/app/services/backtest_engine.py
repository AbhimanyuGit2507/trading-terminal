"""Rule-based options backtests over the stored 1-minute history.

What the results assume, on purpose on the pessimistic side:
- Entries happen at the close of the entry minute; stops and targets use each minute's high and low.
- If a stop and a target are both touched in the same minute, the stop is taken.
- A day where any leg can't be priced is skipped and counted, never traded with a leg missing.
- Days with only modelled prices are skipped unless asked for.
- An entry that waits for a price fills at that price, or at the open if the price gapped past it.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

from app.core.calendar import (
    IST,
    InstrumentSpec,
    get_expiries,
    get_instrument_spec,
    is_trading_day,
    shift_to_previous_trading_day,
    time_to_expiry_years,
)
from app.quant.black76 import greeks_black76_scalar, implied_volatility_black76
from app.quant.charges import estimate_leg_charges
from app.quant.margin import estimate_portfolio_margin
from app.quant.payoff import PayoffLeg
from app.schemas.domain import (
    BacktestEquityPoint,
    BacktestLegRule,
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestTradeRecord,
)
from app.services.eod_history import load_index_closes
from app.services.historical_ingestor import source_sql, with_source_column

_OPEN_MIN = 9 * 60 + 15
_LAST_BARS_MIN = 15 * 60 + 25  # a stored day must reach this far to know its close
_ENTRY_GRACE_MIN = 5  # accept the first bar up to this long after the entry time


@dataclass(slots=True)
class _Bar:
    open: float
    high: float
    low: float
    close: float
    iv: float


@dataclass(slots=True)
class _Position:
    rule: BacktestLegRule
    strike: float
    lots: int
    lot_size: int
    cost: float  # screen price at entry, before slippage
    last_price: float
    last_iv: float
    reentries_left: int = 0
    entry_ts: datetime | None = None  # None: still waiting for its trigger price
    trigger: float = 0.0
    trigger_above: bool = False
    entry_price: float = 0.0
    best: float = 0.0
    sl_level: float | None = None
    target_level: float | None = None
    exit_price: float | None = None
    exit_reason: str | None = None

    @property
    def waiting(self) -> bool:
        return self.entry_ts is None

    @property
    def sign(self) -> int:
        return 1 if self.rule.side == "BUY" else -1

    @property
    def quantity(self) -> int:
        return self.lots * self.lot_size

    def pnl(self) -> float:
        if self.waiting:
            return 0.0
        px = self.exit_price if self.exit_price is not None else self.last_price
        return (px - self.entry_price) * self.quantity * self.sign


@dataclass(slots=True)
class _Trade:
    entry_ts: datetime
    expiry: date
    exit_day: date | None  # None: decided when the next trading day is reached (BTST)
    spot_entry: float
    positions: list[_Position]
    capital: float
    last_ts: datetime
    last_spot: float
    locked: bool = False
    estimated: bool = False
    exit_reason: str | None = None


@dataclass(slots=True)
class _Day:
    """One trading day held in a DuckDB temp table; only the needed contracts are pulled out."""

    con: duckdb.DuckDBPyConnection
    day: date
    recorded: dict[date, bool]
    index: dict[datetime, tuple[float, float]] = field(default_factory=dict)

    def chain_at(self, ts: datetime, expiry: date) -> list[tuple[float, str, float, float]]:
        return self.con.execute(
            "SELECT strike, option_type, close, iv FROM day WHERE timestamp_ist = ? AND expiry = ?",
            [ts, expiry],
        ).fetchall()

    def first_bar(self, expiry: date, from_minute: int) -> datetime | None:
        row = self.con.execute(
            "SELECT min(timestamp_ist) FROM day WHERE expiry = ? "
            "AND hour(timestamp_ist) * 60 + minute(timestamp_ist) BETWEEN ? AND ?",
            [expiry, from_minute, from_minute + _ENTRY_GRACE_MIN],
        ).fetchone()
        return row[0] if row else None

    def contract(self, expiry: date, strike: float, opt: str) -> dict[datetime, _Bar]:
        rows = self.con.execute(
            "SELECT timestamp_ist, open, high, low, close, iv FROM day "
            "WHERE expiry = ? AND strike = ? AND option_type = ? AND close > 0",
            [expiry, strike, opt],
        ).fetchall()
        return {r[0]: _Bar(r[1], r[2], r[3], r[4], r[5] or 0.0) for r in rows}


def _hhmm_to_minutes(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time format: {hhmm}")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"Time out of range: {hhmm}")
    return hh * 60 + mm


def _minutes(ts: datetime) -> int:
    return ts.hour * 60 + ts.minute


def _select_strike(
    rule: BacktestLegRule,
    chain: list[tuple[float, str, float, float]],
    spot: float,
    futures_px: float,
    t_years: float,
    step: int,
) -> tuple[float, float, float] | None:
    """(strike, price, iv) for the rule, or None if that strike was not recorded."""
    candidates = [r for r in chain if r[1] == rule.option_type and r[2] > 0]
    if not candidates:
        return None
    if rule.strike_selection == "ATM_OFFSET":
        target = float(round(spot / step) * step + rule.strike_offset * step)
        row = next((r for r in candidates if r[0] == target), None)
    elif rule.strike_selection == "PREMIUM":
        row = min(candidates, key=lambda r: abs(r[2] - rule.target_value))
    else:
        want = max(0.01, min(0.99, abs(rule.target_value)))

        def delta_gap(r: tuple[float, str, float, float]) -> float:
            iv = r[3] if r[3] > 0.01 else 0.15
            g = greeks_black76_scalar(futures_px, r[0], max(t_years, 1e-4), iv, r[1], r=0.0)  # type: ignore[arg-type]
            return abs(abs(g.delta) - want)

        row = min(candidates, key=delta_gap)
    return (row[0], row[2], row[3]) if row else None


def _slip(price: float, side: str, pct: float) -> float:
    """Worse than the screen price by the slippage: pay more to buy, receive less to sell."""
    factor = 1 + pct / 100 if side == "BUY" else 1 - pct / 100
    return round(max(0.0, price * factor), 2)


def _month_files(sym_dir: Path, start: date, end: date) -> list[Path]:
    files: list[Path] = []
    for path in sorted(sym_dir.rglob("data.parquet")):
        try:
            year = int(path.parent.parent.name.split("=", 1)[1])
            month = int(path.parent.name.split("=", 1)[1])
        except (IndexError, ValueError):
            continue
        if (start.year, start.month) <= (year, month) <= (end.year, end.month):
            files.append(path)
    return files


def _iter_days(sym_dir: Path, start: date, end: date) -> Iterator[_Day]:
    """Yield one day at a time so a year of history fits in a small server's memory."""
    for path in _month_files(sym_dir, start, end):
        with duckdb.connect(":memory:") as con:
            con.execute("SET memory_limit='96MB'; SET threads=1;")
            source = with_source_column(con, path)
            days = con.execute(
                f"SELECT DISTINCT CAST(timestamp_ist AS DATE) AS d FROM {source} "
                "WHERE d BETWEEN ? AND ? ORDER BY d",
                [start, end],
            ).fetchall()
            for (day,) in days:
                begin = datetime(day.year, day.month, day.day)
                con.execute(
                    f"""
                    CREATE OR REPLACE TEMP TABLE day AS
                    SELECT * FROM (
                        SELECT * REPLACE ({source_sql()} AS source) FROM (
                            SELECT * FROM {source}
                            WHERE timestamp_ist >= ? AND timestamp_ist < ?
                        )
                    )
                    QUALIFY source = 'dhan'
                        OR NOT bool_or(source = 'dhan') OVER (PARTITION BY expiry)
                    """,
                    [begin, begin + timedelta(days=1)],
                )
                recorded = dict(
                    con.execute(
                        "SELECT expiry, bool_and(source = 'dhan') FROM day GROUP BY expiry"
                    ).fetchall()
                )
                index = {
                    r[0]: (r[1], r[2])
                    for r in con.execute(
                        "SELECT timestamp_ist, any_value(spot_close), any_value(futures_close) "
                        "FROM day GROUP BY timestamp_ist ORDER BY timestamp_ist"
                    ).fetchall()
                }
                yield _Day(con, day, recorded, index)


def _trading_days_left(day: date, expiry: date) -> int:
    return sum(
        is_trading_day(day + timedelta(days=i)) for i in range(1, (expiry - day).days + 1)
    )


class _Backtest:
    def __init__(
        self, req: BacktestRunRequest, closes: dict[date, tuple[float, float]] | None = None
    ) -> None:
        self.req = req
        self.closes = closes or {}  # day -> (NIFTY close, India VIX close)
        self.last_day: tuple[date, float] | None = None  # the stored day before, and its last price
        self.filtered = 0
        self.entry_min = _hhmm_to_minutes(req.entry_time)
        self.exit_min = _hhmm_to_minutes(req.exit_time)
        if req.strategy_type == "intraday" and self.exit_min <= self.entry_min:
            raise ValueError("Exit time must be after entry time for an intraday strategy.")
        self.open: list[_Trade] = []
        self.done: list[tuple[date, BacktestTradeRecord]] = []
        self.capitals: list[float] = []
        self.skipped: Counter[str] = Counter()
        self.days_tested = 0
        self.never_triggered = 0

    # ------------------------------------------------------------- choosing

    def _pick_expiry(self, day: date) -> date:
        listed = get_expiries(self.req.symbol, day, count=12)
        if self.req.strategy_type != "intraday":
            listed = [e for e in listed if e.expiry_date > day]  # must survive the night
        if self.req.expiry_rule == "MONTHLY":
            return next(e.expiry_date for e in listed if e.is_monthly)
        return listed[1 if self.req.expiry_rule == "NEXT" else 0].expiry_date

    def _previous_close(self, before: date) -> float | None:
        if self.req.symbol == "NIFTY" and before in self.closes:
            return self.closes[before][0]
        if self.last_day is not None and self.last_day[0] == before:
            return self.last_day[1]
        return None

    def _passes_filters(self, day: _Day) -> bool:
        """The VIX and opening gap filters, from what was known when the market opened."""
        req = self.req
        before = shift_to_previous_trading_day(day.day - timedelta(days=1))
        if req.vix_min is not None or req.vix_max is not None:
            if before not in self.closes:
                self.skipped["India VIX not stored for the day before"] += 1
                return False
            vix = self.closes[before][1]
            if vix < (req.vix_min or 0.0) or vix > (req.vix_max or math.inf):
                self.filtered += 1
                return False
        if req.gap_min_pct is not None or req.gap_max_pct is not None:
            close, first = self._previous_close(before), min(day.index)
            if close is None or _minutes(first) > _OPEN_MIN + _ENTRY_GRACE_MIN:
                self.skipped["Opening gap not known"] += 1
                return False
            gap = abs(day.index[first][0] / close - 1) * 100
            if gap < (req.gap_min_pct or 0.0) or (req.gap_max_pct is not None and gap > req.gap_max_pct):
                self.filtered += 1
                return False
        return True

    def _try_enter(self, day: _Day) -> _Trade | None:
        req = self.req
        if day.day.weekday() not in req.weekdays:
            return None
        if req.strategy_type == "positional" and self.open:
            return None
        expiry = self._pick_expiry(day.day)
        if req.expiry_only and expiry != day.day:
            return None
        if req.days_to_expiry and _trading_days_left(day.day, expiry) not in req.days_to_expiry:
            return None
        if not self._passes_filters(day):
            return None
        if expiry not in day.recorded:
            self.skipped["No prices stored for that expiry"] += 1
            return None
        if not day.recorded[expiry] and not req.allow_modelled:
            self.skipped["Only estimated prices stored"] += 1
            return None
        ts = day.first_bar(expiry, self.entry_min)
        if ts is None:
            self.skipped["No prices at the entry time"] += 1
            return None

        spot, fut = day.index[ts]
        spec = get_instrument_spec(req.symbol, expiry)
        t_years = max(time_to_expiry_years(ts.replace(tzinfo=IST), expiry), 1.0 / (365.0 * 24.0))
        chain = day.chain_at(ts, expiry)
        positions: list[_Position] = []
        for rule in req.legs:
            picked = _select_strike(rule, chain, spot, fut, t_years, spec.strike_step)
            if picked is None:
                self.skipped["A leg's strike was not recorded"] += 1
                return None
            strike, price, iv = picked
            pos = self._new_leg(rule, strike, price, iv, spec.lot_size, self._reentries(rule))
            if rule.wait_trade_pct:
                pos.trigger = price * (1 + rule.wait_trade_pct / 100)
                pos.trigger_above = rule.wait_trade_pct > 0
            else:
                self._fill(pos, price, ts)
            positions.append(pos)
        self.days_tested += 1
        capital = self._capital(positions, expiry, spot, fut, ts, spec)
        self.capitals.append(capital)
        exit_day = {"intraday": day.day, "positional": expiry}.get(req.strategy_type)
        return _Trade(
            entry_ts=ts,
            expiry=expiry,
            exit_day=exit_day,
            spot_entry=spot,
            positions=positions,
            capital=capital,
            last_ts=ts,
            last_spot=spot,
            estimated=not day.recorded[expiry],
        )

    @staticmethod
    def _reentries(rule: BacktestLegRule) -> int:
        return 0 if rule.reentry == "NONE" else rule.max_reentries

    @staticmethod
    def _new_leg(
        rule: BacktestLegRule, strike: float, price: float, iv: float, lot_size: int, reentries: int
    ) -> _Position:
        return _Position(
            rule=rule,
            strike=strike,
            lots=rule.lots,
            lot_size=lot_size,
            cost=price,
            last_price=price,
            last_iv=iv,
            reentries_left=reentries,
        )

    def _fill(self, pos: _Position, price: float, ts: datetime) -> None:
        rule = pos.rule
        entry = _slip(price, rule.side, self.req.slippage_pct)
        pos.entry_ts, pos.cost, pos.entry_price, pos.best = ts, price, entry, entry
        if rule.stop_loss_pct:
            pos.sl_level = entry * (1 - pos.sign * rule.stop_loss_pct / 100)
        if rule.target_pct:
            pos.target_level = entry * (1 + pos.sign * rule.target_pct / 100)

    def _reenter(self, trade: _Trade, old: _Position, day: _Day, ts: datetime, spot: float, fut: float) -> None:
        """Open or queue the replacement for a leg that was just stopped out."""
        rule, left = old.rule, old.reentries_left - 1
        if rule.reentry == "COST":
            pos = self._new_leg(rule, old.strike, old.cost, old.last_iv, old.lot_size, left)
            pos.last_price = old.last_price
            pos.trigger = old.cost
            pos.trigger_above = old.cost > (old.exit_price or 0.0)
        else:
            t_years = max(time_to_expiry_years(ts.replace(tzinfo=IST), trade.expiry), 1e-5)
            step = get_instrument_spec(self.req.symbol, trade.expiry).strike_step
            picked = _select_strike(rule, day.chain_at(ts, trade.expiry), spot, fut, t_years, step)
            if picked is None:
                return  # no recorded price to enter at
            pos = self._new_leg(rule, *picked, old.lot_size, left)
            self._fill(pos, picked[1], ts)
        trade.positions.append(pos)

    def _try_trigger(self, pos: _Position, bar: _Bar, ts: datetime) -> bool:
        if not (bar.high >= pos.trigger if pos.trigger_above else bar.low <= pos.trigger):
            return False
        pick = max if pos.trigger_above else min
        self._fill(pos, pick(pos.trigger, bar.open), ts)
        return True

    def _capital(
        self,
        positions: list[_Position],
        expiry: date,
        spot: float,
        fut: float,
        ts: datetime,
        spec: InstrumentSpec,
    ) -> float:
        legs = [
            PayoffLeg(
                leg_id=f"bt-{i}",
                symbol=self.req.symbol,
                expiry=expiry,
                option_type=p.rule.option_type,
                side=p.rule.side,
                lots=p.lots,
                lot_size=p.lot_size,
                entry_price=p.entry_price or p.cost,
                entry_iv=p.last_iv if p.last_iv > 0.01 else 0.14,
                strike=p.strike,
                forward_at_base=fut,
                exchange=spec.exchange,
            )
            for i, p in enumerate(positions)
        ]
        return estimate_portfolio_margin(legs, spot, ts.replace(tzinfo=IST), r=0.0).total_margin

    # -------------------------------------------------------------- running

    def run_day(self, day: _Day) -> None:
        for trade in list(self.open):
            if trade.exit_day is None:
                trade.exit_day = day.day  # BTST: out on the first trading day after entry
            self._advance(trade, day)
        # An overnight trade can end in the morning and a new one start the same day.
        entered = self._try_enter(day)
        if entered is not None:
            self.open.append(entered)
            self._advance(entered, day)
        last = max(day.index)
        self.last_day = (day.day, day.index[last][0]) if _minutes(last) >= _LAST_BARS_MIN else None

    def _advance(self, trade: _Trade, day: _Day) -> None:
        if trade.expiry < day.day:  # its expiry day is missing from the stored data
            self._finish(trade, "Last stored price before expiry")
            return
        series: dict[tuple[float, str], dict[datetime, _Bar]] = {}

        def bar_of(pos: _Position, at: datetime) -> _Bar | None:
            key = (pos.strike, pos.rule.option_type)
            if key not in series:
                series[key] = day.contract(trade.expiry, *key)
            return series[key].get(at)

        is_exit_day = trade.exit_day == day.day
        for ts, (spot, fut) in day.index.items():
            if ts <= trade.entry_ts:
                continue
            trade.last_ts, trade.last_spot = ts, spot
            leaving = is_exit_day and _minutes(ts) >= self.exit_min
            self._step(trade, day, ts, spot, fut, bar_of, may_enter=not leaving)
            if trade.exit_reason is not None:
                self._finish(trade, trade.exit_reason)
                return
            if leaving:
                self._finish(trade, f"Time Exit ({self.req.exit_time})")
                return
        if is_exit_day:
            self._finish(trade, "Last price of the day")

    def _step(
        self,
        trade: _Trade,
        day: _Day,
        ts: datetime,
        spot: float,
        fut: float,
        bar_of: Callable[[_Position, datetime], _Bar | None],
        may_enter: bool,
    ) -> None:
        stopped: list[_Position] = []
        for pos in trade.positions:
            if pos.exit_price is not None:
                continue
            bar = bar_of(pos, ts)
            if pos.waiting:
                if bar is None or not may_enter or not self._try_trigger(pos, bar, ts):
                    continue
                # Only the close is known to come after the entry within this minute.
                bar = _Bar(bar.close, bar.close, bar.close, bar.close, bar.iv)
            if bar is None:
                self._estimate(trade, pos, ts, fut)
                bar = _Bar(pos.last_price, pos.last_price, pos.last_price, pos.last_price, 0.0)
            else:
                pos.last_price = bar.close
                pos.last_iv = bar.iv if bar.iv > 0.01 else self._iv(pos, trade.expiry, ts, fut)
            if self._check_leg(pos, bar):
                stopped.append(pos)
        if stopped and self.req.move_sl_to_cost:
            for pos in trade.positions:
                if pos.exit_price is None and not pos.waiting:
                    pos.sl_level = pos.entry_price
        if may_enter:
            for pos in stopped:
                if pos.reentries_left > 0:
                    self._reenter(trade, pos, day, ts, spot, fut)

        if all(p.exit_price is not None for p in trade.positions):
            trade.exit_reason = ", ".join(sorted({p.exit_reason or "Exited" for p in trade.positions}))
            return
        mtm = sum(p.pnl() for p in trade.positions)
        req = self.req
        if req.overall_sl_inr is not None and mtm <= -req.overall_sl_inr:
            trade.exit_reason = "Portfolio Max Loss"
        elif req.overall_target_inr is not None and mtm >= req.overall_target_inr:
            trade.exit_reason = "Portfolio Target"
        elif trade.locked and mtm <= req.lock_profit_floor_inr:
            trade.exit_reason = "Locked Profit"
        elif req.lock_profit_trigger_inr is not None and mtm >= req.lock_profit_trigger_inr:
            trade.locked = True

    def _check_leg(self, pos: _Position, bar: _Bar) -> bool:
        """Apply stop, trailing stop and target to one bar. True when a stop was hit."""
        long = pos.sign > 0
        worst, best = (bar.low, bar.high) if long else (bar.high, bar.low)

        levels = [(pos.sl_level, "Leg SL")]
        trail = pos.rule.trail_sl_pct
        in_profit = pos.best > pos.entry_price if long else pos.best < pos.entry_price
        if trail and in_profit:  # best price of earlier minutes only
            levels.append((pos.best * (1 - pos.sign * trail / 100), "Leg Trail SL"))
        for level, reason in levels:
            if level is not None and (worst <= level if long else worst >= level):
                # A gap through the stop fills at the open, not at the stop.
                fill = min(level, bar.open) if long else max(level, bar.open)
                self._close(pos, fill, reason)
                return True
        target = pos.target_level
        if target is not None and (best >= target if long else best <= target):
            self._close(pos, target, "Leg Target")
            return False
        pos.best = max(pos.best, best) if long else min(pos.best, best)
        return False

    def _close(self, pos: _Position, price: float, reason: str) -> None:
        side = "SELL" if pos.sign > 0 else "BUY"
        pos.exit_price = _slip(price, side, self.req.slippage_pct)
        pos.exit_reason = reason

    @staticmethod
    def _iv(pos: _Position, expiry: date, ts: datetime, fut: float) -> float:
        t = max(time_to_expiry_years(ts.replace(tzinfo=IST), expiry), 1e-5)
        iv = implied_volatility_black76(pos.last_price, fut, pos.strike, t, pos.rule.option_type, r=0.0)
        return iv if iv > 0.01 else pos.last_iv

    @staticmethod
    def _estimate(trade: _Trade, pos: _Position, ts: datetime, fut: float) -> None:
        """The strike moved out of the recorded range: price it from its last known IV."""
        t = max(time_to_expiry_years(ts.replace(tzinfo=IST), trade.expiry), 0.0)
        iv = pos.last_iv if pos.last_iv > 0.01 else 0.14
        price = greeks_black76_scalar(fut, pos.strike, t, iv, pos.rule.option_type, r=0.0).price
        pos.last_price = round(max(0.05, price), 2)
        trade.estimated = True

    def _finish(self, trade: _Trade, reason: str) -> None:
        self.open.remove(trade)
        filled = [p for p in trade.positions if p.entry_ts is not None]
        if not filled:
            self.never_triggered += 1
            return
        first_entry = min(p.entry_ts for p in filled if p.entry_ts is not None)
        spec = get_instrument_spec(self.req.symbol, trade.expiry)
        gross = charges = 0.0
        parts: list[str] = []
        exit_day = trade.last_ts.date()
        for pos in filled:
            entered = pos.entry_ts or first_entry
            if pos.exit_price is None:
                self._close(pos, pos.last_price, reason)
            exit_px = pos.exit_price or 0.0
            gross += pos.pnl()
            if self.req.include_charges:
                for price, side, when in (
                    (pos.entry_price, pos.rule.side, entered.date()),
                    (exit_px, "SELL" if pos.sign > 0 else "BUY", exit_day),
                ):
                    charges += estimate_leg_charges(
                        price, pos.quantity, side, pos.rule.option_type, spec.exchange, on_date=when  # type: ignore[arg-type]
                    ).total
            parts.append(
                f"{'B' if pos.sign > 0 else 'S'} {pos.strike:g}{pos.rule.option_type} "
                f"{'' if entered == trade.entry_ts else f'at {entered:%H:%M} '}"
                f"({pos.entry_price:.1f}->{exit_px:.1f})"
            )
        self.done.append(
            (
                exit_day,
                BacktestTradeRecord(
                    trade_date=first_entry.date(),
                    exit_date=exit_day,
                    expiry=trade.expiry,
                    entry_time=first_entry.strftime("%H:%M"),
                    exit_time=trade.last_ts.strftime("%H:%M"),
                    spot_entry=round(trade.spot_entry, 2),
                    spot_exit=round(trade.last_spot, 2),
                    gross_pnl=round(gross, 2),
                    charges=round(charges, 2),
                    net_pnl=round(gross - charges, 2),
                    exit_reason=reason,
                    legs_summary=" | ".join(parts),
                    estimated=trade.estimated,
                ),
            )
        )

    # -------------------------------------------------------------- results

    def result(self) -> BacktestRunResponse:
        for trade in list(self.open):
            self._finish(trade, "Still open at the end of the data")
        trades = [t for _, t in sorted(self.done, key=lambda item: item[0])]

        cum = peak = max_dd = 0.0
        curve: list[BacktestEquityPoint] = []
        streak = max_win = max_loss = 0
        for t in trades:
            cum = round(cum + t.net_pnl, 2)
            peak = max(peak, cum)
            drawdown = round(cum - peak, 2)
            max_dd = min(max_dd, drawdown)
            curve.append(
                BacktestEquityPoint(
                    trade_date=t.exit_date or t.trade_date,
                    daily_pnl=t.net_pnl,
                    cumulative_pnl=cum,
                    drawdown=drawdown,
                )
            )
            won = t.net_pnl > 0
            streak = (max(streak, 0) + 1) if won else (min(streak, 0) - 1)
            max_win, max_loss = max(max_win, streak), max(max_loss, -streak)

        wins = [t.net_pnl for t in trades if t.net_pnl > 0]
        losses = [t.net_pnl for t in trades if t.net_pnl <= 0]
        capital = round(max(self.capitals, default=0.0), 2)
        estimated = sum(t.estimated for t in trades)
        warnings: list[str] = []
        if estimated:
            warnings.append(
                f"{estimated} of {len(trades)} trades used some estimated prices, because the "
                "strike had no recorded trade at that time."
            )
        if self.skipped:
            warnings.append(f"{sum(self.skipped.values())} day(s) were skipped for missing data.")
        if self.never_triggered:
            warnings.append(
                f"On {self.never_triggered} day(s) the wait-and-trade price was never reached, "
                "so nothing was traded."
            )
        count = len(trades)
        return BacktestRunResponse(
            symbol=self.req.symbol,
            from_date=self.req.from_date,
            to_date=self.req.to_date,
            total_trades=count,
            winning_trades=len(wins),
            losing_trades=len(losses),
            win_rate_pct=round(len(wins) / count * 100.0, 2) if count else 0.0,
            total_pnl=cum,
            avg_profit=round(sum(wins) / len(wins), 2) if wins else 0.0,
            avg_loss=round(sum(losses) / len(losses), 2) if losses else 0.0,
            expectancy=round(cum / count, 2) if count else 0.0,
            max_drawdown=abs(max_dd),
            max_win_streak=max_win,
            max_loss_streak=max_loss,
            roi_pct=round(cum / capital * 100.0, 2) if capital > 0 else 0.0,
            estimated_capital=capital,
            equity_curve=curve,
            trades=trades,
            days_tested=self.days_tested,
            skipped_days=dict(self.skipped),
            filtered_days=self.filtered,
            warnings=warnings,
        )


def run_parquet_backtest(parquet_dir: str | Path, req: BacktestRunRequest) -> BacktestRunResponse:
    """Run the rules over every stored trading day in the range."""
    if req.to_date < req.from_date:
        raise ValueError("The end date must not be before the start date.")
    for low, high in ((req.vix_min, req.vix_max), (req.gap_min_pct, req.gap_max_pct)):
        if low is not None and high is not None and low > high:
            raise ValueError("A filter's lowest value must not be above its highest value.")
    filters = (req.vix_min, req.vix_max, req.gap_min_pct, req.gap_max_pct)
    wants_closes = any(value is not None for value in filters)
    closes = {
        d: (spot, vix) for d, spot, vix in (load_index_closes(parquet_dir) if wants_closes else []) if spot and vix
    }
    test = _Backtest(req, closes)
    for day in _iter_days(Path(parquet_dir) / f"symbol={req.symbol.upper()}", req.from_date, req.to_date):
        test.run_day(day)
    return test.result()
