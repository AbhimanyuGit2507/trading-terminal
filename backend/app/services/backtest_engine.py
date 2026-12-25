"""Rule-based options backtests over the stored 1-minute history.

What the results assume, on purpose on the pessimistic side:
- Entries happen at the close of the entry minute; stops and targets use each minute's high and low.
- If a stop and a target are both touched in the same minute, the stop is taken.
- A day where any leg can't be priced is skipped and counted, never traded with a leg missing.
- Days with only modelled prices are skipped unless asked for.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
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
from app.services.historical_ingestor import source_sql, with_source_column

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
    entry_price: float
    best: float
    last_price: float
    last_iv: float
    sl_level: float | None
    target_level: float | None
    exit_price: float | None = None
    exit_reason: str | None = None

    @property
    def sign(self) -> int:
        return 1 if self.rule.side == "BUY" else -1

    @property
    def quantity(self) -> int:
        return self.lots * self.lot_size

    def pnl(self, price: float | None = None) -> float:
        px = self.exit_price if self.exit_price is not None else (price or self.last_price)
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
    def __init__(self, req: BacktestRunRequest) -> None:
        self.req = req
        self.entry_min = _hhmm_to_minutes(req.entry_time)
        self.exit_min = _hhmm_to_minutes(req.exit_time)
        if req.strategy_type == "intraday" and self.exit_min <= self.entry_min:
            raise ValueError("Exit time must be after entry time for an intraday strategy.")
        self.open: list[_Trade] = []
        self.done: list[tuple[date, BacktestTradeRecord]] = []
        self.capitals: list[float] = []
        self.skipped: Counter[str] = Counter()
        self.days_tested = 0

    # ------------------------------------------------------------- choosing

    def _pick_expiry(self, day: date) -> date:
        listed = get_expiries(self.req.symbol, day, count=12)
        if self.req.strategy_type != "intraday":
            listed = [e for e in listed if e.expiry_date > day]  # must survive the night
        if self.req.expiry_rule == "MONTHLY":
            return next(e.expiry_date for e in listed if e.is_monthly)
        return listed[1 if self.req.expiry_rule == "NEXT" else 0].expiry_date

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
            positions.append(self._open_leg(rule, strike, price, iv, spec))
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

    def _open_leg(
        self, rule: BacktestLegRule, strike: float, price: float, iv: float, spec: InstrumentSpec
    ) -> _Position:
        entry = _slip(price, rule.side, self.req.slippage_pct)
        sign = 1 if rule.side == "BUY" else -1
        return _Position(
            rule=rule,
            strike=strike,
            lots=rule.lots,
            lot_size=spec.lot_size,
            entry_price=entry,
            best=entry,
            last_price=price,
            last_iv=iv,
            sl_level=(
                entry * (1 - sign * rule.stop_loss_pct / 100) if rule.stop_loss_pct else None
            ),
            target_level=(
                entry * (1 + sign * rule.target_pct / 100) if rule.target_pct else None
            ),
        )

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
                entry_price=p.entry_price,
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

    def _advance(self, trade: _Trade, day: _Day) -> None:
        if trade.expiry < day.day:  # its expiry day is missing from the stored data
            self._finish(trade, "Last stored price before expiry")
            return
        series = [day.contract(trade.expiry, p.strike, p.rule.option_type) for p in trade.positions]
        is_exit_day = trade.exit_day == day.day
        for ts, (spot, fut) in day.index.items():
            if ts <= trade.entry_ts:
                continue
            trade.last_ts, trade.last_spot = ts, spot
            self._step(trade, ts, spot, fut, [s.get(ts) for s in series])
            if trade.exit_reason is not None:
                self._finish(trade, trade.exit_reason)
                return
            if is_exit_day and _minutes(ts) >= self.exit_min:
                self._finish(trade, f"Time Exit ({self.req.exit_time})")
                return
        if is_exit_day:
            self._finish(trade, "Last price of the day")

    def _step(
        self, trade: _Trade, ts: datetime, spot: float, fut: float, bars: list[_Bar | None]
    ) -> None:
        stop_hit = False
        for pos, bar in zip(trade.positions, bars, strict=True):
            if pos.exit_price is not None:
                continue
            if bar is None:
                self._estimate(trade, pos, ts, fut)
                bar = _Bar(pos.last_price, pos.last_price, pos.last_price, pos.last_price, 0.0)
            else:
                pos.last_price = bar.close
                pos.last_iv = bar.iv if bar.iv > 0.01 else self._iv(pos, trade.expiry, ts, fut)
            stop_hit |= self._check_leg(pos, bar)
        if stop_hit and self.req.move_sl_to_cost:
            for pos in trade.positions:
                if pos.exit_price is None:
                    pos.sl_level = pos.entry_price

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
        spec = get_instrument_spec(self.req.symbol, trade.expiry)
        gross = charges = 0.0
        parts: list[str] = []
        exit_day = trade.last_ts.date()
        for pos in trade.positions:
            if pos.exit_price is None:
                self._close(pos, pos.last_price, reason)
            exit_px = pos.exit_price or 0.0
            gross += pos.pnl()
            if self.req.include_charges:
                for price, side, when in (
                    (pos.entry_price, pos.rule.side, trade.entry_ts.date()),
                    (exit_px, "SELL" if pos.sign > 0 else "BUY", exit_day),
                ):
                    charges += estimate_leg_charges(
                        price, pos.quantity, side, pos.rule.option_type, spec.exchange, on_date=when  # type: ignore[arg-type]
                    ).total
            parts.append(
                f"{'B' if pos.sign > 0 else 'S'} {pos.strike:g}{pos.rule.option_type} "
                f"({pos.entry_price:.1f}->{exit_px:.1f})"
            )
        self.done.append(
            (
                exit_day,
                BacktestTradeRecord(
                    trade_date=trade.entry_ts.date(),
                    exit_date=exit_day,
                    expiry=trade.expiry,
                    entry_time=trade.entry_ts.strftime("%H:%M"),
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
            warnings=warnings,
        )


def run_parquet_backtest(parquet_dir: str | Path, req: BacktestRunRequest) -> BacktestRunResponse:
    """Run the rules over every stored trading day in the range."""
    if req.to_date < req.from_date:
        raise ValueError("The end date must not be before the start date.")
    test = _Backtest(req)
    for day in _iter_days(Path(parquet_dir) / f"symbol={req.symbol.upper()}", req.from_date, req.to_date):
        test.run_day(day)
    return test.result()
