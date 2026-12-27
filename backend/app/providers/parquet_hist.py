"""ParquetHistoricalProvider: stateless :memory: DuckDB reader over Hive-partitioned Parquet.

It only ever returns prices the exchange recorded. What was not recorded is left out.
"""

from __future__ import annotations

import asyncio
import threading
from bisect import bisect_right
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

from app.core.calendar import (
    IST,
    MARKET_CLOSE_IST,
    ExpiryInfo,
    InstrumentSpec,
    future_contract_for,
    get_instrument_spec,
    has_expired,
    last_bar,
    time_to_expiry_years,
    to_ist,
)
from app.core.calendar import (
    get_expiries as calendar_get_expiries,
)
from app.core.contracts import parse_contract_id
from app.quant.mock_chain import MockChainData
from app.quant.option_rows import SideQuote, chain_quotes, forward_from_prices, option_row
from app.schemas.domain import IndexSymbol, LegQuoteSchema, OptionChainRowSchema, WsTickFrameSchema
from app.services.historical_ingestor import one_version, recorded_bars, recorded_days_sql


@dataclass(slots=True)
class _CachedDayBars:
    mtime_ns: int
    timestamps: list[datetime]
    spot_by_ts: dict[datetime, float]
    expiries_present: list[date]
    # expiry -> sorted list of (ts, strike, option_type, close, oi, iv)
    bars_by_exp_ts: dict[date, dict[datetime, list[tuple[float, str, float, int, float]]]]


class ParquetHistoricalProvider:
    """MarketDataProvider reading 1-minute historical bars from Hive-partitioned Parquet.

    Uses stateless `:memory:` DuckDB connections per partition load plus an in-memory
    LRU cache of decoded trading days so simulator stepping is sub-10ms.
    """

    def __init__(self, parquet_dir: str | Path, forward_fill_minutes: int = 15) -> None:
        self.parquet_dir = Path(parquet_dir)
        self.forward_fill_minutes = forward_fill_minutes
        self._day_cache: OrderedDict[tuple[str, date], _CachedDayBars] = OrderedDict()
        self._days_by_file: dict[Path, tuple[int, list[date]]] = {}
        self._loading = threading.Lock()  # two pages that want the same day wait for one load

    def _partition_path(self, symbol: str, d: date) -> Path:
        return (
            self.parquet_dir
            / f"symbol={symbol.upper()}"
            / f"year={d.year:04d}"
            / f"month={d.month:02d}"
            / "data.parquet"
        )

    def _load_day_cached(self, sym: str, bar_date: date) -> _CachedDayBars:
        with self._loading:
            return self._load_day(sym, bar_date)

    def _load_day(self, sym: str, bar_date: date) -> _CachedDayBars:
        part_path = self._partition_path(sym, bar_date)
        if not part_path.exists():
            raise FileNotFoundError(f"No Parquet partition for {sym} on {bar_date.isoformat()}")

        mtime_ns = part_path.stat().st_mtime_ns
        key = (sym, bar_date)
        cached = self._day_cache.get(key)
        if cached is not None and cached.mtime_ns == mtime_ns:
            self._day_cache.move_to_end(key)
            return cached

        session_open = datetime(bar_date.year, bar_date.month, bar_date.day, 9, 15, 0)
        session_last = last_bar(bar_date)
        with one_version(part_path) as part_path, duckdb.connect(":memory:") as con:
            con.execute("SET memory_limit='96MB'; SET threads=1;")
            rows = con.execute(
                f"""
                SELECT timestamp_ist, expiry, strike, option_type, close, oi, iv, spot_close
                FROM {recorded_bars(con, part_path, "timestamp_ist >= ? AND timestamp_ist <= ?")}
                ORDER BY timestamp_ist ASC
                """,
                [session_open, session_last],
            ).fetchall()

        spot_by_ts: dict[datetime, float] = {}
        bars_by_exp_ts: dict[date, dict[datetime, list[tuple[float, str, float, int, float]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for ts, exp_d, k_raw, opt_type, close_px, oi_val, iv_raw, spot_c in rows:
            spot_by_ts[ts] = float(spot_c)
            bars_by_exp_ts[exp_d][ts].append(
                (float(k_raw), str(opt_type), float(close_px), int(oi_val), float(iv_raw))
            )

        day_obj = _CachedDayBars(
            mtime_ns=mtime_ns,
            timestamps=sorted(spot_by_ts),
            spot_by_ts=spot_by_ts,
            expiries_present=sorted(d for d in bars_by_exp_ts if d >= bar_date),
            bars_by_exp_ts=dict(bars_by_exp_ts),
        )
        self._day_cache[key] = day_obj
        self._day_cache.move_to_end(key)
        while len(self._day_cache) > 8:
            self._day_cache.popitem(last=False)
        return day_obj

    def _files(self, symbol: str) -> list[Path]:
        return sorted((self.parquet_dir / f"symbol={symbol.upper()}").rglob("data.parquet"))

    def _recorded_days(self, path: Path) -> list[date]:
        """Days with recorded prices in one monthly file, read again only when the file changes."""
        mtime_ns = path.stat().st_mtime_ns
        cached = self._days_by_file.get(path)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        with one_version(path) as pinned, duckdb.connect(":memory:") as con:
            con.execute("SET memory_limit='96MB'; SET threads=1;")
            days = sorted(row[0] for row in con.execute(recorded_days_sql(con, pinned)).fetchall())
        self._days_by_file[path] = (mtime_ns, days)
        return days

    def get_available_dates(self, symbol: str) -> list[date]:
        """Trading days that hold prices recorded by the exchange."""
        return sorted({d for path in self._files(symbol) for d in self._recorded_days(path)})

    def latest_date(self, symbol: str) -> date | None:
        """The newest recorded day. Reads only the newest file, however long the history is."""
        return next((days[-1] for path in reversed(self._files(symbol)) if (days := self._recorded_days(path))), None)

    def index_close(self, symbol: str, d: date) -> float | None:
        """Settlement level: exchanges average the last half hour, so the recorded minutes are too."""
        try:
            day = self._load_day_cached(symbol.upper(), d)
        except FileNotFoundError:
            return None
        # Options trade on after the shares stop, with the index standing still.
        end = datetime.combine(d, MARKET_CLOSE_IST)
        closing = [px for ts, px in day.spot_by_ts.items() if end - timedelta(minutes=30) <= ts < end and px > 0]
        return round(sum(closing) / len(closing), 2) if closing else None

    def has_data_for_date(self, symbol: str, d: date) -> bool:
        part_path = self._partition_path(symbol, d)
        if not part_path.exists():
            return False
        return d in self._recorded_days(part_path)

    async def get_instrument_spec(
        self, symbol: str, as_of: datetime | date | None = None
    ) -> InstrumentSpec:
        return get_instrument_spec(symbol, as_of)

    async def get_expiries(
        self, symbol: str, as_of: datetime | None = None, count: int = 8
    ) -> list[ExpiryInfo]:
        now_ist = to_ist(as_of) if as_of is not None else datetime.now(IST)
        today = now_ist.date()
        part_path = self._partition_path(symbol, today)
        cal_expiries = calendar_get_expiries(symbol, now_ist, count=count)
        if not part_path.exists():
            return cal_expiries

        day_bars = await asyncio.to_thread(self._load_day_cached, symbol.upper(), today)
        exp_rows = [d for d in day_bars.expiries_present if not has_expired(d, now_ist)]
        if not exp_rows:
            return cal_expiries

        cal_by_date = {e.expiry_date: e for e in cal_expiries}
        merged: list[ExpiryInfo] = []
        seen: set[date] = set()
        for exp_d in exp_rows:
            seen.add(exp_d)
            if exp_d in cal_by_date:
                merged.append(cal_by_date[exp_d])
            else:
                spec = get_instrument_spec(symbol, exp_d)
                dte = max((exp_d - today).days, 0)
                merged.append(
                    ExpiryInfo(
                        expiry_date=exp_d,
                        label=f"{exp_d.strftime('%d %b %y')} (H)",
                        is_weekly=spec.has_weekly,
                        is_monthly=not spec.has_weekly,
                        dte=dte,
                        lot_size=spec.lot_size,
                    )
                )
        for e in cal_expiries:
            if e.expiry_date not in seen and len(merged) < count:
                merged.append(e)
        return sorted(merged, key=lambda e: e.expiry_date)[:count]

    async def get_option_chain(
        self, symbol: str, expiry: date | None = None, as_of: datetime | None = None
    ) -> tuple[MockChainData, list[ExpiryInfo]]:
        sym = symbol.upper()
        now_ist = to_ist(as_of) if as_of is not None else datetime.now(IST)
        bar_date = now_ist.date()
        part_path = self._partition_path(sym, bar_date)
        if not part_path.exists():
            raise FileNotFoundError(f"No Parquet partition for {sym} on {bar_date.isoformat()}")

        expiries = await self.get_expiries(sym, as_of=now_ist)
        if not expiries:
            raise ValueError(f"No active expiries found for {sym} on {bar_date.isoformat()}")
        if expiry is not None and has_expired(expiry, now_ist):
            expiry = None  # the clock has moved past it: continue with the nearest live expiry
        # Keep the moment inside the trading session
        session_open = datetime(bar_date.year, bar_date.month, bar_date.day, 9, 15, 0)
        session_last = last_bar(bar_date)
        bar_naive = now_ist.replace(second=0, microsecond=0, tzinfo=None)
        bar_naive = max(session_open, min(session_last, bar_naive))
        ff_start = max(session_open, bar_naive - timedelta(minutes=self.forward_fill_minutes))

        day_bars = await asyncio.to_thread(self._load_day_cached, sym, bar_date)
        idx = bisect_right(day_bars.timestamps, bar_naive) - 1
        if idx < 0:
            raise FileNotFoundError(f"No Parquet bars for {sym} on {bar_date.isoformat()}")

        spot_val = day_bars.spot_by_ts[day_bars.timestamps[idx]]
        # An expiry picked by the user stays picked, even if nothing was recorded for it.
        recorded = [d for d in day_bars.expiries_present if not has_expired(d, now_ist)]
        chosen_expiry = expiry or (recorded or [expiries[0].expiry_date])[0]
        exp_ts_map = day_bars.bars_by_exp_ts.get(chosen_expiry, {})

        latest_by_key: dict[tuple[float, str], tuple[float, int, float]] = {}
        for ts_key in sorted(exp_ts_map.keys()):
            if ts_key > bar_naive:
                break
            if ts_key < ff_start:
                continue
            for k_f, opt_type, close_px, oi_val, iv_raw in exp_ts_map[ts_key]:
                latest_by_key[(k_f, opt_type)] = (close_px, oi_val, iv_raw)

        if not latest_by_key:
            # Sparse session fallback: use latest print in the same trading session up to bar_naive
            for ts_key in sorted(exp_ts_map.keys()):
                if ts_key > bar_naive:
                    break
                for k_f, opt_type, close_px, oi_val, iv_raw in exp_ts_map[ts_key]:
                    latest_by_key[(k_f, opt_type)] = (close_px, oi_val, iv_raw)

        spec = get_instrument_spec(sym, chosen_expiry)
        t_years = time_to_expiry_years(now_ist, chosen_expiry)

        first_oi: dict[tuple[float, str], int] = {}
        for ts_key in sorted(exp_ts_map):
            if ts_key > bar_naive:
                break
            for k_f, opt_type, _, oi_val, _ in exp_ts_map[ts_key]:
                first_oi.setdefault((k_f, opt_type), oi_val)

        def quotes_of(side: str) -> dict[float, SideQuote]:
            return {
                k: SideQuote(ltp=px, iv=iv, oi=oi, oi_change=oi - first_oi.get((k, opt), oi))
                for (k, opt), (px, oi, iv) in latest_by_key.items()
                if opt == side and px > 0
            }

        calls, puts = quotes_of("CE"), quotes_of("PE")
        synthetic = forward_from_prices(
            {k: q.ltp for k, q in calls.items()}, {k: q.ltp for k, q in puts.items()}
        )
        strikes = sorted(calls.keys() | puts.keys())
        atm_strike = synthetic[1] if synthetic else min(strikes, key=lambda k: abs(k - spot_val), default=0.0)
        forward = synthetic[0] if synthetic else spot_val

        return (
            MockChainData(
                symbol=sym,
                exchange=spec.exchange,
                expiry=chosen_expiry,
                as_of=now_ist,
                spot=round(spot_val, 2),
                # Neither futures nor India VIX is recorded minute by minute.
                futures_price=0.0,
                forward_price=round(synthetic[0], 2) if synthetic else 0.0,
                india_vix=0.0,
                atm_strike=atm_strike,
                lot_size=spec.lot_size,
                strike_step=spec.strike_step,
                futures_contract_id=future_contract_for(sym, chosen_expiry),
                rows=[
                    option_row(spec, sym, chosen_expiry, k, calls.get(k), puts.get(k), forward, t_years)
                    for k in strikes
                ],
                day_open=round(day_bars.spot_by_ts[day_bars.timestamps[0]], 2),
            ),
            expiries,
        )

    async def get_contract_quotes(
        self,
        contract_ids: list[str],
        as_of: datetime | None = None,
        preloaded_chain: MockChainData | None = None,
    ) -> dict[str, LegQuoteSchema]:
        """The recorded price of each contract. One without a price is left out of the answer."""
        now_ist = to_ist(as_of) if as_of is not None else datetime.now(IST)
        grouped: dict[tuple[str, date], list[str]] = defaultdict(list)
        for cid in contract_ids:
            parsed = parse_contract_id(cid)
            if parsed.kind in ("CE", "PE") and parsed.expiry is not None:
                grouped[(parsed.symbol, parsed.expiry)].append(cid)

        quotes: dict[str, LegQuoteSchema] = {}
        for (sym, exp_date), cids in grouped.items():
            chain = preloaded_chain
            if chain is None or chain.symbol != sym or chain.expiry != exp_date:
                try:
                    chain, _ = await self.get_option_chain(sym, expiry=exp_date, as_of=now_ist)
                except FileNotFoundError:
                    continue
            if chain.expiry == exp_date:
                quotes |= chain_quotes(chain, cids, now_ist)
        return quotes

    async def build_tick_frame(
        self,
        symbol: IndexSymbol,
        chain_expiry: date | None,
        active_contracts: list[str],
        as_of: datetime | None = None,
    ) -> WsTickFrameSchema:
        now_ist = to_ist(as_of) if as_of is not None else datetime.now(IST)
        chain, _ = await self.get_option_chain(symbol, expiry=chain_expiry, as_of=now_ist)
        leg_quotes = (
            await self.get_contract_quotes(active_contracts, as_of=now_ist)
            if active_contracts
            else {}
        )
        return WsTickFrameSchema(
            type="tick",
            symbol=symbol,
            chain_expiry=chain.expiry,
            as_of=chain.as_of,
            spot=chain.spot,
            futures_price=chain.futures_price,
            forward_price=chain.forward_price,
            india_vix=chain.india_vix,
            atm_strike=chain.atm_strike,
            chain_deltas=[
                OptionChainRowSchema.model_validate(r, from_attributes=True)
                for r in chain.rows
            ],
            leg_quotes=leg_quotes,
        )
