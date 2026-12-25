"""Derivatives & Technical Charts API endpoints (/api/v1/charts/*)."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import duckdb
import httpx
from fastapi import APIRouter, Depends

from app.api.deps import get_historical_provider, get_market_provider
from app.core.calendar import IST, get_instrument_spec, time_to_expiry_years, to_ist
from app.core.config import get_settings
from app.core.contracts import build_option_contract_id
from app.providers.base import MarketDataProvider
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.quant.black76 import greeks_black76_scalar
from app.quant.mock_chain import compute_chain_analytics
from app.schemas.domain import (
    IndexSymbol,
    IntradayMtmPoint,
    IntradayMtmRequest,
    IntradayMtmResponse,
    OiProfilePoint,
    OiProfileResponse,
    RollingStraddlePoint,
    RollingStraddleResponse,
)
from app.services.historical_ingestor import source_sql, with_source_column

router = APIRouter(prefix="/charts", tags=["charts"])


_MAX_LIVE_STRIKES = 8  # each strike costs two calls against Dhan's 5-per-second data limit


def _query_day(
    part_path: Path, columns: str, trade_date: date, min_expiry: date
) -> tuple[list[tuple[Any, ...]], str]:
    """One day's stored bars and whether they are recorded ("parquet") or only modelled."""
    if not part_path.exists():
        return [], "none"
    start = datetime.combine(trade_date, time.min)
    with duckdb.connect(":memory:") as con:
        con.execute("SET memory_limit='96MB'; SET threads=1;")
        source = with_source_column(con, part_path)
        rows = con.execute(
            f"""
            SELECT {columns}, {source_sql()} AS bar_source FROM (
                SELECT * FROM {source}
                WHERE timestamp_ist >= ? AND timestamp_ist < ? AND expiry >= ?
            )
            ORDER BY timestamp_ist, expiry
            """,
            [start, start + timedelta(days=1), min_expiry],
        ).fetchall()
    if not rows:
        return [], "none"
    return rows, "parquet" if any(r[-1] == "dhan" for r in rows) else "model"


def _straddle_point(
    ts: datetime, spot: float, strike: float, ce: float, pe: float, running: list[float], volume: int
) -> RollingStraddlePoint:
    straddle = round(ce + pe, 2)
    running[0] += straddle * max(1, volume)
    running[1] += max(1, volume)
    return RollingStraddlePoint(
        timestamp_ist=ts,
        spot=round(spot, 2),
        atm_strike=strike,
        ce_ltp=round(ce, 2),
        pe_ltp=round(pe, 2),
        straddle_premium=straddle,
        vwap=round(running[0] / running[1], 2),
    )


def _bars_by_epoch(payload: dict[str, Any]) -> dict[int, tuple[float, int]]:
    """Dhan returns parallel arrays; keep the close and volume of each complete minute."""
    closes = payload.get("close") or []
    volumes = payload.get("volume") or []
    out: dict[int, tuple[float, int]] = {}
    for i, ts in enumerate(payload.get("timestamp") or []):
        if i < len(closes) and closes[i]:
            out[int(float(ts))] = (float(closes[i]), int(volumes[i] or 0) if i < len(volumes) else 0)
    return out


async def _fetch_today_intraday_straddle(
    symbol: IndexSymbol,
    target_date: date,
    market_provider: MarketDataProvider,
) -> RollingStraddleResponse | None:
    """Today's straddle from Dhan, following the at-the-money strike minute by minute."""
    token_mgr = getattr(market_provider, "token_manager", None)
    scrip_master = getattr(market_provider, "scrip_master", None)
    if token_mgr is None or scrip_master is None or not token_mgr.has_live_credentials():
        return None
    try:
        from app.providers.dhan_ws import _UNDERLYING_SCRIP_ID, DHAN_INTRADAY_CHART_URL

        await scrip_master.ensure_loaded()
        chain, _ = await market_provider.get_option_chain(symbol, as_of=None)
        idx_id = _UNDERLYING_SCRIP_ID.get(symbol.upper())
        headers = market_provider._dhan_headers()  # type: ignore[attr-defined]
        if not idx_id or not headers:
            return None

        async def fetch(security_id: str, segment: str, instrument: str) -> dict[int, tuple[float, int]]:
            resp = await market_provider._post_dhan(  # type: ignore[attr-defined]
                DHAN_INTRADAY_CHART_URL,
                headers,
                {
                    "securityId": str(security_id),
                    "exchangeSegment": segment,
                    "instrument": instrument,
                    "interval": "1",
                    "oi": False,
                    "fromDate": f"{target_date.isoformat()} 09:15:00",
                    "toDate": f"{target_date.isoformat()} 15:30:00",
                },
            )
            return _bars_by_epoch(resp.json()) if resp.status_code < 400 else {}

        spot_map = await fetch(str(idx_id), "IDX_I", "INDEX")
        if not spot_map:
            return None
        spec = get_instrument_spec(symbol, chain.expiry)
        atm = {
            ts: float(round(px / spec.strike_step) * spec.strike_step)
            for ts, (px, _) in spot_map.items()
        }
        # On a wild day keep the strikes that were at the money for the longest.
        strikes = [k for k, _ in Counter(atm.values()).most_common(_MAX_LIVE_STRIKES)]

        legs: dict[tuple[float, str], dict[int, tuple[float, int]]] = {}
        for n, (strike, opt) in enumerate((k, o) for k in strikes for o in ("CE", "PE")):
            mapped = scrip_master.to_dhan(
                build_option_contract_id(spec.exchange, symbol, chain.expiry, strike, opt)  # type: ignore[arg-type]
            )
            if mapped is None:
                continue
            if n:
                await asyncio.sleep(0.22)
            legs[(strike, opt)] = await fetch(mapped[1], mapped[0], "OPTIDX")

        points: list[RollingStraddlePoint] = []
        running = [0.0, 0.0]
        for epoch in sorted(spot_map):
            strike = atm[epoch]
            ce = legs.get((strike, "CE"), {}).get(epoch)
            pe = legs.get((strike, "PE"), {}).get(epoch)
            if ce is None or pe is None:
                continue
            ts = datetime.fromtimestamp(epoch, tz=IST)
            points.append(
                _straddle_point(ts, spot_map[epoch][0], strike, ce[0], pe[0], running, ce[1] + pe[1])
            )
        if not points:
            return None
        return RollingStraddleResponse(
            symbol=symbol,
            trade_date=target_date,
            expiry=chain.expiry,
            data_source="dhan_intraday",
            points=points,
        )
    except (httpx.HTTPError, ValueError, KeyError, OSError):
        return None


@router.get("/rolling-straddle", response_model=RollingStraddleResponse)
async def get_rolling_straddle(
    symbol: IndexSymbol = "NIFTY",
    trade_date: date | None = None,
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
    market_provider: MarketDataProvider = Depends(get_market_provider),
) -> RollingStraddleResponse:
    """Compute minute-by-minute ATM Combined Straddle Premium + Spot + VWAP from real Parquet or live intraday."""
    settings = get_settings()
    sym = symbol.upper()
    avail = await asyncio.to_thread(hist_provider.get_available_dates, symbol)
    today_ist = datetime.now(IST).date()
    target_date = trade_date or (avail[-1] if avail else today_ist)

    part_path = (
        Path(settings.parquet_data_dir)
        / f"symbol={sym}"
        / f"year={target_date.year:04d}"
        / f"month={target_date.month:02d}"
        / "data.parquet"
    )
    rows, data_source = await asyncio.to_thread(
        _query_day,
        part_path,
        "timestamp_ist, expiry, strike, option_type, close, volume, spot_close",
        target_date,
        target_date,
    )

    if not rows:
        if target_date == today_ist:
            live_fallback = await _fetch_today_intraday_straddle(symbol, target_date, market_provider)
            if live_fallback is not None and live_fallback.points:
                return live_fallback
        return RollingStraddleResponse(
            symbol=symbol,
            trade_date=target_date,
            expiry=None,
            data_source="none",
            points=[],
        )

    chosen_exp = min(r[1] for r in rows)
    by_ts: dict[datetime, list[tuple[float, str, float, int, float]]] = {}
    for ts, exp, k, opt, close_px, vol, spot_c, _ in rows:
        if exp != chosen_exp:
            continue
        by_ts.setdefault(ts, []).append((float(k), str(opt), float(close_px), int(vol or 1), float(spot_c)))

    points: list[RollingStraddlePoint] = []
    running = [0.0, 0.0]
    for ts in sorted(by_ts):
        bars = by_ts[ts]
        spot = bars[0][4]
        # Both sides must exist at the same strike, or the sum isn't a straddle.
        calls = {b[0]: b for b in bars if b[1] == "CE"}
        puts = {b[0]: b for b in bars if b[1] == "PE"}
        both = calls.keys() & puts.keys()
        if not both:
            continue
        strike = min(both, key=lambda k: abs(k - spot))
        ce, pe = calls[strike], puts[strike]
        points.append(
            _straddle_point(ts.replace(tzinfo=IST), spot, strike, ce[2], pe[2], running, ce[3] + pe[3])
        )

    return RollingStraddleResponse(
        symbol=symbol,
        trade_date=target_date,
        expiry=chosen_exp,
        data_source=data_source,  # type: ignore[arg-type]
        points=points,
    )


@router.get("/oi-profile", response_model=OiProfileResponse)
async def get_oi_profile(
    symbol: IndexSymbol = "NIFTY",
    expiry: date | None = None,
    as_of: datetime | None = None,
    provider: MarketDataProvider = Depends(get_market_provider),
) -> OiProfileResponse:
    """Return Call/Put OI, OI Change, IV Smile, PCR, and Max Pain across strikes."""
    chain, _ = await provider.get_option_chain(symbol, expiry=expiry, as_of=as_of)
    summary = compute_chain_analytics(
        rows=chain.rows,
        spot=chain.spot,
        futures_price=chain.futures_price,
        forward_price=chain.forward_price,
        atm_strike=chain.atm_strike,
        strike_step=chain.strike_step,
        day_open=getattr(chain, "day_open", chain.spot),
    )
    return OiProfileResponse(
        symbol=symbol,
        expiry=chain.expiry,
        spot=chain.spot,
        pcr=summary.pcr,
        max_pain=summary.max_pain,
        total_call_oi=summary.total_call_oi,
        total_put_oi=summary.total_put_oi,
        points=[
            OiProfilePoint(
                strike=r.strike,
                ce_oi=r.ce_oi,
                pe_oi=r.pe_oi,
                ce_oi_change=r.ce_oi_change,
                pe_oi_change=r.pe_oi_change,
                ce_iv=r.ce_iv,
                pe_iv=r.pe_iv,
            )
            for r in chain.rows
        ],
    )


@router.post("/intraday-mtm", response_model=IntradayMtmResponse)
async def get_intraday_mtm(
    req: IntradayMtmRequest,
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
) -> IntradayMtmResponse:
    """Compute minute-by-minute historical intraday MTM curve for StockMock 'Strategy' chart tab."""
    settings = get_settings()
    sym = req.symbol.upper()
    part_path = (
        Path(settings.parquet_data_dir)
        / f"symbol={sym}"
        / f"year={req.trade_date.year:04d}"
        / f"month={req.trade_date.month:02d}"
        / "data.parquet"
    )
    active_legs = [leg for leg in req.legs if leg.enabled and leg.status == "OPEN"]
    rows, data_source = (
        await asyncio.to_thread(
            _query_day,
            part_path,
            "timestamp_ist, expiry, strike, option_type, close, spot_close, futures_close",
            req.trade_date,
            req.trade_date,
        )
        if active_legs
        else ([], "none")
    )
    if not rows:
        return IntradayMtmResponse(
            symbol=req.symbol,
            trade_date=req.trade_date,
            data_source="none",
            points=[],
        )

    # Per minute: spot, forward of each expiry, and each contract's price.
    by_ts: dict[datetime, tuple[float, dict[date, float], dict[tuple[date, float, str], float]]] = {}
    for ts, exp, k, opt, close_px, spot_c, fut_c, _ in rows:
        minute = by_ts.setdefault(ts, (float(spot_c), {}, {}))
        minute[1][exp] = float(fut_c)
        minute[2][(exp, float(k), str(opt))] = float(close_px)
    entered = {leg.leg_id: to_ist(leg.entry_time) if leg.entry_time else None for leg in active_legs}

    points: list[IntradayMtmPoint] = []
    for ts in sorted(by_ts.keys()):
        spot_c, forwards, px_map = by_ts[ts]
        ts_ist = to_ist(ts.replace(tzinfo=IST))
        mtm = req.realized_pnl
        for leg in active_legs:
            started = entered[leg.leg_id]
            if started is not None and ts_ist < started:
                continue  # not bought or sold yet
            qty = leg.lots * leg.lot_size
            fut_c = forwards.get(leg.expiry) or max(forwards.items())[1]
            if leg.option_type == "FUT":
                cur_px = fut_c
            else:
                k_val = float(leg.strike or spot_c)
                cur_px = px_map.get((leg.expiry, k_val, leg.option_type))
                if cur_px is None:
                    t_eff = max(time_to_expiry_years(ts_ist, leg.expiry), 0.0)
                    g = greeks_black76_scalar(
                        fut_c, k_val, t_eff, max(leg.entry_iv, 0.10), leg.option_type, r=0.0
                    )
                    cur_px = g.price
            diff = cur_px - leg.entry_price if leg.side == "BUY" else leg.entry_price - cur_px
            mtm += diff * qty

        points.append(
            IntradayMtmPoint(
                timestamp_ist=ts_ist,
                spot=round(spot_c, 2),
                mtm_pnl=round(mtm, 2),
            )
        )

    return IntradayMtmResponse(
        symbol=req.symbol,
        trade_date=req.trade_date,
        data_source=data_source,  # type: ignore[arg-type]
        points=points,
    )

