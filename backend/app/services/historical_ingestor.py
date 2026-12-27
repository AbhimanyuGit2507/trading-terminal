"""DhanHQ v2 /charts/rollingoption historical ingestion & Hive-partitioned Parquet writer."""

from __future__ import annotations

import asyncio
import csv
import logging
import math
import os
import tempfile
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import duckdb
import httpx

from app.core.calendar import (
    IST,
    get_expiries,
    get_instrument_spec,
    is_trading_day,
    time_to_expiry_years,
    to_ist,
)
from app.core.contracts import is_index
from app.core.network import create_dhan_httpx_client
from app.core.stocks import find_stock
from app.quant.black76 import greeks_black76_scalar, implied_volatility_black76

logger = logging.getLogger(__name__)

DHAN_ROLLING_OPTION_URL = "https://api.dhan.co/v2/charts/rollingoption"

DHAN_INDEX_SECURITY_IDS: dict[str, str] = {
    "NIFTY": "13",
    "BANKNIFTY": "25",
    "FINNIFTY": "27",
    "SENSEX": "51",
}


@dataclass(frozen=True, slots=True)
class HistoricalOptionBar:
    timestamp_ist: datetime  # naive IST wall-clock YYYY-MM-DD HH:MM:00
    symbol: str
    expiry: date
    strike: float
    option_type: Literal["CE", "PE"]
    open: float
    high: float
    low: float
    close: float
    volume: int
    oi: int
    iv: float  # annualized decimal e.g. 0.145
    spot_close: float
    futures_close: float
    # "dhan": recorded by the exchange. "model" marks old calculated bars, which are never used.
    source: Literal["dhan", "model"] = "dhan"


@dataclass(frozen=True, slots=True)
class IngestionStats:
    symbol: str
    bars_written: int
    files_written: int
    iv_backfilled: int
    requests_made: int
    skipped_windows: int = 0


class DhanRollingInputError(RuntimeError):
    """Raised on HTTP 400 / DH-905 parameter or date-range rejection from DhanHQ."""


def chunk_date_windows(
    from_date: date, to_date: date, max_days: int = 30
) -> list[tuple[date, date]]:
    if to_date < from_date:
        return []
    windows: list[tuple[date, date]] = []
    cur = from_date
    while cur <= to_date:
        end = min(to_date, cur + timedelta(days=max_days - 1))
        windows.append((cur, end))
        cur = end + timedelta(days=1)
    return windows


_PARTITION_WRITE_LOCK = threading.Lock()


@contextmanager
def one_version(path: Path) -> Iterator[Path]:
    """The file as it is now, also if a download replaces it meanwhile.

    DuckDB opens a file more than once, so a replacement half way would mix two versions.
    """
    pinned = path.with_name(f"{path.name}.{uuid.uuid4().hex}.reading")
    os.link(path, pinned)
    try:
        yield pinned
    finally:
        pinned.unlink(missing_ok=True)


def with_source_column(con: duckdb.DuckDBPyConnection, path: Path) -> str:
    """FROM clause for a partition that always has a `source` column (NULL in older files)."""
    reader = "read_parquet('{}', hive_partitioning=false)".format(str(path).replace("'", "''"))
    columns = {row[0] for row in con.execute(f"DESCRIBE SELECT * FROM {reader}").fetchall()}
    if "source" in columns:
        return reader
    return f"(SELECT *, NULL::VARCHAR AS source FROM {reader})"


def source_sql() -> str:
    """Older files carried no label. Calculated days there have open=high=low=close on every bar."""
    return (
        "COALESCE(source, CASE WHEN bool_and(open = high AND high = low AND low = close) "
        "OVER (PARTITION BY expiry, CAST(timestamp_ist AS DATE)) THEN 'model' ELSE 'dhan' END)"
    )


def recorded_bars(con: duckdb.DuckDBPyConnection, path: Path, where: str = "TRUE") -> str:
    """FROM clause with only the bars the exchange recorded. `where` must cover whole days."""
    return (
        f"(SELECT * FROM (SELECT * REPLACE ({source_sql()} AS source) "
        f"FROM (SELECT * FROM {with_source_column(con, path)} WHERE {where})) WHERE source = 'dhan')"
    )


def recorded_days_sql(con: duckdb.DuckDBPyConnection, path: Path) -> str:
    return f"""
        SELECT DISTINCT day FROM (
            SELECT CAST(timestamp_ist AS DATE) AS day, expiry
            FROM {with_source_column(con, path)}
            GROUP BY ALL
            HAVING bool_or(COALESCE(source = 'dhan', FALSE))
                OR bool_or(source IS NULL AND NOT (open = high AND high = low AND low = close))
        )
    """


def drop_estimated_bars(parquet_dir: str | Path) -> list[Path]:
    """Delete the calculated prices that older versions stored. Returns the files changed or removed."""
    changed: list[Path] = []
    for path in sorted(Path(parquet_dir).glob("symbol=*/year=*/month=*/data.parquet")):
        with _PARTITION_WRITE_LOCK, duckdb.connect(":memory:") as con:
            con.execute("SET memory_limit='192MB'; SET threads=2;")
            bars = with_source_column(con, path)
            total, estimated = con.execute(
                f"SELECT count(*), count(*) FILTER (WHERE source = 'model') FROM {bars}"
            ).fetchone() or (0, 0)
            if not estimated:
                continue
            if estimated == total:
                path.unlink()
            else:
                tmp = path.with_name("data.cleaning")
                con.execute(
                    f"COPY (SELECT * FROM {bars} WHERE source IS DISTINCT FROM 'model' "
                    "ORDER BY timestamp_ist, expiry, strike, option_type) "
                    f"TO '{str(tmp).replace("'", "''")}' (FORMAT PARQUET, COMPRESSION ZSTD)"
                )
                tmp.replace(path)
            changed.append(path)
    return changed


def write_parquet_partitions(
    parquet_dir: str | Path,
    bars: list[HistoricalOptionBar],
) -> int:
    """Write/merge HistoricalOptionBar rows into Hive-partitioned Parquet via stateless DuckDB."""
    if not bars:
        return 0

    base_dir = Path(parquet_dir)
    grouped: dict[tuple[str, int, int], list[HistoricalOptionBar]] = defaultdict(list)
    for b in bars:
        grouped[(b.symbol.upper(), b.timestamp_ist.year, b.timestamp_ist.month)].append(b)

    files_written = 0
    with _PARTITION_WRITE_LOCK:
        for (sym, year, month), partition_bars in grouped.items():
            part_dir = base_dir / f"symbol={sym}" / f"year={year:04d}" / f"month={month:02d}"
            part_dir.mkdir(parents=True, exist_ok=True)
            out_path = part_dir / "data.parquet"
            uid = uuid.uuid4().hex[:8]
            tmp_path = part_dir / f".tmp_{os.getpid()}_{uid}.parquet_writing"

            tmp_csv = Path(tempfile.gettempdir()) / f".tradefastly_bars_{os.getpid()}_{uid}.csv"
            try:
                with tmp_csv.open("w", newline="", encoding="utf-8") as fh:
                    writer = csv.writer(fh)
                    writer.writerows(
                        (
                            b.timestamp_ist.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S"),
                            b.symbol.upper(),
                            b.expiry.isoformat(),
                            float(b.strike),
                            b.option_type,
                            float(b.open),
                            float(b.high),
                            float(b.low),
                            float(b.close),
                            int(b.volume),
                            int(b.oi),
                            float(b.iv),
                            float(b.spot_close),
                            float(b.futures_close),
                            b.source,
                        )
                        for b in partition_bars
                    )

                csv_sql = str(tmp_csv).replace("'", "''")
                with duckdb.connect(":memory:") as con:
                    con.execute("SET memory_limit='192MB'; SET threads=2;")
                    con.execute(
                        """
                        CREATE TABLE incoming (
                            timestamp_ist TIMESTAMP,
                            symbol VARCHAR,
                            expiry DATE,
                            strike DOUBLE,
                            option_type VARCHAR,
                            open DOUBLE,
                            high DOUBLE,
                            low DOUBLE,
                            close DOUBLE,
                            volume BIGINT,
                            oi BIGINT,
                            iv DOUBLE,
                            spot_close DOUBLE,
                            futures_close DOUBLE,
                            source VARCHAR
                        )
                        """
                    )
                    con.execute(f"COPY incoming FROM '{csv_sql}' (FORMAT CSV, HEADER FALSE)")

                    if out_path.exists():
                        # Recorded prices always beat calculated ones; otherwise the newest write wins.
                        con.execute(
                            f"""
                            CREATE TABLE merged AS
                            SELECT * FROM (
                                SELECT *, 1 AS _prio FROM incoming
                                UNION ALL BY NAME
                                SELECT * REPLACE ({source_sql()} AS source), 2 AS _prio
                                FROM {with_source_column(con, out_path)}
                            )
                            QUALIFY ROW_NUMBER() OVER (
                                PARTITION BY timestamp_ist, expiry, strike, option_type
                                ORDER BY (source = 'model')::INT, _prio
                            ) = 1
                            """
                        )
                        con.execute("ALTER TABLE merged DROP COLUMN _prio")
                        target_table = "merged"
                    else:
                        target_table = "incoming"

                    tmp_sql = str(tmp_path).replace("'", "''")
                    con.execute(
                        f"""
                        COPY (
                            SELECT * FROM {target_table}
                            ORDER BY timestamp_ist, expiry, strike, option_type
                        ) TO '{tmp_sql}' (FORMAT PARQUET, COMPRESSION ZSTD)
                        """
                    )
            finally:
                tmp_csv.unlink(missing_ok=True)
                if tmp_path.exists() and not out_path.exists():
                    pass

            os.replace(tmp_path, out_path)
            files_written += 1

    return files_written


def _parse_bar_timestamp(raw_ts: Any) -> datetime:
    if isinstance(raw_ts, (int, float)):
        # Dhan returns epoch seconds (or ms if > 1e11)
        sec = float(raw_ts) / 1000.0 if raw_ts > 1e11 else float(raw_ts)
        dt_utc = datetime.fromtimestamp(sec, tz=UTC)
        dt_ist = dt_utc.astimezone(IST)
        return dt_ist.replace(second=0, microsecond=0, tzinfo=None)
    if isinstance(raw_ts, str):
        parsed = datetime.fromisoformat(raw_ts)
        dt_ist = to_ist(parsed)
        return dt_ist.replace(second=0, microsecond=0, tzinfo=None)
    raise ValueError(f"Unsupported timestamp format: {raw_ts!r}")


def _normalise_iv(raw: Any) -> float:
    iv = float(raw or 0.0)
    return iv / 100.0 if iv > 1.5 else iv  # Dhan reports 14.2 for 14.2%


def _resolve_rolling_expiries(
    sym: str,
    records: list[dict[str, Any]],
    option_type: Literal["CE", "PE"],
    expiry_flag: Literal["WEEK", "MONTH"],
    expiry_code: int,
) -> dict[date, date]:
    """Map each trading day in the payload to the expiry its prices belong to."""
    by_day: dict[date, list[tuple[datetime, dict[str, Any]]]] = defaultdict(list)
    for rec in records:
        if not rec.get("expiry"):
            ts = _parse_bar_timestamp(rec["timestamp"])
            by_day[ts.date()].append((ts.replace(tzinfo=IST), rec))

    resolved: dict[date, date] = {}
    for day, rows in by_day.items():
        upcoming = get_expiries(sym, day, count=12)
        matching = [
            e.expiry_date for e in upcoming if expiry_flag == "WEEK" or e.is_monthly
        ] or [e.expiry_date for e in upcoming]
        expected = matching[min(expiry_code, len(matching)) - 1]

        # Price / IV pairs reveal time to expiry. Only override on a clear mismatch.
        samples = [
            (ts, rec, _normalise_iv(rec.get("iv")))
            for ts, rec in rows[:: max(1, len(rows) // 8)]
            if float(rec.get("close") or 0) > 1.0
            and float(rec.get("spot") or 0) > 0
            and float(rec.get("strike") or 0) > 0
            and _normalise_iv(rec.get("iv")) > 0.03
        ]

        def mismatch(expiry: date, picked: list[Any] = samples) -> float:
            total = 0.0
            for ts, rec, iv in picked:
                t = max(time_to_expiry_years(ts, expiry), 1e-5)
                fwd = float(rec["spot"]) * math.exp(0.065 * t)
                model = greeks_black76_scalar(
                    fwd, float(rec["strike"]), t, iv, option_type, r=0.0
                ).price
                total += abs(model - float(rec["close"])) / float(rec["close"])
            return total / len(picked)

        if len(samples) >= 3:
            expected_error = mismatch(expected)
            best = min(matching, key=mismatch)
            if best != expected and expected_error > 0.25 and mismatch(best) < expected_error / 3:
                logger.warning(
                    "%s %s code %d on %s: prices match expiry %s, not %s",
                    sym, expiry_flag, expiry_code, day, best, expected,
                )
                expected = best
        resolved[day] = expected
    return resolved


def parse_dhan_rolling_payload(
    symbol: str,
    payload: dict[str, Any],
    option_type: Literal["CE", "PE"],
    expiry_flag: Literal["WEEK", "MONTH"] = "WEEK",
    expiry_code: int = 1,
) -> tuple[list[HistoricalOptionBar], int]:
    """Normalize DhanHQ /charts/rollingoption payload into HistoricalOptionBar rows.

    Dhan does not return the expiry date, so it is worked out from the requested code
    (1 = near, 2 = next, 3 = far) and checked against the prices and IVs in the payload.
    """
    sym = symbol.upper()
    data = payload.get("data", payload)
    side_key = "ce" if option_type == "CE" else "pe"
    block = data.get(side_key, data)

    # Support both Dhan's parallel-array structure and list-of-dicts
    if isinstance(block, list):
        records = block
    elif isinstance(block, dict):
        timestamps = block.get("timestamp") or []
        n = len(timestamps)
        records = [
            {
                "timestamp": timestamps[i],
                "open": (block.get("open") or [0.0] * n)[i],
                "high": (block.get("high") or [0.0] * n)[i],
                "low": (block.get("low") or [0.0] * n)[i],
                "close": (block.get("close") or [0.0] * n)[i],
                "volume": (block.get("volume") or [0] * n)[i],
                "oi": (block.get("oi") or [0] * n)[i],
                "iv": (block.get("iv") or [0.0] * n)[i],
                "spot": (block.get("spot") or [0.0] * n)[i],
                "strike": (block.get("strike") or [0.0] * n)[i],
                "expiry": (block.get("expiry") or [None] * n)[i],
            }
            for i in range(n)
        ]
    else:
        return [], 0

    bars: list[HistoricalOptionBar] = []
    iv_backfilled = 0
    spec = get_instrument_spec(sym)
    expiry_by_day = _resolve_rolling_expiries(sym, records, option_type, expiry_flag, expiry_code)

    for rec in records:
        ts_naive = _parse_bar_timestamp(rec["timestamp"])
        ts_ist = ts_naive.replace(tzinfo=IST)
        spot_val = float(rec.get("spot") or 0.0)
        close_px = float(rec.get("close") or 0.0)
        strike_val = float(rec.get("strike") or 0.0)
        if strike_val <= 0.0 and not is_index(sym):
            continue  # a stock's strikes are uneven, so the missing one can't be worked out
        if strike_val <= 0.0 and spot_val > 0.0:
            strike_val = float(round(spot_val / spec.strike_step) * spec.strike_step)

        raw_exp = rec.get("expiry")
        if raw_exp:
            exp_date = date.fromisoformat(str(raw_exp)[:10])
        else:
            exp_date = expiry_by_day[ts_naive.date()]

        t_years = max(time_to_expiry_years(ts_ist, exp_date), 1.0 / (365.0 * 24.0))
        fut_close = float(rec.get("futures_close") or (spot_val * math.exp(0.065 * t_years)))

        iv_dec = _normalise_iv(rec.get("iv"))
        if iv_dec <= 0.0 and close_px > 0.0 and fut_close > 0.0 and strike_val > 0.0:
            iv_dec = implied_volatility_black76(
                market_price=close_px,
                forward=fut_close,
                strike=strike_val,
                t_years=t_years,
                option_type=option_type,
                r=0.0,
            )
            iv_backfilled += 1

        bars.append(
            HistoricalOptionBar(
                timestamp_ist=ts_naive,
                symbol=sym,
                expiry=exp_date,
                strike=strike_val,
                option_type=option_type,
                open=float(rec.get("open") or close_px),
                high=float(rec.get("high") or close_px),
                low=float(rec.get("low") or close_px),
                close=close_px,
                volume=int(rec.get("volume") or 0),
                oi=int(rec.get("oi") or 0),
                iv=round(max(iv_dec, 0.0), 6),
                spot_close=round(spot_val, 2),
                futures_close=round(fut_close, 2),
            )
        )

    return bars, iv_backfilled


class DhanRollingOptionIngestor:
    """Async rate-limited DhanHQ v2 /charts/rollingoption ingestor writing Hive Parquet."""

    def __init__(
        self,
        client_id: str,
        access_token: str,
        parquet_dir: str | Path,
        max_req_per_sec: float = 3.0,
        max_retries: int = 4,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.client_id = client_id
        self.access_token = access_token
        self.parquet_dir = Path(parquet_dir)
        self._min_interval = 1.0 / max(max_req_per_sec, 0.1)
        self._max_retries = max_retries
        self._external_client = http_client
        self._rate_lock = asyncio.Lock()
        self._last_req_ts = 0.0
        self._end_offset: int | None = None

    async def _throttle(self) -> None:
        async with self._rate_lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_req_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_req_ts = time.monotonic()

    async def _post_with_retry(
        self,
        client: httpx.AsyncClient,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "access-token": self.access_token,
            "client-id": self.client_id,
        }
        for attempt in range(self._max_retries):
            await self._throttle()
            try:
                resp = await client.post(DHAN_ROLLING_OPTION_URL, json=body, headers=headers)
                if resp.status_code in (401, 403):
                    raise RuntimeError(
                        f"DhanHQ auth/Data API rejected ({resp.status_code}): verify your daily token and Data API subscription."
                    )
                if resp.status_code == 429 or resp.status_code >= 500:
                    if attempt == self._max_retries - 1:
                        resp.raise_for_status()
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                if resp.status_code == 400:
                    raise DhanRollingInputError(
                        f"Dhan /v2/charts/rollingoption HTTP 400: {resp.text[:250]}"
                    )
                if resp.status_code > 400:
                    raise RuntimeError(
                        f"Dhan /v2/charts/rollingoption HTTP {resp.status_code}: {resp.text[:250]}"
                    )
                return resp.json()  # type: ignore[no-any-return]
            except httpx.HTTPError:
                if attempt == self._max_retries - 1:
                    raise
                await asyncio.sleep(0.5 * (2**attempt))
        return {}

    async def _fetch_series(
        self,
        client: httpx.AsyncClient,
        sym: str,
        exchange: str,
        flag: Literal["WEEK", "MONTH"],
        code: int,
        offset: int,
        side: Literal["CE", "PE"],
        start: date,
        end: date,
    ) -> tuple[list[HistoricalOptionBar], int, int]:
        """One contract series for [start, end]. Returns (bars, ivs filled in, requests made)."""
        # Dhan documents an exclusive end date, but older behaviour wanted from == to for one day.
        # Try the documented form first and remember whichever one returns data.
        offsets = [self._end_offset] if self._end_offset is not None else [1]
        if self._end_offset is None and start == end:
            offsets.append(0)
        last_error: DhanRollingInputError | None = None
        requests = 0
        stock = find_stock(sym)
        for end_offset in offsets:
            body = {
                "exchangeSegment": exchange,
                "interval": "1",
                "securityId": stock.security_id if stock else DHAN_INDEX_SECURITY_IDS[sym],
                "instrument": "OPTSTK" if stock else "OPTIDX",
                "expiryFlag": flag,
                "expiryCode": code,
                "strike": "ATM" if offset == 0 else f"ATM{offset:+d}",
                "drvOptionType": "CALL" if side == "CE" else "PUT",
                "requiredData": [
                    "open", "high", "low", "close", "volume", "oi", "iv", "spot", "strike",
                ],
                "fromDate": start.isoformat(),
                "toDate": (end + timedelta(days=end_offset)).isoformat(),
            }
            requests += 1
            try:
                payload = await self._post_with_retry(client, body)
            except DhanRollingInputError as exc:
                last_error = exc
                continue
            bars, filled = await asyncio.to_thread(
                parse_dhan_rolling_payload, sym, payload, side, flag, code
            )
            if bars:
                if start == end:
                    self._end_offset = end_offset
                return bars, filled, requests
            last_error = None
        if last_error is not None:
            raise last_error
        return [], 0, requests

    async def ingest_symbol(
        self,
        symbol: str,
        from_date: date,
        to_date: date,
        strikes_each_side: int = 10,
        expiry_flag: Literal["WEEK", "MONTH", "ALL"] = "WEEK",
        on_progress: Callable[[int, int, str, int, int, int], Awaitable[None]] | None = None,
        expiry_codes: tuple[int, ...] = (1, 2, 3),
    ) -> IngestionStats:
        """Download 1-minute bars for the near, next and far expiries into Parquet."""
        sym = symbol.upper()
        if sym not in DHAN_INDEX_SECURITY_IDS and find_stock(sym) is None:
            raise ValueError(f"Unsupported symbol for Dhan ingestion: {sym}")
        if not self.access_token or not self.client_id:
            raise RuntimeError(
                "DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN must be configured in .env before live ingestion."
            )

        eff_to = min(to_date, datetime.now(IST).date())
        eff_from = min(from_date, eff_to)
        exchange = get_instrument_spec(sym, eff_to).exchange

        # Nearest expiry first for every window, so the most used data lands first.
        plan: list[tuple[int, Literal["WEEK", "MONTH"], date, date]] = []
        for w_start, w_end in chunk_date_windows(eff_from, eff_to, max_days=30):
            weekly = get_instrument_spec(sym, w_start).has_weekly
            if not weekly:
                flags: list[Literal["WEEK", "MONTH"]] = ["MONTH"]
            elif expiry_flag == "ALL":
                flags = ["WEEK", "MONTH"]
            else:
                flags = [expiry_flag]
            plan += [(code, flag, w_start, w_end) for flag in flags for code in expiry_codes]
        plan.sort(key=lambda step: step[0])

        bars_written = files_written = iv_backfilled = requests_made = skipped = 0

        # Every save rewrites the whole month's file, so bars are saved in big batches, not day by day.
        pending: list[HistoricalOptionBar] = []

        async def _save(bars: list[HistoricalOptionBar]) -> None:
            nonlocal bars_written, files_written
            if bars:
                files_written += await asyncio.to_thread(
                    write_parquet_partitions, self.parquet_dir, bars
                )
                bars_written += len(bars)
                bars.clear()

        async def _fetch_range(
            client: httpx.AsyncClient,
            flag: Literal["WEEK", "MONTH"],
            code: int,
            start: date,
            end: date,
        ) -> None:
            nonlocal iv_backfilled, requests_made
            # Dhan serves ATM+-10 for the nearest index expiry and ATM+-3 for the others and for stocks.
            is_nearest = is_index(sym) and code == 1 and (
                flag == "WEEK" or not get_instrument_spec(sym, start).has_weekly
            )
            width = min(strikes_each_side, 10 if is_nearest else 3)
            for offset in sorted(range(-width, width + 1), key=abs):
                if abs(offset) > width:
                    break
                for side in ("CE", "PE"):
                    try:
                        bars, filled, reqs = await self._fetch_series(
                            client, sym, exchange, flag, code, offset, side, start, end  # type: ignore[arg-type]
                        )
                    except DhanRollingInputError:
                        if abs(offset) <= 3:
                            raise
                        width = 3  # wide strikes not offered for this contract
                        break
                    pending.extend(bars)
                    iv_backfilled += filled
                    requests_made += reqs
                if len(pending) > 60_000:  # keep memory flat on small servers
                    await _save(pending)

        async def _window_works(
            client: httpx.AsyncClient,
            flag: Literal["WEEK", "MONTH"],
            code: int,
            start: date,
            end: date,
        ) -> bool:
            """Dhan documents one day per call; use longer ranges only if it really returns them."""
            nonlocal requests_made
            try:
                bars, _, reqs = await self._fetch_series(
                    client, sym, exchange, flag, code, 0, "CE", start, end
                )
            except DhanRollingInputError:
                requests_made += 1
                return False
            requests_made += reqs
            return len({b.timestamp_ist.date() for b in bars}) > 1

        async def _run(client: httpx.AsyncClient) -> None:
            nonlocal skipped
            for step, (code, flag, w_start, w_end) in enumerate(plan, start=1):
                days = [
                    w_start + timedelta(days=i)
                    for i in range((w_end - w_start).days + 1)
                    if is_trading_day(w_start + timedelta(days=i))
                ]
                if len(days) > 1 and await _window_works(client, flag, code, w_start, w_end):
                    ranges = [(w_start, w_end)]
                else:
                    ranges = [(d, d) for d in days]
                for start, end in ranges:
                    try:
                        await _fetch_range(client, flag, code, start, end)
                    except DhanRollingInputError:
                        skipped += 1
                if on_progress is not None:
                    await _save(pending)
                    await on_progress(
                        step,
                        len(plan),
                        f"{flag} {code} {w_start.isoformat()}..{w_end.isoformat()}",
                        bars_written,
                        files_written,
                        skipped,
                    )

        try:
            if self._external_client is not None:
                await _run(self._external_client)
            else:
                async with create_dhan_httpx_client(timeout=30.0) as client:
                    await _run(client)
        finally:
            await _save(pending)

        return IngestionStats(
            symbol=sym,
            bars_written=bars_written,
            files_written=files_written,
            iv_backfilled=iv_backfilled,
            requests_made=requests_made,
            skipped_windows=skipped,
        )
