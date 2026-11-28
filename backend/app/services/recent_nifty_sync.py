"""Recent NIFTY historical Parquet auto-cache (Dhan /charts/rollingoption -> Yahoo Finance 1m NIFTY spot + Black-76)."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx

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
from app.quant.black76 import greeks_black76_scalar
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


async def _fetch_yahoo_nifty_bars(
    strikes_each_side: int = 12,
) -> list[HistoricalOptionBar]:
    """Fetch real 1-minute NIFTY 50 spot candles & deterministic Black-76 option grid."""
    headers = {"User-Agent": "Mozilla/5.0"}
    async with httpx.AsyncClient(timeout=15.0, headers=headers) as client:
        resp = await client.get(_YAHOO_NIFTY_1M_URL)
        resp.raise_for_status()
        payload = resp.json()

        vix_by_date: dict[date, float] = {}
        with_vix_ok = False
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
                with_vix_ok = bool(vix_by_date)
        except httpx.HTTPError:
            pass

    result = (payload.get("chart", {}).get("result") or [None])[0]
    if not result:
        return []

    timestamps = result.get("timestamp") or []
    quote = (result.get("indicators", {}).get("quote") or [{}])[0]
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    bars: list[HistoricalOptionBar] = []
    spec_cache: dict[date, object] = {}
    expiry_cache: dict[date, date] = {}
    last_good_spot: float | None = None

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
            spec_cache[bar_day] = get_instrument_spec("NIFTY", exps[0].expiry_date)

        expiry = expiry_cache[bar_day]
        spec = get_instrument_spec("NIFTY", expiry)
        t_years = max(time_to_expiry_years(dt_ist, expiry), 1.0 / (365.0 * 24.0))
        fut = round(spot * math.exp(0.065 * t_years), 2)

        vix = vix_by_date.get(bar_day, DEFAULT_VIX) if with_vix_ok else DEFAULT_VIX
        atm_iv = max(vix / 100.0, 0.08)
        atm_k = float(round(spot / spec.strike_step) * spec.strike_step)
        vol_base = int(volumes[idx] or 0) if idx < len(volumes) else 0
        bar_naive = dt_ist.replace(tzinfo=None)

        for off in range(-strikes_each_side, strikes_each_side + 1):
            strike = atm_k + off * spec.strike_step
            iv = svi_skew_iv(strike, fut, t_years, atm_iv)
            dist = abs(off)
            for opt_type in ("CE", "PE"):
                g = greeks_black76_scalar(fut, strike, t_years, iv, opt_type, r=0.0)
                px = round_to_tick(max(spec.tick_size, g.price), spec.tick_size)
                # Deterministic moneyness-weighted OI concentration near ATM/Round strikes
                oi_weight = math.exp(-0.08 * (dist**1.35))
                if int(strike) % 500 == 0:
                    oi_weight *= 1.45
                oi_val = round(1_250_000 * oi_weight)
                vol_val = max(100, round((vol_base or 25_000) * oi_weight * 0.25))
                bars.append(
                    HistoricalOptionBar(
                        timestamp_ist=bar_naive,
                        symbol="NIFTY",
                        expiry=expiry,
                        strike=strike,
                        option_type=opt_type,
                        open=px,
                        high=px,
                        low=px,
                        close=px,
                        volume=vol_val,
                        oi=oi_val,
                        iv=round(iv, 4),
                        spot_close=spot,
                        futures_close=fut,
                    )
                )

    return bars


async def ensure_recent_nifty_parquet(
    parquet_dir: str | Path,
    client_id: str = "",
    access_token: str = "",
    days: int = 10,
    force_dhan_sync: bool = False,
) -> int:
    """Keep recent NIFTY 1m Parquet partitions present locally.

    - Uses DhanHQ `/charts/rollingoption` when live credentials are configured.
    - Falls back to real Yahoo Finance 1m NIFTY 50 Spot + Black-76 baseline when
      offline so recent NIFTY dates stay immediately usable without dummy generators.
    """
    provider = ParquetHistoricalProvider(parquet_dir)
    avail = provider.get_available_dates("NIFTY")
    target_end = latest_trading_day()
    has_recent = bool(avail) and avail[-1] >= (target_end - timedelta(days=3))

    if client_id and access_token and (force_dhan_sync or not has_recent):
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
                strikes_each_side=12,
                expiry_flag="WEEK",
            )
            logger.info(
                "Synced recent NIFTY history from DhanHQ: bars=%d files=%d",
                stats.bars_written,
                stats.files_written,
            )
            return stats.bars_written
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            logger.warning("Dhan recent NIFTY sync failed (%s); checking local cache", exc)

    if has_recent:
        return 0

    try:
        bars = await _fetch_yahoo_nifty_bars()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.warning("Unable to fetch recent NIFTY 1m baseline (%s)", exc)
        return 0

    if not bars:
        return 0

    await asyncio.to_thread(write_parquet_partitions, parquet_dir, bars)
    logger.info("Cached %d recent real-spot 1m NIFTY option bars to Parquet", len(bars))
    return len(bars)

