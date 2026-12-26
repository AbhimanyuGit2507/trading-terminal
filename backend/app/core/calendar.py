"""Indian F&O date-versioned contract specifications, IST market hours, and expiry calendar."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from app.core.contracts import ExchangeSegment, build_future_contract_id

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN_IST = time(9, 15)
# The cash market's close. A contract stops trading and settles at this time on its expiry day.
MARKET_CLOSE_IST = time(15, 30)
# Other index options trade longer since the exchanges added a closing auction.
_LONGER_SESSIONS = ((date(2026, 12, 7), time(15, 45)), (date(2026, 8, 3), time(15, 40)))
SECONDS_PER_CALENDAR_YEAR = 365.0 * 86400.0

IndexSymbol = Literal["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"]


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    symbol: IndexSymbol
    exchange: ExchangeSegment
    lot_size: int
    strike_step: int
    tick_size: float
    freeze_qty: int
    has_weekly: bool
    expiry_weekday: int  # weekly expiry day, 0=Mon .. 4=Fri
    effective_from: date
    monthly_weekday: int = 3


@dataclass(frozen=True, slots=True)
class ExpiryInfo:
    expiry_date: date
    label: str
    is_weekly: bool
    is_monthly: bool
    dte: int
    lot_size: int


def _spec(
    symbol: IndexSymbol,
    lot: int,
    freeze: int,
    weekly: bool,
    weekday: int,
    start: date,
    monthly_weekday: int | None = None,
) -> InstrumentSpec:
    return InstrumentSpec(
        symbol=symbol,
        exchange="BSE_FNO" if symbol == "SENSEX" else "NSE_FNO",
        lot_size=lot,
        strike_step=50 if symbol in ("NIFTY", "FINNIFTY") else 100,
        tick_size=0.05,
        freeze_qty=freeze,
        has_weekly=weekly,
        expiry_weekday=weekday,
        effective_from=start,
        monthly_weekday=weekday if monthly_weekday is None else monthly_weekday,
    )


# Contract terms by EXPIRY date (not trade date), in order. Sources: NSE/BSE circulars via
# Zerodha bulletins 393605, 411352, 429705, 460276 (lots) and 464015 (freeze limits, 1 Dec 2026).
# For contracts Dhan lists today, register_listed_contracts() overrides the lot size.
_SPEC_HISTORY: dict[IndexSymbol, tuple[InstrumentSpec, ...]] = {
    "NIFTY": (
        _spec("NIFTY", 50, 1800, True, 3, date(2021, 1, 1)),
        _spec("NIFTY", 25, 1800, True, 3, date(2024, 4, 26)),
        _spec("NIFTY", 75, 1800, True, 3, date(2024, 12, 27)),
        _spec("NIFTY", 75, 1800, True, 1, date(2025, 9, 1)),
        _spec("NIFTY", 65, 1755, True, 1, date(2025, 12, 31)),
    ),
    "BANKNIFTY": (
        _spec("BANKNIFTY", 25, 900, True, 3, date(2021, 1, 1)),
        _spec("BANKNIFTY", 15, 900, True, 2, date(2023, 9, 1), monthly_weekday=3),
        _spec("BANKNIFTY", 15, 900, True, 2, date(2024, 3, 1)),
        _spec("BANKNIFTY", 15, 900, False, 2, date(2024, 11, 14)),
        _spec("BANKNIFTY", 15, 900, False, 3, date(2025, 1, 1)),
        _spec("BANKNIFTY", 30, 900, False, 3, date(2025, 2, 1)),
        _spec("BANKNIFTY", 35, 900, False, 3, date(2025, 7, 1)),
        _spec("BANKNIFTY", 35, 900, False, 1, date(2025, 9, 1)),
        _spec("BANKNIFTY", 30, 600, False, 1, date(2025, 12, 31)),
    ),
    "FINNIFTY": (
        _spec("FINNIFTY", 40, 1800, True, 1, date(2021, 1, 1)),
        _spec("FINNIFTY", 25, 1800, True, 1, date(2024, 4, 26)),
        _spec("FINNIFTY", 25, 1800, False, 1, date(2024, 11, 20)),
        _spec("FINNIFTY", 25, 1800, False, 3, date(2025, 1, 1)),
        _spec("FINNIFTY", 65, 1800, False, 3, date(2025, 2, 1)),
        _spec("FINNIFTY", 65, 1800, False, 1, date(2025, 9, 1)),
        _spec("FINNIFTY", 60, 1200, False, 1, date(2025, 12, 31)),
    ),
    "SENSEX": (
        _spec("SENSEX", 10, 1000, True, 4, date(2023, 5, 1)),
        _spec("SENSEX", 20, 1000, True, 1, date(2025, 1, 1)),
        _spec("SENSEX", 20, 1000, True, 3, date(2025, 9, 1)),
        _spec("SENSEX", 25, 1000, True, 3, date(2027, 1, 1)),
    ),
}

# Single expiries that kept an older lot size while newer weeklies had already changed.
_LOT_EXCEPTIONS: dict[tuple[str, date], int] = {("NIFTY", date(2025, 1, 30)): 25}

# Contracts Dhan lists right now: symbol -> {expiry: lot size}. Filled from the scrip master.
_LISTED: dict[str, dict[date, int]] = {}
_LISTED_ON: date | None = None


def register_listed_contracts(listed: dict[str, dict[date, int]], loaded_on: date) -> None:
    """Use the broker's own instrument list for live expiries and lot sizes."""
    global _LISTED, _LISTED_ON
    _LISTED = {sym: dict(rows) for sym, rows in listed.items() if rows}
    _LISTED_ON = loaded_on


def to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def is_trading_day(d: date) -> bool:
    from app.services.market_schedule import get_market_schedule

    return get_market_schedule().is_trading_day(d)


def shift_to_previous_trading_day(d: date) -> date:
    cur = d
    while not is_trading_day(cur):
        cur -= timedelta(days=1)
    return cur


def get_instrument_spec(symbol: str, as_of: date | datetime | None = None) -> InstrumentSpec:
    """Contract terms for the given expiry date (or for contracts expiring around a trade date)."""
    sym = symbol.upper()
    if sym not in _SPEC_HISTORY:
        raise ValueError(f"Unsupported F&O index symbol: {symbol}")
    on_date = (
        datetime.now(IST).date()
        if as_of is None
        else (to_ist(as_of).date() if isinstance(as_of, datetime) else as_of)
    )
    history = _SPEC_HISTORY[sym]  # type: ignore[index]
    selected = history[0]
    for entry in history:
        if entry.effective_from > on_date:
            break
        selected = entry
    lot = _LISTED.get(sym, {}).get(on_date) or _LOT_EXCEPTIONS.get((sym, on_date))
    return replace(selected, lot_size=lot) if lot and lot != selected.lot_size else selected


def _monthly_expiry(symbol: str, year: int, month: int) -> date:
    next_first = date(year + month // 12, month % 12 + 1, 1)
    cur = next_first - timedelta(days=1)
    weekday = get_instrument_spec(symbol, cur).monthly_weekday
    while cur.weekday() != weekday:
        cur -= timedelta(days=1)
    return shift_to_previous_trading_day(cur)


def _calendar_expiries(symbol: str, today: date, count: int) -> dict[date, bool]:
    """Expiry dates from the published weekday rules: {expiry: is_monthly}."""
    out: dict[date, bool] = {}
    year, month = today.year, today.month
    for _ in range(7):
        exp = _monthly_expiry(symbol, year, month)
        if exp >= today:
            out[exp] = True
        year, month = year + month // 12, month % 12 + 1

    monthly_weeks = {d.isocalendar()[:2] for d in out}
    for offset in range(7 * (count + 5)):
        day = today + timedelta(days=offset)
        spec = get_instrument_spec(symbol, day)
        if spec.has_weekly and day.weekday() == spec.expiry_weekday:
            exp = shift_to_previous_trading_day(day)
            if exp >= today and exp.isocalendar()[:2] not in monthly_weeks:
                out[exp] = False
    return out


def has_expired(expiry: date, at: datetime) -> bool:
    """Whether contracts of this expiry have stopped trading at the given moment."""
    now_ist = to_ist(at)
    return expiry < now_ist.date() or (expiry == now_ist.date() and now_ist.time() > MARKET_CLOSE_IST)


def _listed_expiries(symbol: str, today: date) -> dict[date, bool]:
    if _LISTED_ON is None or today < _LISTED_ON:
        return {}  # replaying the past: today's contract list does not apply
    dates = sorted(d for d in _LISTED.get(symbol, {}) if d >= today)
    last_of_month = {(d.year, d.month): d for d in dates}
    return {d: last_of_month[(d.year, d.month)] == d for d in dates}


def get_expiries(
    symbol: str,
    as_of: datetime | date | None = None,
    count: int = 8,
) -> list[ExpiryInfo]:
    """Return sorted upcoming weekly/monthly expiries as of a given IST date/time."""
    now_ist = to_ist(as_of) if isinstance(as_of, datetime) else (
        datetime.combine(as_of, MARKET_OPEN_IST, tzinfo=IST)
        if isinstance(as_of, date)
        else datetime.now(IST)
    )
    today = now_ist.date()
    sym = symbol.upper()
    candidates = _listed_expiries(sym, today) or _calendar_expiries(sym, today, count)
    live = sorted((d, monthly) for d, monthly in candidates.items() if not has_expired(d, now_ist))

    result: list[ExpiryInfo] = []
    for exp_date, is_monthly in live[:count]:
        result.append(
            ExpiryInfo(
                expiry_date=exp_date,
                label=f"{exp_date.strftime('%d %b %y')} ({'M' if is_monthly else 'W'})",
                is_weekly=not is_monthly,
                is_monthly=is_monthly,
                dte=max((exp_date - today).days, 0),
                lot_size=get_instrument_spec(sym, exp_date).lot_size,
            )
        )
    return result


def future_contract_for(symbol: str, expiry: date) -> str:
    """The future that trades beside this option expiry. Futures expire monthly, options weekly."""
    monthly = next((e.expiry_date for e in get_expiries(symbol, expiry) if e.is_monthly), expiry)
    return build_future_contract_id(get_instrument_spec(symbol, monthly).exchange, symbol, monthly)


def options_close(day: date) -> time:
    """When index options stop trading on this day, apart from those that expire on it."""
    return next((close for since, close in _LONGER_SESSIONS if day >= since), MARKET_CLOSE_IST)


def contract_close(expiry: date, day: date) -> time:
    """When a contract with this expiry stops trading on this day."""
    return MARKET_CLOSE_IST if expiry == day else options_close(day)


def last_bar(day: date, expiry: date | None = None) -> datetime:
    """The start of the day's last one-minute bar, as naive IST like the stored prices.

    With an expiry: that contract's own last bar.
    """
    close = options_close(day) if expiry is None else contract_close(expiry, day)
    return datetime.combine(day, close) - timedelta(minutes=1)


def expiry_settlement_datetime(expiry_date: date) -> datetime:
    return datetime.combine(expiry_date, MARKET_CLOSE_IST, tzinfo=IST)


def time_to_expiry_years(eval_dt: datetime, expiry_date: date) -> float:
    """Exact calendar-year fraction until 15:30 IST on expiry_date (0.0 if expired)."""
    t_eval = to_ist(eval_dt)
    t_exp = expiry_settlement_datetime(expiry_date)
    delta_sec = (t_exp - t_eval).total_seconds()
    if delta_sec <= 0.0:
        return 0.0
    return delta_sec / SECONDS_PER_CALENDAR_YEAR


def round_to_tick(price: float, tick_size: float = 0.05, min_price: float = 0.05) -> float:
    if price <= min_price:
        return min_price
    ticks = Decimal(str(price)) / Decimal(str(tick_size))
    rounded = float(ticks.quantize(Decimal(1)) * Decimal(str(tick_size)))
    return max(min_price, round(rounded, 2))
