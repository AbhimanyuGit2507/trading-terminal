"""What NSE publishes every evening about shares with options, and who may not be bought tomorrow.

Three things are kept:
- one line per stock and day: prices, volatility and open interest (`symbol=STOCKS_EOD`),
- every option of the newest day, which stands in for live prices while the market is closed
  (`symbol=STOCKS_CLOSE`, one file that is replaced each day),
- the list of stocks in which no new position may be opened, and the largest quantity per order.

A price is only taken from a contract that traded that day: NSE repeats old prices for the others.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import re
import zipfile
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import astuple, dataclass, field, fields
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import duckdb
import httpx

from app.core.calendar import (
    IST,
    is_trading_day,
    last_bar,
    options_close,
    shift_to_previous_trading_day,
    time_to_expiry_years,
)
from app.core.stocks import (
    add_lots,
    ban_list,
    find_stock,
    restore_saved,
    set_ban_list,
    set_freeze_limits,
    to_saved,
)
from app.quant.black76 import SIGMA_FLOOR, implied_volatility_black76, nearest_strike
from app.quant.option_rows import SideQuote, forward_from_prices
from app.services.eod_history import NseRefused, fetch_nse_file
from app.services.historical_ingestor import one_version

logger = logging.getLogger(__name__)

DAYS = "STOCKS_EOD"
CLOSE = "STOCKS_CLOSE"
FIRST_DAY = date(2024, 7, 8)  # NSE's files have today's layout, with lot sizes, from here on
_ARCHIVES = "https://nsearchives.nseindia.com"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
_IV_MIN_DAYS = 7  # in its last days an option's volatility says little about the stock
_MAX_ATM_GAP = 0.05  # a strike further away than this is not at the money
_FIRST_SPAN = timedelta(days=35)
_CHAIN_STRIKES = 30  # on each side of the price


@dataclass(slots=True)
class StockDay:
    """One stock on one day. None means that NSE's files did not tell."""

    trade_date: date
    symbol: str
    spot: float
    prev_close: float | None = None
    volatility: float | None = None  # NSE's own, from daily price changes, per cent a year
    lot_size: int = 0
    expiry: date | None = None  # the one that the option values below are of
    atm_strike: float | None = None
    atm_iv: float | None = None  # per cent
    straddle: float | None = None
    future_expiry: date | None = None
    future_price: float | None = None
    future_change_pct: float | None = None
    future_oi: int = 0  # shares, all expiries together, so that moving to the next month cancels out
    future_oi_change: int | None = None
    call_oi: int = 0
    put_oi: int = 0
    call_oi_change: int | None = None
    put_oi_change: int | None = None
    option_lots: int = 0  # traded that day
    traded_strikes: int = 0  # options that traded at least once
    position_limit_pct: float | None = None  # how much of the market-wide limit is used


@dataclass(frozen=True, slots=True)
class ClosingChain:
    as_of: datetime
    spot: float
    future: float
    calls: Mapping[float, SideQuote]
    puts: Mapping[float, SideQuote]


@dataclass(slots=True)
class Contract:
    """One line of NSE's file."""

    symbol: str
    expiry: date
    strike: float
    kind: str  # CE, PE or FUT
    close: float  # 0 when it did not trade
    prev_close: float
    oi: int
    oi_change: int
    lots_traded: int
    lot_size: int
    spot: float


@dataclass(slots=True)
class StockSyncStatus:
    running: bool = False
    done_days: int = 0
    total_days: int = 0
    message: str = ""


@dataclass(slots=True)
class _Day:
    rows: list[StockDay] = field(default_factory=list)
    contracts: list[Contract] = field(default_factory=list)


# ---------------------------------------------------------------- reading NSE's files


def parse_contracts(lines: Iterable[str]) -> list[Contract]:
    """Stock futures and options from NSE's daily derivatives file."""
    reader = csv.reader(lines)
    at = {name: i for i, name in enumerate(next(reader, []))}
    kind, symbol, expiry, strike, option = (
        at[n] for n in ("FinInstrmTp", "TckrSymb", "XpryDt", "StrkPric", "OptnTp")
    )
    close, prev, spot, oi, oi_change, traded, lot = (
        at[n]
        for n in ("ClsPric", "PrvsClsgPric", "UndrlygPric", "OpnIntrst", "ChngInOpnIntrst", "TtlTradgVol", "NewBrdLotQty")
    )
    days: dict[str, date] = {}
    out: list[Contract] = []
    for row in reader:
        if len(row) <= lot or row[kind] not in ("STO", "STF"):
            continue
        day = row[expiry]
        if day not in days:
            days[day] = date.fromisoformat(day)
        lots_traded = int(float(row[traded] or 0))
        is_option = row[kind] == "STO"
        out.append(
            Contract(
                symbol=row[symbol],
                expiry=days[day],
                strike=float(row[strike]) if is_option else 0.0,
                kind=row[option] if is_option else "FUT",
                close=float(row[close] or 0) if lots_traded > 0 else 0.0,
                prev_close=float(row[prev] or 0),
                oi=int(float(row[oi] or 0)),
                oi_change=int(float(row[oi_change] or 0)),
                lots_traded=lots_traded,
                lot_size=int(float(row[lot] or 0)),
                spot=float(row[spot] or 0),
            )
        )
    return out


def parse_volatility(text: str) -> dict[str, tuple[float, float]]:
    """symbol -> (previous close, volatility in per cent a year)."""
    out: dict[str, tuple[float, float]] = {}
    for row in list(csv.reader(io.StringIO(text)))[1:]:
        try:
            out[row[1].strip()] = (float(row[3]), round(float(row[7]) * 100, 2))
        except (IndexError, ValueError):
            continue
    return out


def parse_position_limits(text: str) -> dict[str, float]:
    """symbol -> per cent of the market-wide position limit in use (a ban starts at 95)."""
    out: dict[str, float] = {}
    for row in csv.DictReader(io.StringIO(text), skipinitialspace=True):
        try:
            limit = float(row["MWPL"])
            out[row["NSE Symbol"].strip()] = round(float(row["Future Equivalent Open Interest"]) / limit * 100, 1)
        except (KeyError, TypeError, ValueError, ZeroDivisionError, AttributeError):
            continue
    return out


def parse_ban_list(text: str) -> tuple[date, list[str]]:
    """(the day it is for, the stocks in which only closing a position is allowed)."""
    named = re.search(r"Trade Date\s+(\d{1,2}-[A-Za-z]{3}-\d{4})", text)
    if named is None:
        raise ValueError("NSE's ban list names no day")
    day = datetime.strptime(named[1].title(), "%d-%b-%Y").date()
    rows = csv.reader(io.StringIO(text[named.end() :]))
    return day, [row[1].strip() for row in rows if len(row) > 1 and row[0].strip().isdigit()]


def parse_freeze_limits(text: str) -> dict[str, int]:
    """symbol -> the largest quantity NSE takes in one order."""
    return {
        row[1].strip(): int(row[2])
        for row in csv.reader(io.StringIO(text))
        if len(row) > 2 and row[2].strip().isdigit()
    }


# ---------------------------------------------------------------- one line per stock


def summarise(
    day: date,
    contracts: list[Contract],
    volatility: Mapping[str, tuple[float | None, float | None]],
    limits: Mapping[str, float],
    changes_known: bool = True,
) -> list[StockDay]:
    """`changes_known`: whether the contracts tell how their open interest changed."""
    by_symbol: dict[str, list[Contract]] = {}
    for c in contracts:
        by_symbol.setdefault(c.symbol, []).append(c)
    return [
        _one_stock(day, symbol, group, volatility.get(symbol), limits.get(symbol), changes_known)
        for symbol, group in sorted(by_symbol.items())
        if group[0].spot > 0
    ]


def _one_stock(
    day: date,
    symbol: str,
    group: list[Contract],
    volatility: tuple[float | None, float | None] | None,
    limit: float | None,
    changes_known: bool,
) -> StockDay:
    spot = group[0].spot
    row = StockDay(day, symbol, spot, position_limit_pct=limit)
    if volatility is not None:
        row.prev_close, row.volatility = volatility
    futures = sorted((c for c in group if c.kind == "FUT"), key=lambda c: c.expiry)
    options = [c for c in group if c.kind != "FUT"]
    row.future_oi = sum(c.oi for c in futures)
    row.future_oi_change = sum(c.oi_change for c in futures) if changes_known else None
    if futures:
        near = futures[0]
        row.future_expiry, row.lot_size = near.expiry, near.lot_size
        row.future_price = near.close or None
        if near.close > 0 and near.prev_close > 0:
            row.future_change_pct = round((near.close / near.prev_close - 1) * 100, 2)
    for c in options:
        if c.kind == "CE":
            row.call_oi += c.oi
            row.call_oi_change = (row.call_oi_change or 0) + c.oi_change if changes_known else None
        else:
            row.put_oi += c.oi
            row.put_oi_change = (row.put_oi_change or 0) + c.oi_change if changes_known else None
        row.option_lots += c.lots_traded
        row.traded_strikes += c.lots_traded > 0
    _add_volatility(row, day, spot, options)
    return row


def _add_volatility(row: StockDay, day: date, spot: float, options: list[Contract]) -> None:
    """At-the-money volatility of the nearest expiry that still has some days to go."""
    expiries = sorted({c.expiry for c in options})
    expiry = next((e for e in expiries if (e - day).days >= _IV_MIN_DAYS), expiries[-1] if expiries else None)
    if expiry is None:
        return
    row.expiry = expiry
    calls = {c.strike: c.close for c in options if c.expiry == expiry and c.kind == "CE" and c.close > 0}
    puts = {c.strike: c.close for c in options if c.expiry == expiry and c.kind == "PE" and c.close > 0}
    near = {k for k in calls.keys() & puts.keys() if abs(k / spot - 1) <= _MAX_ATM_GAP}
    synthetic = forward_from_prices({k: calls[k] for k in near}, {k: puts[k] for k in near})
    if synthetic is None:
        return
    forward = synthetic[0]
    strike = nearest_strike(near, forward)
    years = time_to_expiry_years(datetime.combine(day, options_close(day), IST), expiry)
    found = [
        iv
        for iv in (
            implied_volatility_black76(calls[strike], forward, strike, years, "CE"),
            implied_volatility_black76(puts[strike], forward, strike, years, "PE"),
        )
        if iv > SIGMA_FLOOR
    ]
    row.atm_strike, row.straddle = strike, round(calls[strike] + puts[strike], 2)
    if found:
        row.atm_iv = round(sum(found) / len(found) * 100, 2)


async def fetch_day(client: httpx.AsyncClient, day: date) -> _Day | None:
    """One day from NSE, or None when the market was closed or the file is not out yet."""
    archive = await fetch_nse_file(
        client, f"{_ARCHIVES}/content/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    )
    if archive is None:
        return None
    volatility = await _optional(client, f"{_ARCHIVES}/archives/nsccl/volt/FOVOLT_{day:%d%m%Y}.csv")
    limits = await _optional(client, f"{_ARCHIVES}/archives/nsccl/mwpl/combineoi_{day:%d%m%Y}.zip")

    def read() -> _Day:
        with zipfile.ZipFile(io.BytesIO(archive)) as zf, zf.open(zf.namelist()[0]) as raw:
            contracts = parse_contracts(io.TextIOWrapper(raw, encoding="utf-8"))
        rows = summarise(
            day,
            contracts,
            parse_volatility(volatility.decode("utf-8", errors="replace")) if volatility else {},
            parse_position_limits(_first_csv(limits)) if limits else {},
        )
        return _Day(rows, contracts)

    result = await asyncio.to_thread(read)
    return result if result.rows else None


def _first_csv(archive: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
            return zf.read(name).decode("utf-8", errors="replace")
    except (zipfile.BadZipFile, StopIteration):
        return ""


async def _optional(client: httpx.AsyncClient, url: str) -> bytes | None:
    """An extra file: the day is worth keeping without it."""
    try:
        return await fetch_nse_file(client, url)
    except RuntimeError as exc:
        logger.warning("%s", exc)
        return None


# ---------------------------------------------------------------- stored files

_SQL_TYPES = {"date": "DATE", "str": "VARCHAR", "float": "DOUBLE", "int": "BIGINT"}
_COLUMNS = {f.name: _SQL_TYPES[str(f.type).split(" | ")[0]] for f in fields(StockDay)}
_CLOSE_COLUMNS = {
    "trade_date": "DATE",
    "symbol": "VARCHAR",
    "expiry": "DATE",
    "strike": "DOUBLE",
    "kind": "VARCHAR",
    "close": "DOUBLE",
    "oi": "BIGINT",
    "oi_change": "BIGINT",
    "spot": "DOUBLE",
}


def _write(path: Path, columns: dict[str, str], rows: Iterable[tuple[Any, ...]], order: str, merge: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp_{os.getpid()}.parquet_writing"
    values = {name: list(column) for name, column in zip(columns, zip(*rows, strict=True), strict=True)}
    selected = ", ".join(f"unnest(${name})::{kind} AS {name}" for name, kind in columns.items())
    with duckdb.connect(":memory:") as con:
        con.execute("SET memory_limit='96MB'; SET threads=1;")
        con.execute(f"CREATE TABLE fresh AS SELECT {selected}", values)
        keep = ""
        if merge and path.exists():
            keep = (
                f"UNION ALL SELECT {', '.join(columns)} FROM read_parquet('{_sql(path)}', hive_partitioning=false) "
                "WHERE trade_date NOT IN (SELECT DISTINCT trade_date FROM fresh)"
            )
        con.execute(
            f"COPY (SELECT * FROM (SELECT * FROM fresh {keep}) ORDER BY {order}) "
            f"TO '{_sql(tmp)}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 4096)"
        )
    tmp.replace(path)


def _sql(path: Path) -> str:
    return str(path).replace("'", "''")


def _close_path(parquet_dir: str | Path) -> Path:
    # One file for the newest day, whichever that is. The backup wants a year and a month in the name.
    return Path(parquet_dir) / f"symbol={CLOSE}" / "year=0001" / "month=01" / "data.parquet"


def _day_files(parquet_dir: str | Path) -> list[Path]:
    return sorted((Path(parquet_dir) / f"symbol={DAYS}").glob("year=*/month=*/data.parquet"))


def save_days(parquet_dir: str | Path, days: Iterable[list[StockDay]]) -> None:
    by_month: dict[tuple[int, int], list[StockDay]] = {}
    for rows in days:
        for row in rows:
            by_month.setdefault((row.trade_date.year, row.trade_date.month), []).append(row)
    for (year, month), rows in by_month.items():
        path = Path(parquet_dir) / f"symbol={DAYS}" / f"year={year:04d}" / f"month={month:02d}" / "data.parquet"
        _write(path, _COLUMNS, map(astuple, rows), "trade_date, symbol", merge=True)


def save_close(parquet_dir: str | Path, day: date, contracts: list[Contract]) -> None:
    rows = (
        (day, c.symbol, c.expiry, c.strike, c.kind, c.close, c.oi, c.oi_change, c.spot)
        for c in contracts
        if c.close > 0 or c.oi > 0
    )
    _write(_close_path(parquet_dir), _CLOSE_COLUMNS, rows, "symbol, expiry, strike, kind", merge=False)


def load_share_closes(parquet_dir: str | Path, symbols: set[str]) -> dict[tuple[str, date], float]:
    """What each share closed at. NSE's close is the average of the last half hour, which settles contracts."""
    if not symbols:
        return {}
    sql = "SELECT symbol, trade_date, spot FROM {source} WHERE list_contains(?, symbol)"
    return {(s, day): spot for s, day, spot in _query(_day_files(parquet_dir), sql, sorted(symbols))}


def _query(files: list[Path], sql: str, *values: object) -> list[tuple[Any, ...]]:
    if not files:
        return []
    with duckdb.connect(":memory:") as con:
        con.execute("SET memory_limit='96MB'; SET threads=1;")
        source = "read_parquet([" + ", ".join(f"'{_sql(f)}'" for f in files) + "], hive_partitioning=false)"
        return con.execute(sql.format(source=source), list(values)).fetchall()


# ---------------------------------------------------------------- the service


@dataclass(slots=True)
class VolatilityHistory:
    """Where today's volatility stands among the stored days."""

    days: int
    rank: float | None  # 0 = the lowest stored, 100 = the highest
    percentile: float | None  # share of stored days that were lower


_RANK_MIN_DAYS = 20
_RANK_WINDOW = timedelta(days=365)


# (day, open interest the day before) -> (contracts, each share's price the day before)
AskDhan = Callable[
    [date, Mapping[tuple[str, date, float, str], int]], Awaitable[tuple[list[Contract], dict[str, float]] | None]
]
_REFUSED_FOR = timedelta(hours=24)
_SHARES_TRADE_FROM, _SHARES_TRADE_UNTIL = time(9, 20), time(15, 25)
_SETTLED_AFTER = timedelta(minutes=15)  # after the close, until the last quotes stand still


class StockData:
    """Keeps NSE's stock data current and answers from memory."""

    def __init__(
        self,
        parquet_dir: str | Path,
        back_up: Callable[[], Awaitable[None]],
        load_settings: Callable[[], Awaitable[dict[str, Any]]],
        save_settings: Callable[[dict[str, Any]], Awaitable[None]],
        client: httpx.AsyncClient | None = None,
        ask_dhan: AskDhan | None = None,
        ask_closes: Callable[[date], Awaitable[dict[str, float]]] | None = None,
    ) -> None:
        self.parquet_dir = parquet_dir
        self.nse_refuses = False
        self._ask_dhan = ask_dhan
        self._ask_closes = ask_closes
        self._closes_before: tuple[date, dict[str, float]] | None = None
        self._ask_nse_again: datetime | None = None
        self.status = StockSyncStatus()
        self.problem = ""  # why the newest data could not be fetched
        self._back_up = back_up
        self._load_settings = load_settings
        self._save_settings = save_settings
        self._client = client
        self._task: asyncio.Task[None] | None = None
        self._freeze_day: date | None = None
        self._saved: dict[str, Any] = {}
        self._latest: tuple[int, dict[str, StockDay], dict[str, VolatilityHistory]] | None = None
        self._chains: OrderedDict[tuple[int, str, date], ClosingChain | None] = OrderedDict()

    # -- the ban list

    async def refresh_rules(self, now: datetime) -> None:
        """The ban list for the next session and the order size limits. Asked again until they are there."""
        if self._refused(now):
            return
        wanted = now.date()
        if now.time() > options_close(wanted) or not is_trading_day(wanted):
            wanted += timedelta(days=1)
            while not is_trading_day(wanted):
                wanted += timedelta(days=1)
        async with self._http() as http:
            if ban_list()[0] != wanted:
                try:
                    text = await fetch_nse_file(http, f"{_ARCHIVES}/content/fo/fo_secban.csv")
                except NseRefused:
                    self._mark_refused(now)
                    return
                if text is not None:
                    set_ban_list(*parse_ban_list(text.decode("utf-8", errors="replace")))
            if self._freeze_day != now.date():
                text = await fetch_nse_file(http, f"{_ARCHIVES}/content/fo/qtyfreeze.csv")
                if text is not None and (limits := parse_freeze_limits(text.decode("utf-8", errors="replace"))):
                    set_freeze_limits(limits)
                    self._freeze_day = now.date()
        await self.remember()

    async def restore(self) -> None:
        """What was known before the restart."""
        saved = await self._load_settings()
        self._saved = saved
        if saved.get("terms"):
            restore_saved(saved["terms"])
        if saved.get("ban_day"):
            set_ban_list(date.fromisoformat(saved["ban_day"]), saved["banned"])
        if saved.get("closes_of"):
            self._closes_before = date.fromisoformat(saved["closes_of"]), saved["closes_before"]

    async def remember(self) -> None:
        ban_day, banned = ban_list()
        data = {
            "ban_day": ban_day.isoformat() if ban_day else None,
            "banned": sorted(banned),
            "terms": to_saved(),
        }
        if self._closes_before is not None:
            data |= {"closes_of": self._closes_before[0].isoformat(), "closes_before": self._closes_before[1]}
        if data != self._saved:
            await self._save_settings(data)
            self._saved = data

    # -- the daily file

    @staticmethod
    def newest_published(now: datetime) -> date:
        """The last day whose files can be out: NSE publishes them in the evening."""
        return shift_to_previous_trading_day(now.date() if now.hour >= 18 else now.date() - timedelta(days=1))

    async def keep_current(self, now: datetime) -> None:
        """The newest day, and on a new installation the month before it."""
        if self._refused(now):
            await self._learn_closes(now)
            await self._day_from_dhan(now)
            return
        newest = self.newest_published(now)
        stored = await asyncio.to_thread(self.stored_days)
        if (not stored or stored[-1] < newest) and self.start(
            stored[-1] if stored else newest - _FIRST_SPAN, newest
        ):
            await self.wait()

    def _refused(self, now: datetime) -> bool:
        if self._ask_nse_again is not None and now >= self._ask_nse_again:
            self._ask_nse_again, self.nse_refuses = None, False
        return self.nse_refuses

    def _mark_refused(self, now: datetime) -> None:
        self.nse_refuses, self._ask_nse_again = True, now + _REFUSED_FOR

    @staticmethod
    def last_session(now: datetime) -> date | None:
        """The day that Dhan's quotes stand for, or None while they still move."""
        today = now.date()
        if not is_trading_day(today) or now.time() < time(8, 30):
            return shift_to_previous_trading_day(today - timedelta(days=1))
        settled = datetime.combine(today, options_close(today), IST) + _SETTLED_AFTER
        return today if now >= settled else None

    def closes_before(self, day: date) -> Mapping[str, float]:
        """What each share closed at before this day; empty when that was not learned while it traded."""
        return self._closes_before[1] if self._closes_before is not None and self._closes_before[0] == day else {}

    async def _learn_closes(self, now: datetime) -> None:
        today = now.date()
        if self._ask_closes is None or self.closes_before(today) or not is_trading_day(today):
            return
        if not _SHARES_TRADE_FROM <= now.time() < _SHARES_TRADE_UNTIL:
            return
        if closes := await self._ask_closes(today):
            self._closes_before = today, closes
            await self.remember()

    async def _day_from_dhan(self, now: datetime) -> None:
        day = self.last_session(now)
        if self._ask_dhan is None or day is None:
            return
        stored = await asyncio.to_thread(self.stored_days)
        if stored and stored[-1] >= day and not await asyncio.to_thread(self._without_changes, day):
            return
        before = shift_to_previous_trading_day(day - timedelta(days=1))
        open_before = await asyncio.to_thread(self._open_interest_of, before)
        try:
            got = await self._ask_dhan(day, open_before)
        except (httpx.HTTPError, RuntimeError) as exc:
            self.problem = f"Dhan's closing figures did not come: {exc}"
            raise
        if got is None:
            return
        contracts, prices_before = got

        def store() -> list[StockDay]:
            known = {s: (price, None) for s, price in {**prices_before, **self.closes_before(day)}.items()}
            rows = summarise(day, contracts, known, {}, changes_known=bool(open_before))
            save_close(self.parquet_dir, day, contracts)
            return rows

        await self._store([await asyncio.to_thread(store)])
        self.problem = ""
        logger.info("Stock figures of %s taken from Dhan: %d contracts", day, len(contracts))

    def _without_changes(self, day: date) -> bool:
        """Every share of that day was kept as unchanged, which is only Dhan's answer after the close."""
        sql = "SELECT count(prev_close), count_if(prev_close <> spot) FROM {source} WHERE trade_date = ?"
        known, moved = _query(_day_files(self.parquet_dir), sql, day)[0]
        return known > 1 and moved == 0

    def _open_interest_of(self, day: date) -> dict[tuple[str, date, float, str], int]:
        path = _close_path(self.parquet_dir)
        if not path.exists():
            return {}
        rows = _query([path], "SELECT symbol, expiry, strike, kind, oi FROM {source} WHERE trade_date = ?", day)
        return {(symbol, expiry, strike, kind): oi for symbol, expiry, strike, kind, oi in rows}

    def start(self, first_day: date, last_day: date) -> bool:
        """Fetch missing days in the background. False when that is going on already."""
        if self.nse_refuses:
            return False
        if self._task is not None and not self._task.done():
            return False
        self.status = StockSyncStatus(running=True)
        self._task = asyncio.create_task(self._run(max(first_day, FIRST_DAY), last_day))
        return True

    async def wait(self) -> None:
        if self._task is not None:
            await self._task

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def stored_days(self) -> list[date]:
        sql = "SELECT DISTINCT trade_date FROM {source} ORDER BY trade_date"
        return [row[0] for row in _query(_day_files(self.parquet_dir), sql)]

    async def _run(self, first_day: date, last_day: date) -> None:
        try:
            saved = await self._sync(first_day, last_day)
            self.problem = ""
            self.status.message = f"{saved} new day(s) saved" if saved else "Already up to date"
        except asyncio.CancelledError:
            self.status.message = "Stopped"
            raise
        except NseRefused:
            self._mark_refused(datetime.now(IST))
            self.status.message = "NSE does not answer this server"
        except Exception as exc:  # noqa: BLE001 - shown to the user; what was saved is kept
            logger.warning("NSE stock data stopped: %s", exc)
            self.problem = str(exc)
            self.status.message = f"Stopped early: {exc}"
        finally:
            self.status.running = False

    async def _sync(self, first_day: date, last_day: date) -> int:
        """Newest day first, so that the screens have something to show soon."""
        have = set(await asyncio.to_thread(self.stored_days))
        newest = max(have, default=None)
        span = (last_day - first_day).days
        wanted = [d for i in range(span + 1) if is_trading_day(d := last_day - timedelta(days=i)) and d not in have]
        self.status.total_days = len(wanted)
        saved = 0
        batch: list[list[StockDay]] = []
        async with self._http() as http:
            for day in wanted:
                got = await fetch_day(http, day)
                self.status.done_days += 1
                if got is None:
                    continue
                add_lots(_lots_of(got.contracts))
                if newest is None or day > newest:
                    await asyncio.to_thread(save_close, self.parquet_dir, day, got.contracts)
                    newest = day
                batch.append(got.rows)
                saved += 1
                if saved == 1 or len(batch) == 10:
                    await self._store(batch)
                    batch = []
        if batch:
            await self._store(batch)
        return saved

    async def _store(self, batch: list[list[StockDay]]) -> None:
        await asyncio.to_thread(save_days, self.parquet_dir, batch)
        await self._back_up()
        await self.remember()

    def _http(self) -> httpx.AsyncClient | _Borrowed:
        if self._client is not None:
            return _Borrowed(self._client)
        return httpx.AsyncClient(headers=_HEADERS, timeout=40.0, follow_redirects=True)

    # -- answers

    def latest(self) -> tuple[dict[str, StockDay], dict[str, VolatilityHistory]]:
        """The newest day of every stock, and where its volatility stands. Read again when a file changes."""
        files = _day_files(self.parquet_dir)
        version = max((f.stat().st_mtime_ns for f in files), default=0)
        if self._latest is None or self._latest[0] != version:
            newest = _query(files, "SELECT max(trade_date) FROM {source}")
            day = newest[0][0] if newest else None
            rows: dict[str, StockDay] = {}
            ranks: dict[str, VolatilityHistory] = {}
            if day is not None:
                names = ", ".join(_COLUMNS)
                recent = [f for f in files if f == files[-1]]
                rows = {
                    r[1]: StockDay(*r) for r in _query(recent, f"SELECT {names} FROM {{source}} WHERE trade_date = ?", day)
                }
                sql = (
                    "SELECT symbol, count(atm_iv), min(atm_iv), max(atm_iv), "
                    "count(*) FILTER (WHERE atm_iv < today), any_value(today) FROM "
                    "(SELECT *, max(atm_iv) FILTER (WHERE trade_date = ?) OVER (PARTITION BY symbol) AS today "
                    "FROM {source} WHERE trade_date > ?) GROUP BY symbol"
                )
                for symbol, count, low, high, lower, today in _query(files, sql, day, day - _RANK_WINDOW):
                    enough = count >= _RANK_MIN_DAYS and today is not None and high > low
                    ranks[symbol] = VolatilityHistory(
                        days=count,
                        rank=round((today - low) / (high - low) * 100, 1) if enough else None,
                        percentile=round(lower / count * 100, 1) if enough else None,
                    )
            self._latest = (version, rows, ranks)
        return self._latest[1], self._latest[2]

    def history(self, symbol: str) -> list[StockDay]:
        names = ", ".join(_COLUMNS)
        sql = f"SELECT {names} FROM {{source}} WHERE symbol = ? ORDER BY trade_date"
        return [StockDay(*row) for row in _query(_day_files(self.parquet_dir), sql, symbol)]

    def closing_chain(self, symbol: str, expiry: date) -> ClosingChain | None:
        """Every option of a stock as the newest stored day left it, near the price."""
        path = _close_path(self.parquet_dir)
        if find_stock(symbol) is None or not path.exists():
            return None
        key = (path.stat().st_mtime_ns, symbol, expiry)
        if key in self._chains:
            return self._chains[key]
        with one_version(path) as pinned:
            rows = _query(
                [pinned],
                "SELECT trade_date, strike, kind, close, oi, oi_change, spot FROM {source} "
                "WHERE symbol = ? AND expiry = ? ORDER BY strike",
                symbol,
                expiry,
            )
        chain = _closing_chain(symbol, expiry, rows) if rows else None
        self._chains[key] = chain
        while len(self._chains) > 40:
            self._chains.popitem(last=False)
        return chain


def _closing_chain(symbol: str, expiry: date, rows: list[tuple[Any, ...]]) -> ClosingChain:
    day, spot = rows[0][0], rows[0][6]
    future = next((r[3] for r in rows if r[2] == "FUT"), 0.0)
    sides: dict[str, dict[float, SideQuote]] = {"CE": {}, "PE": {}}
    for _, strike, kind, close, oi, oi_change, _spot in rows:
        if kind in sides:
            sides[kind][strike] = SideQuote(ltp=close, oi=oi, oi_change=oi_change)
    by_distance = sorted(sides["CE"].keys() | sides["PE"].keys(), key=lambda k: abs(k - spot))
    near = set(by_distance[: 2 * _CHAIN_STRIKES + 1])
    return ClosingChain(
        as_of=last_bar(day, expiry, symbol).replace(second=59, tzinfo=IST),
        spot=spot,
        future=future,
        calls={k: q for k, q in sides["CE"].items() if k in near},
        puts={k: q for k, q in sides["PE"].items() if k in near},
    )


def _lots_of(contracts: list[Contract]) -> dict[str, dict[date, int]]:
    lots: dict[str, dict[date, int]] = {}
    for c in contracts:
        if c.lot_size > 0:
            lots.setdefault(c.symbol, {})[c.expiry] = c.lot_size
    return lots


class _Borrowed:
    """A client that belongs to someone else and must stay open."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def __aenter__(self) -> httpx.AsyncClient:
        return self._client

    async def __aexit__(self, *_: object) -> None:
        return None
