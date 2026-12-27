"""Rule-based options backtests over the stored 1-minute history.

What the results assume, on purpose on the pessimistic side:
- Entries happen at the close of the entry minute; stops and targets use each minute's high and low.
- If a stop and a target are both touched in the same minute, the stop is taken.
- A day where any leg can't be priced is skipped and counted, never traded with a leg missing.
- Only recorded prices are used. A trade whose exit was not recorded is left out and counted.
- An entry that waits for a price fills at that price, or at the open if the price gapped past it.
- An index breakout needs a minute to close outside the range. History holds one index price a minute.

Paper trading runs this same engine on live prices, one minute at a time (see live_strategies.py),
so what was tested is what trades.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

import duckdb

from app.core.calendar import (
    IST,
    ExpiryInfo,
    InstrumentSpec,
    get_expiries,
    get_instrument_spec,
    is_trading_day,
    shift_to_previous_trading_day,
    time_to_expiry_years,
)
from app.core.contracts import is_index
from app.quant.black76 import greeks_black76_scalar
from app.quant.charges import estimate_leg_charges
from app.quant.margin import estimate_portfolio_margin
from app.quant.payoff import PayoffLeg
from app.schemas.domain import (
    BacktestEquityPoint,
    BacktestLegRule,
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestTradeRecord,
    BreakoutRule,
)
from app.services.eod_history import load_index_closes
from app.services.historical_ingestor import one_version, recorded_bars, recorded_days_sql

_OPEN_MIN = 9 * 60 + 15
_CLOSE_MIN = 15 * 60 + 30
_LAST_BARS_MIN = 15 * 60 + 25  # a stored day must reach this far to know its close
_ENTRY_GRACE_MIN = 5  # accept the first bar up to this long after the entry time
_MAX_PRICE_AGE = timedelta(minutes=15)  # an older last trade is no price to close at


@dataclass(slots=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    iv: float


@dataclass(slots=True)
class Position:
    rule: BacktestLegRule
    strike: float
    lots: int
    lot_size: int
    cost: float  # screen price at entry, before slippage
    last_price: float
    last_iv: float
    last_seen: datetime | None = None  # when last_price was recorded
    reentries_left: int = 0
    entry_ts: datetime | None = None  # None: still waiting for its trigger price
    trigger: float = 0.0
    trigger_above: bool = False
    entry_price: float = 0.0
    best: float = 0.0
    range_high: float = 0.0  # of its own premium, while a premium breakout forms its range
    range_low: float = 0.0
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
class OpenTrade:
    entry_ts: datetime
    expiry: date
    exit_day: date | None  # None: decided when the next trading day is reached (BTST)
    spot_entry: float
    positions: list[Position]
    capital: float
    last_ts: datetime
    last_spot: float
    locked: bool = False
    peak: float = 0.0
    old_price: bool = False  # paper trades: closed at an earlier price
    exit_reason: str | None = None
    direction: Literal["UP", "DOWN"] | None = None  # the side of an index breakout
    index_stop: float | None = None
    index_target: float | None = None


@dataclass(slots=True)
class Watch:
    """What the engine remembers about today's entries."""

    day: date
    expiry: date
    last_min: int
    high: float | None = None
    low: float | None = None
    ready: bool = False  # the range is complete
    up_armed: bool = True
    down_armed: bool = True
    trades: int = 0
    done: bool = False


class DaySkipped(Exception):
    """No trade today. `missing` when prices are missing, not when a filter said no."""

    def __init__(self, reason: str, missing: bool = True) -> None:
        super().__init__(reason)
        self.missing = missing


@dataclass(slots=True)
class StoredDay:
    """One trading day held in a DuckDB temp table; only the needed contracts are pulled out."""

    con: duckdb.DuckDBPyConnection
    day: date
    recorded: set[date]  # expiries with prices
    # Index level, and the level Greeks and margin are worked out from. Neither prices a trade.
    index: dict[datetime, tuple[float, float]] = field(default_factory=dict)
    _bars: dict[tuple[date, float, str], dict[datetime, Bar]] = field(default_factory=dict)
    _chains: dict[tuple[datetime, date], list[tuple[float, str, float, float]]] = field(default_factory=dict)
    _strikes: dict[date, list[float]] = field(default_factory=dict)

    def open_price(self) -> float | None:
        first = min(self.index)
        return self.index[first][0] if _minutes(first) <= _OPEN_MIN + _ENTRY_GRACE_MIN else None

    def chain_at(self, ts: datetime, expiry: date) -> list[tuple[float, str, float, float]]:
        # Remembered, because comparing settings asks for the same prices again and again.
        if (ts, expiry) not in self._chains:
            self._chains[(ts, expiry)] = self.con.execute(
                "SELECT strike, option_type, close, iv FROM day WHERE timestamp_ist = ? AND expiry = ?",
                [ts, expiry],
            ).fetchall()
        return self._chains[(ts, expiry)]

    def has_prices(self, expiry: date, ts: datetime) -> bool:
        return bool(self.chain_at(ts, expiry))

    def strikes(self, expiry: date) -> list[float]:
        """Every strike of the expiry that traded that day."""
        if expiry not in self._strikes:
            rows = self.con.execute("SELECT DISTINCT strike FROM day WHERE expiry = ? ORDER BY 1", [expiry])
            self._strikes[expiry] = [r[0] for r in rows.fetchall()]
        return self._strikes[expiry]

    def contract(self, expiry: date, strike: float, opt: str) -> dict[datetime, Bar]:
        key = (expiry, strike, opt)
        if key not in self._bars:
            rows = self.con.execute(
                "SELECT timestamp_ist, open, high, low, close, iv FROM day "
                "WHERE expiry = ? AND strike = ? AND option_type = ? AND close > 0",
                [expiry, strike, opt],
            ).fetchall()
            self._bars[key] = {r[0]: Bar(r[1], r[2], r[3], r[4], r[5] or 0.0) for r in rows}
        return self._bars[key]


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


@dataclass(frozen=True, slots=True)
class Grid:
    """Where the strikes of an underlying lie: evenly for an index, as listed for a stock."""

    step: float
    listed: list[float] | None = None

    def near(self, price: float, away: int = 0) -> float | None:
        if self.listed is None:
            return float(round(price / self.step) * self.step + away * self.step)
        if not self.listed:
            return None
        at = min(range(len(self.listed)), key=lambda i: abs(self.listed[i] - price)) + away  # type: ignore[index]
        return self.listed[at] if 0 <= at < len(self.listed) else None


def _grid(symbol: str, day: StoredDay, expiry: date) -> Grid:
    return Grid(get_instrument_spec(symbol, expiry).strike_step, None if is_index(symbol) else day.strikes(expiry))


def _select_strike(
    rule: BacktestLegRule,
    chain: list[tuple[float, str, float, float]],
    spot: float,
    futures_px: float,
    t_years: float,
    grid: Grid,
) -> tuple[float, float, float] | None:
    """(strike, price, iv) for the rule, or None if that strike was not recorded."""
    candidates = [r for r in chain if r[1] == rule.option_type and r[2] > 0]
    if not candidates:
        return None
    if rule.strike_selection == "ATM_OFFSET":
        target = grid.near(spot, rule.strike_offset)
        row = next((r for r in candidates if r[0] == target), None)
    elif rule.strike_selection == "STRADDLE_WIDTH":
        atm = grid.near(spot)
        straddle = [r[2] for r in chain if r[0] == atm and r[2] > 0]
        if atm is None or len(straddle) != 2:
            return None
        away = rule.target_value * sum(straddle) * (1 if rule.option_type == "CE" else -1)
        target = grid.near(atm + away)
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


def _natural_side(rule: BacktestLegRule) -> Literal["UP", "DOWN"]:
    return "UP" if rule.side == "BUY" else "DOWN"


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


def iter_days(
    sym_dir: Path, start: date, end: date, wanted: Callable[[date], bool] = lambda _: True
) -> Iterator[StoredDay]:
    """Yield one day at a time so a year of history fits in a small server's memory."""
    for month in _month_files(sym_dir, start, end):
        with one_version(month) as path, duckdb.connect(":memory:") as con:
            con.execute("SET memory_limit='96MB'; SET threads=1;")
            days = con.execute(
                f"SELECT day FROM ({recorded_days_sql(con, path)}) WHERE day BETWEEN ? AND ? ORDER BY day",
                [start, end],
            ).fetchall()
            for (day,) in days:
                if not wanted(day):
                    continue
                begin = datetime(day.year, day.month, day.day)
                bars = recorded_bars(con, path, "timestamp_ist >= ? AND timestamp_ist < ?")
                con.execute(
                    f"CREATE OR REPLACE TEMP TABLE day AS SELECT * FROM {bars}",
                    # Options trade on after the shares stop, with the index standing still. Tests end
                    # with the shares, so that every year is measured over the same hours.
                    [begin, begin + timedelta(minutes=_CLOSE_MIN)],
                )
                recorded = {r[0] for r in con.execute("SELECT DISTINCT expiry FROM day").fetchall()}
                index = {
                    r[0]: (r[1], r[2])
                    for r in con.execute(
                        "SELECT timestamp_ist, any_value(spot_close), any_value(futures_close) "
                        "FROM day GROUP BY timestamp_ist ORDER BY timestamp_ist"
                    ).fetchall()
                }
                yield StoredDay(con, day, recorded, index)


def _trading_days_left(day: date, expiry: date) -> int:
    return sum(
        is_trading_day(day + timedelta(days=i)) for i in range(1, (expiry - day).days + 1)
    )


class StrategyEngine:
    def __init__(
        self, req: BacktestRunRequest, closes: dict[date, tuple[float, float]] | None = None
    ) -> None:
        self.req = req
        self.closes = closes or {}  # day -> (NIFTY close, India VIX close)
        self.last_day: tuple[date, float] | None = None  # the stored day before, and its last price
        self.filtered = 0
        if req.expiry_only and not is_index(req.symbol):
            raise ValueError("Dhan takes no new stock option positions on their expiry day, so there is nothing to test.")
        self.entry_min = _hhmm_to_minutes(req.entry_time)
        self.exit_min = _hhmm_to_minutes(req.exit_time)
        if req.strategy_type == "intraday" and self.exit_min <= self.entry_min:
            raise ValueError("Exit time must be after entry time for an intraday strategy.")
        self.range_until = self.last_entry = self.entry_min
        if req.breakout is not None:
            self._read_breakout(req.breakout)
        self.open: list[OpenTrade] = []
        self.done: list[tuple[date, BacktestTradeRecord]] = []
        self.capitals: list[float] = []
        self.skipped: Counter[str] = Counter()
        self.days_tested = 0
        self.never_triggered = 0
        self.unpriced = 0  # trades left out because no price was recorded at their exit
        self.no_breakout = 0
        self.watch: Watch | None = None
        # Rules on the whole trade use each minute's closing prices. Live trading also looks in
        # between, for the legs' own stops, and turns this off then.
        self.minute_closed = True

    def _read_breakout(self, rule: BreakoutRule) -> None:
        self.range_until, self.last_entry = _hhmm_to_minutes(rule.range_until), _hhmm_to_minutes(rule.last_entry)
        if not self.entry_min < self.range_until <= self.last_entry:
            raise ValueError("A breakout needs its range to start before it ends, and to end before the last entry.")
        if self.last_entry >= _CLOSE_MIN:
            raise ValueError("The last breakout entry must be before the market closes at 15:30.")
        if self.req.strategy_type == "intraday" and self.last_entry >= self.exit_min:
            raise ValueError("The last breakout entry must be before the exit time.")
        if any(leg.wait_trade_pct for leg in self.req.legs):
            raise ValueError("Use either a breakout or a wait percentage on a leg, not both.")
        if rule.watch == "PREMIUM":
            if rule.target_x is not None:
                raise ValueError("A target in range heights needs a price breakout.")
            if rule.stop_at != "NONE" and any(
                leg.when not in ("BOTH", _natural_side(leg)) for leg in self.req.legs
            ):
                raise ValueError(
                    "A stop at the range needs bought legs to enter above it and sold legs below it."
                )

    # ------------------------------------------------------------- choosing

    def _listed_expiries(self, day: date) -> list[ExpiryInfo]:
        return get_expiries(self.req.symbol, day, count=12)

    def _pick_expiry(self, day: date) -> date:
        listed = self._listed_expiries(day)
        if self.req.strategy_type != "intraday" or not is_index(self.req.symbol):
            # Must survive the night, and Dhan opens no stock options on their expiry day.
            listed = [e for e in listed if e.expiry_date > day]
        if self.req.expiry_rule == "MONTHLY":
            return next(e.expiry_date for e in listed if e.is_monthly)
        return listed[1 if self.req.expiry_rule == "NEXT" else 0].expiry_date

    def _previous_close(self, before: date) -> float | None:
        if self.req.symbol == "NIFTY" and before in self.closes:
            return self.closes[before][0]
        if self.last_day is not None and self.last_day[0] == before:
            return self.last_day[1]
        return None

    def _check_filters(self, day: StoredDay) -> None:
        """The VIX and opening gap filters, from what was known when the market opened."""
        req = self.req
        before = shift_to_previous_trading_day(day.day - timedelta(days=1))
        if req.vix_min is not None or req.vix_max is not None:
            if before not in self.closes:
                raise DaySkipped("India VIX not stored for the day before")
            vix = self.closes[before][1]
            if vix < (req.vix_min or 0.0) or vix > (req.vix_max or math.inf):
                raise DaySkipped(f"India VIX closed at {vix:g} the day before", missing=False)
        if req.gap_min_pct is not None or req.gap_max_pct is not None:
            close, opened = self._previous_close(before), day.open_price()
            if close is None or opened is None:
                raise DaySkipped("Opening gap not known")
            gap = abs(opened / close - 1) * 100
            if gap < (req.gap_min_pct or 0.0) or (req.gap_max_pct is not None and gap > req.gap_max_pct):
                raise DaySkipped(f"The opening gap was {gap:.2f}%", missing=False)

    def entry_expiry(self, day: date) -> date | None:
        """The expiry to trade on this day, or None on days the rule does not trade."""
        req = self.req
        if day.weekday() not in req.weekdays:
            return None
        expiry = self._pick_expiry(day)
        if req.expiry_only and expiry != day:
            return None
        if req.days_to_expiry and _trading_days_left(day, expiry) not in req.days_to_expiry:
            return None
        return expiry

    def needs_day(self, day: date) -> bool:
        """False when nothing can happen, so the day's prices need not be read."""
        gap = self.req.gap_min_pct is not None or self.req.gap_max_pct is not None
        return bool(self.open) or gap or self.entry_expiry(day) is not None

    def plan_day(self, day: StoredDay) -> Watch | None:
        """Whether to look for an entry today."""
        expiry = self.entry_expiry(day.day)
        if expiry is None:
            return None
        self._check_filters(day)
        if expiry not in day.recorded:
            raise DaySkipped("No prices stored for that expiry")
        return Watch(day.day, expiry, self.entry_min)

    def _look_for_entry(self, day: StoredDay, ts: datetime, watch: Watch) -> None:
        rule, minute = self.req.breakout, _minutes(ts)
        if minute < self.entry_min:
            return
        if rule is not None and rule.watch == "INDEX":
            self._watch_index(day, ts, minute, watch, rule)
            return
        if self.req.strategy_type == "positional" and self.open:
            watch.done = True
            return
        if minute > self.entry_min + _ENTRY_GRACE_MIN:
            raise DaySkipped("No prices at the entry time")
        if day.has_prices(watch.expiry, ts):
            watch.done = True
            self._open_trade(day, ts, watch, None)

    def _watch_index(
        self, day: StoredDay, ts: datetime, minute: int, watch: Watch, rule: BreakoutRule
    ) -> None:
        """Follow the range, then enter when a minute closes outside it."""
        spot = day.index[ts][0]
        before, watch.last_min = watch.last_min, minute
        missed = minute - before > _ENTRY_GRACE_MIN
        if before < self.range_until and missed:
            raise DaySkipped("The range was not fully recorded")
        if minute < self.range_until:
            watch.high = max(watch.high or spot, spot)
            watch.low = min(watch.low or spot, spot)
            return
        if watch.high is None or watch.low is None:
            raise DaySkipped("The range was not fully recorded")
        if not watch.ready:
            watch.ready = True
            self.days_tested += 1
        up = spot > watch.high * (1 + rule.buffer_pct / 100)
        down = spot < watch.low * (1 - rule.buffer_pct / 100)
        # A side can be traded again only after the index came back. A breakout that happened
        # while no prices arrived is not chased.
        fresh_up, fresh_down = up and watch.up_armed and not missed, down and watch.down_armed and not missed
        watch.up_armed, watch.down_armed = not up, not down
        if minute > self.last_entry or watch.trades >= rule.max_trades:
            watch.done = True
            self.no_breakout += watch.trades == 0
            return
        busy = self.open if self.req.strategy_type == "positional" else [
            t for t in self.open if t.entry_ts.date() == day.day
        ]
        side: Literal["UP", "DOWN"] | None = "UP" if fresh_up else "DOWN" if fresh_down else None
        if side is None or busy or not any(leg.when in ("BOTH", side) for leg in self.req.legs):
            return
        trade = self._open_trade(day, ts, watch, side)
        if trade is None:
            return
        height = watch.high - watch.low
        edge, other, sign = (watch.high, watch.low, 1) if side == "UP" else (watch.low, watch.high, -1)
        if rule.stop_at != "NONE":
            trade.index_stop = other if rule.stop_at == "OTHER_SIDE" else (watch.high + watch.low) / 2
        if rule.target_x is not None:
            trade.index_target = edge + sign * rule.target_x * height

    def _open_trade(
        self, day: StoredDay, ts: datetime, watch: Watch, side: Literal["UP", "DOWN"] | None
    ) -> OpenTrade | None:
        req, expiry = self.req, watch.expiry
        spot, fut = day.index[ts]
        spec = get_instrument_spec(req.symbol, expiry)
        t_years = max(time_to_expiry_years(ts.replace(tzinfo=IST), expiry), 1.0 / (365.0 * 24.0))
        chain = day.chain_at(ts, expiry)
        positions: list[Position] = []
        for rule in req.legs:
            if side is not None and rule.when not in ("BOTH", side):
                continue
            picked = _select_strike(rule, chain, spot, fut, t_years, _grid(req.symbol, day, expiry))
            if picked is None:
                raise DaySkipped("A leg's strike was not recorded")
            strike, price, iv = picked
            pos = self._new_leg(rule, strike, price, iv, spec.lot_size, self._reentries(rule))
            if req.breakout is not None and side is None:
                pos.range_high = pos.range_low = price
            elif rule.wait_trade_pct:
                pos.trigger = price * (1 + rule.wait_trade_pct / 100)
                pos.trigger_above = rule.wait_trade_pct > 0
            else:
                self._fill(pos, price, ts)
            positions.append(pos)
        if side is None:
            self.days_tested += 1
        watch.trades += 1
        capital = self._capital(positions, expiry, spot, fut, ts, spec)
        self.capitals.append(capital)
        trade = OpenTrade(
            entry_ts=ts,
            expiry=expiry,
            exit_day={"intraday": day.day, "positional": expiry}.get(req.strategy_type),
            spot_entry=spot,
            positions=positions,
            capital=capital,
            last_ts=ts,
            last_spot=spot,
            direction=side,
        )
        self.open.append(trade)
        return trade

    @staticmethod
    def _reentries(rule: BacktestLegRule) -> int:
        return 0 if rule.reentry == "NONE" else rule.max_reentries

    @staticmethod
    def _new_leg(
        rule: BacktestLegRule, strike: float, price: float, iv: float, lot_size: int, reentries: int
    ) -> Position:
        return Position(
            rule=rule,
            strike=strike,
            lots=rule.lots,
            lot_size=lot_size,
            cost=price,
            last_price=price,
            last_iv=iv,
            reentries_left=reentries,
        )

    def _price(self, pos: Position, price: float, side: str) -> float:
        """What a trade at this price would really get. Live trading asks the order book instead."""
        return _slip(price, side, self.req.slippage_pct)

    def _fill(self, pos: Position, price: float, ts: datetime) -> None:
        rule = pos.rule
        entry = self._price(pos, price, rule.side)
        pos.entry_ts, pos.cost, pos.entry_price, pos.best = ts, price, entry, entry
        if rule.stop_loss_pct:
            pos.sl_level = entry * (1 - pos.sign * rule.stop_loss_pct / 100)
        if rule.target_pct:
            pos.target_level = entry * (1 + pos.sign * rule.target_pct / 100)
        breakout = self.req.breakout
        if breakout is not None and breakout.watch == "PREMIUM" and breakout.stop_at != "NONE" and pos.range_high:
            other = pos.range_low if pos.sign > 0 else pos.range_high
            level = other if breakout.stop_at == "OTHER_SIDE" else (pos.range_high + pos.range_low) / 2
            # With a percentage stop as well, the nearer one counts.
            pick = max if pos.sign > 0 else min
            pos.sl_level = level if pos.sl_level is None else pick(level, pos.sl_level)

    def _reenter(self, trade: OpenTrade, old: Position, day: StoredDay, ts: datetime, spot: float, fut: float) -> None:
        """Open or queue the replacement for a leg that was just stopped out."""
        rule, left = old.rule, old.reentries_left - 1
        if rule.reentry == "COST":
            pos = self._new_leg(rule, old.strike, old.cost, old.last_iv, old.lot_size, left)
            pos.last_price = old.last_price
            pos.trigger = old.cost
            pos.trigger_above = old.cost > (old.exit_price or 0.0)
        else:
            t_years = max(time_to_expiry_years(ts.replace(tzinfo=IST), trade.expiry), 1e-5)
            grid = _grid(self.req.symbol, day, trade.expiry)
            picked = _select_strike(rule, day.chain_at(ts, trade.expiry), spot, fut, t_years, grid)
            if picked is None:
                return  # no recorded price to enter at
            pos = self._new_leg(rule, *picked, old.lot_size, left)
            self._fill(pos, picked[1], ts)
        trade.positions.append(pos)

    def _try_trigger(self, pos: Position, bar: Bar, ts: datetime) -> bool:
        if not (bar.high >= pos.trigger if pos.trigger_above else bar.low <= pos.trigger):
            return False
        pick = max if pos.trigger_above else min
        self._fill(pos, pick(pos.trigger, bar.open), ts)
        return True

    def _capital(
        self,
        positions: list[Position],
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

    def run_day(self, day: StoredDay) -> None:
        self.start_day(day)
        for ts in day.index:
            self.run_minute(day, ts)
        self.end_day(day)
        last = max(day.index)
        self.last_day = (day.day, day.index[last][0]) if _minutes(last) >= _LAST_BARS_MIN else None

    def start_day(self, day: StoredDay) -> None:
        for trade in list(self.open):
            if trade.exit_day is None:
                trade.exit_day = day.day  # BTST: out on the first trading day after entry
            if trade.expiry < day.day:  # its expiry day is missing from the stored data
                self.finish(trade, "Last stored price before expiry")
        try:
            self.watch = self.plan_day(day)
        except DaySkipped as skip:
            self.watch = None
            self.note_skip(skip)

    def note_skip(self, skip: DaySkipped) -> None:
        if skip.missing:
            self.skipped[str(skip)] += 1
        else:
            self.filtered += 1

    def run_minute(self, day: StoredDay, ts: datetime) -> None:
        # Exits first: an overnight trade can end and a new one start in the same minute.
        for trade in list(self.open):
            self.advance(trade, day, ts)
        if self.watch is not None and not self.watch.done:
            try:
                self._look_for_entry(day, ts, self.watch)
            except DaySkipped as skip:
                self.watch.done = True
                self.note_skip(skip)

    def end_day(self, day: StoredDay) -> None:
        for trade in list(self.open):
            if trade.exit_day == day.day:
                self.finish(trade, "Last price of the day")
        watch, self.watch = self.watch, None
        if watch is None:
            return
        if watch.ready and watch.trades == 0 and not watch.done:
            self.no_breakout += 1
        elif not watch.done and not watch.ready:
            self.skipped["No prices at the entry time"] += 1

    def advance(self, trade: OpenTrade, day: StoredDay, ts: datetime) -> None:
        spot, fut = day.index[ts]
        trade.last_ts, trade.last_spot = ts, spot
        leaving = trade.exit_day is not None and (
            trade.exit_day < day.day or (trade.exit_day == day.day and _minutes(ts) >= self.exit_min)
        )
        self._step(trade, day, ts, spot, fut, may_enter=not leaving)
        if trade.exit_reason is not None:
            self.finish(trade, trade.exit_reason)
        elif leaving:
            self.finish(trade, f"Time Exit ({self.req.exit_time})")

    def _step(
        self,
        trade: OpenTrade,
        day: StoredDay,
        ts: datetime,
        spot: float,
        fut: float,
        may_enter: bool,
    ) -> None:
        stopped: list[Position] = []
        pending_range = any(p.waiting and p.range_high for p in trade.positions)
        for pos in trade.positions:
            if pos.exit_price is not None:
                continue
            bar = day.contract(trade.expiry, pos.strike, pos.rule.option_type).get(ts)
            if pos.waiting:
                if self.req.breakout is not None and pos.range_high and not self._range_done(pos, bar, ts):
                    continue
                if bar is None or not may_enter or not self._try_trigger(pos, bar, ts):
                    continue
                # Only the close is known to come after the entry within this minute.
                bar = Bar(bar.close, bar.close, bar.close, bar.close, bar.iv)
            if bar is None:
                continue  # no trade this minute: the last price stands
            pos.last_price, pos.last_seen = bar.close, ts
            if bar.iv > 0.01:
                pos.last_iv = bar.iv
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

        if pending_range and _minutes(ts) >= self.last_entry:
            trade.positions = [p for p in trade.positions if not (p.waiting and p.range_high)]
        if all(p.exit_price is not None for p in trade.positions):
            trade.exit_reason = ", ".join(sorted({p.exit_reason or "Exited" for p in trade.positions}))
            return
        if not self.minute_closed:
            return
        mtm = sum(p.pnl() for p in trade.positions)
        req = self.req
        if req.overall_sl_inr is not None and mtm <= -req.overall_sl_inr:
            trade.exit_reason = "Portfolio Max Loss"
        elif req.overall_target_inr is not None and mtm >= req.overall_target_inr:
            trade.exit_reason = "Portfolio Target"
        elif trade.locked and mtm <= self._locked_amount(trade):
            trade.exit_reason = "Locked Profit"
        elif self._index_says_exit(trade, spot):
            pass
        elif req.lock_profit_trigger_inr is not None and mtm >= req.lock_profit_trigger_inr:
            trade.locked = True
        trade.peak = max(trade.peak, mtm)

    def _locked_amount(self, trade: OpenTrade) -> float:
        """The profit kept, raised for every further step the trade has gained."""
        req = self.req
        steps = 0
        if req.lock_profit_step_inr and req.lock_profit_trigger_inr is not None:
            steps = int(max(0.0, trade.peak - req.lock_profit_trigger_inr) // req.lock_profit_step_inr)
        return req.lock_profit_floor_inr + steps * req.lock_profit_raise_inr

    @staticmethod
    def _index_says_exit(trade: OpenTrade, spot: float) -> bool:
        sign = 1 if trade.direction == "UP" else -1
        if trade.index_stop is not None and (spot - trade.index_stop) * sign <= 0:
            trade.exit_reason = "Index Stop"
        elif trade.index_target is not None and (spot - trade.index_target) * sign >= 0:
            trade.exit_reason = "Index Target"
        return trade.exit_reason is not None

    def _range_done(self, pos: Position, bar: Bar | None, ts: datetime) -> bool:
        """Follow a leg's own premium until its range is complete, then set its entry price."""
        if _minutes(ts) < self.range_until:
            if bar is not None:
                pos.range_high, pos.range_low = max(pos.range_high, bar.high), min(pos.range_low, bar.low)
            return False
        if not pos.trigger:
            buffer = (self.req.breakout.buffer_pct if self.req.breakout else 0.0) / 100
            side = _natural_side(pos.rule) if pos.rule.when == "BOTH" else pos.rule.when
            pos.trigger_above = side == "UP"
            pos.trigger = pos.range_high * (1 + buffer) if side == "UP" else pos.range_low * (1 - buffer)
        return True

    def _check_leg(self, pos: Position, bar: Bar) -> bool:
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

    def _close(self, pos: Position, price: float, reason: str) -> None:
        side = "SELL" if pos.sign > 0 else "BUY"
        pos.exit_price = self._price(pos, price, side)
        pos.exit_reason = reason

    def _unpriced(self, trade: OpenTrade) -> bool:
        """An open leg's last recorded price is too old to close it at."""
        return any(
            p.entry_ts is not None
            and p.exit_price is None
            and trade.last_ts - (p.last_seen or p.entry_ts) > _MAX_PRICE_AGE
            for p in trade.positions
        )

    def finish(self, trade: OpenTrade, reason: str) -> None:
        self.open.remove(trade)
        filled = [p for p in trade.positions if p.entry_ts is not None]
        if not filled:
            self.never_triggered += 1
            return
        if self._unpriced(trade):
            self.unpriced += 1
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
                    old_price=trade.old_price,
                ),
            )
        )

    # -------------------------------------------------------------- results

    def result(self) -> BacktestRunResponse:
        for trade in list(self.open):
            self.finish(trade, "Still open at the end of the data")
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
        warnings: list[str] = []
        if self.unpriced:
            warnings.append(
                f"{self.unpriced} trade(s) are left out because a strike had no recorded price at the exit. "
                "This happens after big moves, so the real result could be worse than shown."
            )
        if self.skipped:
            warnings.append(f"{sum(self.skipped.values())} day(s) were skipped for missing data.")
        if self.never_triggered:
            warnings.append(
                f"On {self.never_triggered} day(s) the entry price was never reached, so nothing was traded."
            )
        if self.no_breakout:
            warnings.append(f"On {self.no_breakout} day(s) the index stayed inside its range, so nothing was traded.")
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
    return run_many(parquet_dir, [req])[0]


def check_request(req: BacktestRunRequest) -> None:
    if req.to_date < req.from_date:
        raise ValueError("The end date must not be before the start date.")
    for low, high in ((req.vix_min, req.vix_max), (req.gap_min_pct, req.gap_max_pct)):
        if low is not None and high is not None and low > high:
            raise ValueError("A filter's lowest value must not be above its highest value.")


def needs_closes(req: BacktestRunRequest) -> bool:
    return any(v is not None for v in (req.vix_min, req.vix_max, req.gap_min_pct, req.gap_max_pct))


def stored_closes(parquet_dir: str | Path) -> dict[date, tuple[float, float]]:
    return {d: (spot, vix) for d, spot, vix in load_index_closes(parquet_dir) if spot and vix}


def run_many(parquet_dir: str | Path, reqs: list[BacktestRunRequest]) -> list[BacktestRunResponse]:
    """Run several strategies, reading each stored day only once per index."""
    for req in reqs:
        check_request(req)
    closes = stored_closes(parquet_dir) if any(map(needs_closes, reqs)) else {}
    engines = [StrategyEngine(req, closes) for req in reqs]
    for symbol in dict.fromkeys(req.symbol for req in reqs):
        same = [e for e in engines if e.req.symbol == symbol]
        start, end = min(e.req.from_date for e in same), max(e.req.to_date for e in same)

        def wanted(day: date, same: list[StrategyEngine] = same) -> bool:
            return any(e.req.from_date <= day <= e.req.to_date and e.needs_day(day) for e in same)

        for day in iter_days(Path(parquet_dir) / f"symbol={symbol.upper()}", start, end, wanted):
            for engine in same:
                if engine.req.from_date <= day.day <= engine.req.to_date:
                    engine.run_day(day)
    return [engine.result() for engine in engines]
