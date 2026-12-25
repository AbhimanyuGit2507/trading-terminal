"""Recent NIFTY historical Parquet auto-cache (Dhan /charts/rollingoption -> Yahoo Finance 1m NIFTY spot + Black-76)."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from app.core.calendar import (
    IST,
    get_expiries,
    get_instrument_spec,
    is_trading_day,
    round_to_tick,
    time_to_expiry_years,
    to_ist,
)
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.quant.black76 import greeks_black76_vectorized
from app.quant.mock_chain import DEFAULT_VIX, svi_skew_iv
from app.services.historical_ingestor import (
    DhanRollingOptionIngestor,
    HistoricalOptionBar,
    write_parquet_partitions,
)

logger = logging.getLogger(__name__)

_YAHOO_NIFTY_1M_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI?range=7d&interval=1m"
)
_YAHOO_VIX_1D_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/%5EINDIAVIX?range=1mo&interval=1d"
)


def latest_trading_day(ref_date: date | None = None) -> date:
    d = ref_date or datetime.now(IST).date()
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def _build_and_write_yahoo_bars_sync(
    parquet_dir: str | Path,
    payload: dict[str, Any],
    vix_by_date: dict[date, float],
    strikes_each_side: int = 12,
) -> int:
    """Estimate option prices from the real 1-minute index level with Black-76.

    Used only until recorded Dhan prices exist. Bars are stored with source="model" so every
    screen can say so, and OI/volume stay 0 because nobody knows them.
    """
    result = (payload.get("chart", {}).get("result") or [None])[0]
    if not result:
        return 0

    timestamps = result.get("timestamp") or []
    quote = (result.get("indicators", {}).get("quote") or [{}])[0]
    closes = quote.get("close") or []

    bars: list[HistoricalOptionBar] = []
    expiry_cache: dict[date, date] = {}
    last_good_spot: float | None = None
    offsets = np.arange(-strikes_each_side, strikes_each_side + 1, dtype=np.float64)

    for idx, ts_raw in enumerate(timestamps):
        c_raw = closes[idx] if idx < len(closes) else None
        if c_raw is None:
            if last_good_spot is None:
                continue
            spot = last_good_spot
        else:
            spot = round(float(c_raw), 2)
            last_good_spot = spot

        dt_ist = to_ist(datetime.fromtimestamp(int(ts_raw), tz=IST)).replace(
            second=0, microsecond=0
        )
        t_wall = dt_ist.time()
        if t_wall < time(9, 15) or t_wall > time(15, 29):
            continue

        bar_day = dt_ist.date()
        if bar_day not in expiry_cache:
            exps = get_expiries("NIFTY", dt_ist, count=2)
            expiry_cache[bar_day] = exps[0].expiry_date

        expiry = expiry_cache[bar_day]
        spec = get_instrument_spec("NIFTY", expiry)
        t_years = max(time_to_expiry_years(dt_ist, expiry), 1.0 / (365.0 * 24.0))
        fut = round(spot * math.exp(0.065 * t_years), 2)

        vix = vix_by_date.get(bar_day, DEFAULT_VIX) if vix_by_date else DEFAULT_VIX
        atm_iv = max(vix / 100.0, 0.08)
        atm_k = float(round(spot / spec.strike_step) * spec.strike_step)
        bar_naive = dt_ist.replace(tzinfo=None)

        strikes_arr = atm_k + offsets * spec.strike_step
        ivs_arr = svi_skew_iv(strikes_arr, fut, atm_iv, t_years)
        ce_res = greeks_black76_vectorized(fut, strikes_arr, t_years, ivs_arr, True, r=0.0)
        pe_res = greeks_black76_vectorized(fut, strikes_arr, t_years, ivs_arr, False, r=0.0)
        ce_prices = ce_res["price"]
        pe_prices = pe_res["price"]

        for i in range(len(strikes_arr)):
            strike = float(strikes_arr[i])
            iv_val = round(float(ivs_arr[i]), 4)
            ce_px = round_to_tick(max(spec.tick_size, float(ce_prices[i])), spec.tick_size)
            pe_px = round_to_tick(max(spec.tick_size, float(pe_prices[i])), spec.tick_size)

            bars.append(
                HistoricalOptionBar(
                    timestamp_ist=bar_naive,
                    symbol="NIFTY",
                    expiry=expiry,
                    strike=strike,
                    option_type="CE",
                    open=ce_px,
                    high=ce_px,
                    low=ce_px,
                    close=ce_px,
                    volume=0,
                    oi=0,
                    iv=iv_val,
                    spot_close=spot,
                    futures_close=fut,
                    source="model",
                )
            )
            bars.append(
                HistoricalOptionBar(
                    timestamp_ist=bar_naive,
                    symbol="NIFTY",
                    expiry=expiry,
                    strike=strike,
                    option_type="PE",
                    open=pe_px,
                    high=pe_px,
                    low=pe_px,
                    close=pe_px,
                    volume=0,
                    oi=0,
                    iv=iv_val,
                    spot_close=spot,
                    futures_close=fut,
                    source="model",
                )
            )

    if not bars:
        return 0
    write_parquet_partitions(parquet_dir, bars)
    return len(bars)


async def _fetch_yahoo_nifty_payload() -> tuple[dict[str, Any], dict[date, float]]:
    headers = {"User-Agent": "Mozilla/5.0"}
    async with httpx.AsyncClient(timeout=15.0, headers=headers) as client:
        resp = await client.get(_YAHOO_NIFTY_1M_URL)
        resp.raise_for_status()
        payload = resp.json()

        vix_by_date: dict[date, float] = {}
        try:
            v_resp = await client.get(_YAHOO_VIX_1D_URL)
            if v_resp.status_code < 400:
                v_res = v_resp.json()["chart"]["result"][0]
                v_ts = v_res.get("timestamp") or []
                v_closes = (v_res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
                for ts_raw, vc in zip(v_ts, v_closes, strict=False):
                    if vc is not None and float(vc) > 0:
                        vd = datetime.fromtimestamp(int(ts_raw), tz=IST).date()
                        vix_by_date[vd] = float(vc)
        except httpx.HTTPError:
            pass
    return payload, vix_by_date


async def ensure_recent_nifty_parquet(
    parquet_dir: str | Path,
    client_id: str = "",
    access_token: str = "",
    days: int = 10,
    force_dhan_sync: bool = False,
) -> int:
    """Keep recent NIFTY 1m Parquet partitions present locally without blocking the event loop."""
    provider = ParquetHistoricalProvider(parquet_dir)
    avail = await asyncio.to_thread(provider.get_available_dates, "NIFTY")
    target_end = latest_trading_day()
    recent_from = target_end - timedelta(days=3)
    has_recent = bool(avail) and avail[-1] >= recent_from
    has_recorded = has_recent and bool(
        await asyncio.to_thread(provider.recorded_dates, "NIFTY", recent_from)
    )

    if client_id and access_token and (force_dhan_sync or not has_recorded):
        try:
            start_d = target_end - timedelta(days=days)
            ingestor = DhanRollingOptionIngestor(
                client_id=client_id,
                access_token=access_token,
                parquet_dir=parquet_dir,
            )
            stats = await ingestor.ingest_symbol(
                symbol="NIFTY",
                from_date=start_d,
                to_date=target_end,
                strikes_each_side=10,
                expiry_flag="ALL",
            )
            logger.info(
                "Synced recent NIFTY history from DhanHQ: bars=%d files=%d",
                stats.bars_written,
                stats.files_written,
            )
            if stats.bars_written > 0:
                return stats.bars_written
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            logger.warning("Dhan recent NIFTY sync failed (%s); checking local cache", exc)

    if has_recent:
        return 0

    try:
        payload, vix_by_date = await _fetch_yahoo_nifty_payload()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.warning("Unable to fetch recent NIFTY 1m baseline (%s)", exc)
        return 0

    written = await asyncio.to_thread(
        _build_and_write_yahoo_bars_sync, parquet_dir, payload, vix_by_date
    )
    if written > 0:
        logger.info("Cached %d modelled 1m NIFTY option bars (real index level) to Parquet", written)
    return written
