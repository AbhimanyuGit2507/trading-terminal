"""Daily closing prices for every NIFTY option strike, plus India VIX, from NSE's free files.

Dhan's minute history only holds strikes near the index, which is too narrow for a condor's
outer legs. NSE publishes a file per trading day with every strike, so rules that act once a day
can be tested on real prices for years without a paid data plan.

Files are stored as `symbol=NIFTY_EOD/year=YYYY/month=MM/data.parquet`, next to the minute
history, so the existing Postgres backup and restore covers them too.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import zipfile
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import httpx

logger = logging.getLogger(__name__)

EOD_SYMBOL = "NIFTY_EOD"
EOD_FIRST_DAY = date(2021, 1, 1)  # contract sizes and tax rates are only known from here
_NEW_FORMAT_FROM = date(2024, 7, 8)
_BASE_URL = "https://nsearchives.nseindia.com/content"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
_MAX_DAYS_TO_EXPIRY = 40
_MAX_STRIKE_GAP = 0.15  # keep strikes within 15% of the index


@dataclass(frozen=True, slots=True)
class EodOption:
    expiry: date
    strike: float
    option_type: str
    close: float
    settle: float
    volume: int
    oi: int


@dataclass(slots=True)
class EodDay:
    day: date
    spot: float
    vix: float
    options: list[EodOption] = field(default_factory=list)


@dataclass(slots=True)
class EodSyncStatus:
    running: bool = False
    done_days: int = 0
    total_days: int = 0
    saved_days: int = 0
    message: str = ""


def _urls(day: date) -> tuple[str, str]:
    index_url = f"{_BASE_URL}/indices/ind_close_all_{day:%d%m%Y}.csv"
    if day >= _NEW_FORMAT_FROM:
        return index_url, f"{_BASE_URL}/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    month = day.strftime("%b").upper()
    name = f"fo{day:%d}{month}{day:%Y}bhav.csv.zip"
    return index_url, f"{_BASE_URL}/historical/DERIVATIVES/{day:%Y}/{month}/{name}"


def parse_index_file(text: str) -> tuple[float, float]:
    """(NIFTY close, India VIX close) from NSE's daily index file."""
    closes = {
        row["Index Name"].strip().upper(): row["Closing Index Value"]
        for row in csv.DictReader(io.StringIO(text))
        if row.get("Index Name")
    }
    try:
        return float(closes["NIFTY 50"]), float(closes["INDIA VIX"])
    except (KeyError, ValueError) as exc:
        raise ValueError("NSE's index file has no NIFTY or India VIX close") from exc


def parse_fo_file(lines: Iterable[str], day: date, spot: float) -> list[EodOption]:
    """NIFTY option rows near the index from either of NSE's two daily file layouts."""
    out: list[EodOption] = []
    for row in csv.DictReader(lines):
        if "TckrSymb" in row:  # layout used since 8 July 2024
            if row["TckrSymb"] != "NIFTY" or row["FinInstrmTp"] != "IDO":
                continue
            expiry = date.fromisoformat(row["XpryDt"])
            opt = EodOption(
                expiry=expiry,
                strike=float(row["StrkPric"]),
                option_type=row["OptnTp"],
                close=float(row["ClsPric"]),
                settle=float(row["SttlmPric"]),
                volume=int(row["TtlTradgVol"]),
                oi=int(row["OpnIntrst"]),
            )
        else:
            if row["SYMBOL"] != "NIFTY" or row["INSTRUMENT"] != "OPTIDX":
                continue
            expiry = datetime.strptime(row["EXPIRY_DT"], "%d-%b-%Y").date()
            opt = EodOption(
                expiry=expiry,
                strike=float(row["STRIKE_PR"]),
                option_type=row["OPTION_TYP"],
                close=float(row["CLOSE"]),
                settle=float(row["SETTLE_PR"]),
                volume=int(float(row["CONTRACTS"])),
                oi=int(float(row["OPEN_INT"])),
            )
        near = abs(opt.strike / spot - 1) <= _MAX_STRIKE_GAP
        soon = 0 <= (expiry - day).days <= _MAX_DAYS_TO_EXPIRY
        if near and soon and (opt.volume > 0 or opt.oi > 0):
            out.append(opt)
    return out


def _dir(parquet_dir: str | Path) -> Path:
    return Path(parquet_dir) / f"symbol={EOD_SYMBOL}"


def save_eod_days(parquet_dir: str | Path, days: list[EodDay]) -> None:
    """Merge days into their monthly files; a day that is already stored is replaced."""
    by_month: dict[tuple[int, int], list[EodDay]] = {}
    for d in days:
        by_month.setdefault((d.day.year, d.day.month), []).append(d)
    for (year, month), group in by_month.items():
        path = _dir(parquet_dir) / f"year={year:04d}" / f"month={month:02d}" / "data.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".tmp_{os.getpid()}.parquet_writing"
        columns: dict[str, list[object]] = {name: [] for name in _COLUMNS}
        for d in group:
            for o in d.options:
                values = (
                    d.day, o.expiry, o.strike, o.option_type, o.close, o.settle, o.volume, o.oi,
                    d.spot, d.vix,
                )
                for name, value in zip(_COLUMNS, values, strict=True):
                    columns[name].append(value)
        selected = ", ".join(f"unnest(${name})::{kind} AS {name}" for name, kind in _COLUMNS.items())
        with duckdb.connect(":memory:") as con:
            con.execute(f"CREATE TABLE fresh AS SELECT {selected}", columns)
            keep = ""
            if path.exists():
                keep = (
                    f"UNION ALL SELECT {', '.join(_COLUMNS)} FROM read_parquet('{_sql(path)}', "
                    "hive_partitioning=false) "
                    "WHERE trade_date NOT IN (SELECT DISTINCT trade_date FROM fresh)"
                )
            con.execute(
                f"COPY (SELECT * FROM (SELECT * FROM fresh {keep}) "
                "ORDER BY trade_date, expiry, option_type, strike) "
                f"TO '{_sql(tmp)}' (FORMAT PARQUET, COMPRESSION ZSTD)"
            )
        tmp.replace(path)


_COLUMNS: dict[str, str] = {
    "trade_date": "DATE",
    "expiry": "DATE",
    "strike": "DOUBLE",
    "option_type": "VARCHAR",
    "close": "DOUBLE",
    "settle": "DOUBLE",
    "volume": "BIGINT",
    "oi": "BIGINT",
    "spot": "DOUBLE",
    "vix": "DOUBLE",
}


def _sql(path: Path) -> str:
    return str(path).replace("'", "''")


def _files(parquet_dir: str | Path) -> list[str]:
    return [str(p) for p in sorted(_dir(parquet_dir).glob("year=*/month=*/data.parquet"))]


def load_index_closes(parquet_dir: str | Path) -> list[tuple[date, float, float]]:
    """Every stored (day, NIFTY close, India VIX close), oldest first."""
    files = _files(parquet_dir)
    if not files:
        return []
    with duckdb.connect(":memory:") as con:
        return con.execute(
            "SELECT trade_date, any_value(spot), any_value(vix) "
            "FROM read_parquet(?, hive_partitioning=false) GROUP BY trade_date ORDER BY trade_date",
            [files],
        ).fetchall()


def load_eod_days(parquet_dir: str | Path, start: date, end: date) -> list[EodDay]:
    files = _files(parquet_dir)
    if not files:
        return []
    with duckdb.connect(":memory:") as con:
        cursor = con.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM read_parquet(?, hive_partitioning=false) "
            "WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date",
            [files, start, end],
        )
        days: list[EodDay] = []
        while rows := cursor.fetchmany(20_000):
            for day, expiry, strike, opt, close, settle, volume, oi, spot, vix in rows:
                if not days or days[-1].day != day:
                    days.append(EodDay(day, spot, vix))
                days[-1].options.append(
                    EodOption(expiry, strike, opt, close, settle, volume, oi)
                )
    return days


async def fetch_eod_day(client: httpx.AsyncClient, day: date) -> EodDay | None:
    """One day from NSE, or None when the market was closed or the file is not out yet."""
    index_url, fo_url = _urls(day)
    index = await fetch_nse_file(client, index_url)
    if index is None:
        return None
    archive = await fetch_nse_file(client, fo_url)
    if archive is None:
        return None
    spot, vix = parse_index_file(index.decode("utf-8", errors="replace"))

    def _parse() -> list[EodOption]:
        with zipfile.ZipFile(io.BytesIO(archive)) as zf, zf.open(zf.namelist()[0]) as raw:
            return parse_fo_file(io.TextIOWrapper(raw, encoding="utf-8"), day, spot)

    options = await asyncio.to_thread(_parse)
    return EodDay(day, spot, vix, options) if options else None


class NseRefused(RuntimeError):
    """NSE turns this server away, as it does with many hosting companies. Asking again does not help."""


async def fetch_nse_file(client: httpx.AsyncClient, url: str) -> bytes | None:
    """A file from NSE's archive, or None when it does not exist (yet)."""
    for attempt in range(4):
        try:
            response = await client.get(url)
            if response.status_code == 404:
                return None
            if response.status_code == 200:
                return response.content
            if response.status_code in (401, 403):
                raise NseRefused("NSE does not answer this server.")
            problem = f"HTTP {response.status_code}"
        except httpx.TransportError as exc:
            problem = type(exc).__name__
        await asyncio.sleep(2.0**attempt)
    raise RuntimeError(f"NSE did not return {url.rsplit('/', 1)[1]} ({problem})")


def _missing_days(have: set[date], start: date, end: date) -> list[date]:
    """Days still to ask NSE for.

    Months are always fetched from their first day and saved whole, so a day without data that is
    older than a stored day of its month, or in a stored month before the latest one, was a holiday.
    """
    last_of_month: dict[tuple[int, int], date] = {}
    for day in sorted(have):
        last_of_month[(day.year, day.month)] = day
    latest = max(have, default=None)
    wanted: list[date] = []
    day = start.replace(day=1)
    while day <= end:
        stored = last_of_month.get((day.year, day.month))
        newest_month = latest is None or (day.year, day.month) == (latest.year, latest.month)
        if stored is None or (newest_month and day > stored):
            wanted.append(day)
        day += timedelta(days=1)
    return wanted


async def sync_eod_history(
    parquet_dir: str | Path,
    start: date,
    end: date,
    *,
    client: httpx.AsyncClient | None = None,
    status: EodSyncStatus | None = None,
    on_month_saved: Callable[[], Awaitable[None]] | None = None,
) -> int:
    """Download the days that are missing, a few at a time, saving after each month."""
    status = status if status is not None else EodSyncStatus()
    have = {row[0] for row in await asyncio.to_thread(load_index_closes, parquet_dir)}
    wanted = _missing_days(have, start, end)
    status.total_days, status.done_days, status.saved_days = len(wanted), 0, 0
    own = client is None
    http = client or httpx.AsyncClient(headers=_HEADERS, timeout=40.0, follow_redirects=True)
    try:
        batch: list[EodDay] = []
        for i in range(0, len(wanted), 3):
            chunk = wanted[i : i + 3]
            if batch and (batch[0].day.year, batch[0].day.month) != (chunk[0].year, chunk[0].month):
                await asyncio.to_thread(save_eod_days, parquet_dir, batch)
                status.saved_days += len(batch)
                batch = []
                if on_month_saved is not None:
                    await on_month_saved()
            got = await asyncio.gather(*(fetch_eod_day(http, day) for day in chunk))
            batch.extend(d for d in got if d is not None)
            status.done_days += len(chunk)
        if batch:
            await asyncio.to_thread(save_eod_days, parquet_dir, batch)
            status.saved_days += len(batch)
            if on_month_saved is not None:
                await on_month_saved()
    finally:
        if own:
            await http.aclose()
    return status.saved_days


class EodHistoryService:
    """Runs one download at a time and keeps the files backed up in Postgres."""

    def __init__(self, parquet_dir: str | Path, back_up: Callable[[], Awaitable[None]]) -> None:
        self.parquet_dir = parquet_dir
        self.status = EodSyncStatus()
        self._back_up = back_up
        self._task: asyncio.Task[None] | None = None

    def start(self, first_day: date, last_day: date) -> bool:
        """Begin a download in the background. False when one is already running."""
        if self._task is not None and not self._task.done():
            return False
        self.status = EodSyncStatus(running=True)
        self._task = asyncio.create_task(self._run(first_day, last_day))
        return True

    async def wait(self) -> None:
        if self._task is not None:
            await self._task

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self, first_day: date, last_day: date) -> None:
        try:
            saved = await sync_eod_history(
                self.parquet_dir,
                first_day,
                last_day,
                status=self.status,
                on_month_saved=self._back_up,
            )
            self.status.message = f"{saved} new day(s) saved" if saved else "Already up to date"
        except asyncio.CancelledError:
            self.status.message = "Stopped"
            raise
        except Exception as exc:  # noqa: BLE001 - shown to the user; finished months are kept
            logger.warning("NSE daily download stopped: %s", exc)
            self.status.message = f"Stopped early: {exc}"
        finally:
            self.status.running = False
