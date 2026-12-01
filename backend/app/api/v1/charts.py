"""Derivatives & Technical Charts API endpoints (/api/v1/charts/*)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from pathlib import Path

import duckdb
from fastapi import APIRouter, Depends


def _query_parquet_rows(part_path: Path, sql: str, params: list[object]) -> list[tuple[object, ...]]:
    with duckdb.connect(":memory:") as con:
        con.execute("SET memory_limit='192MB'; SET threads=2;")
        return con.execute(sql, params).fetchall()

from app.api.deps import get_historical_provider, get_market_provider
from app.core.calendar import IST, get_instrument_spec, time_to_expiry_years, to_ist
from app.core.config import get_settings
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

router = APIRouter(prefix="/charts", tags=["charts"])


@router.get("/rolling-straddle", response_model=RollingStraddleResponse)
async def get_rolling_straddle(
    symbol: IndexSymbol = "NIFTY",
    trade_date: date | None = None,
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
) -> RollingStraddleResponse:
    """Compute minute-by-minute ATM Combined Straddle Premium + Spot + VWAP from real Parquet."""
    settings = get_settings()
    sym = symbol.upper()
    avail = await asyncio.to_thread(hist_provider.get_available_dates, symbol)
    target_date = trade_date or (avail[-1] if avail else datetime.now(IST).date())

    part_path = (
        Path(settings.parquet_data_dir)
        / f"symbol={sym}"
        / f"year={target_date.year:04d}"
        / f"month={target_date.month:02d}"
        / "data.parquet"
    )
    if not part_path.exists():
        return RollingStraddleResponse(
            symbol=symbol,
            trade_date=target_date,
            expiry=None,
            data_source="none",
            points=[],
        )

    p_sql = str(part_path).replace("'", "''")
    rows = await asyncio.to_thread(
        _query_parquet_rows,
        part_path,
        f"""
        SELECT timestamp_ist, expiry, strike, option_type, close, volume, spot_close
        FROM read_parquet('{p_sql}')
        WHERE CAST(timestamp_ist AS DATE) = ? AND expiry >= ?
        ORDER BY timestamp_ist ASC, expiry ASC
        """,
        [target_date, target_date],
    )

    if not rows:
        return RollingStraddleResponse(
            symbol=symbol,
            trade_date=target_date,
            expiry=None,
            data_source="none",
            points=[],
        )

    chosen_exp = min(r[1] for r in rows)
    spec = get_instrument_spec(sym, chosen_exp)
    by_ts: dict[datetime, list[tuple[float, str, float, int, float]]] = {}
    for ts, exp, k, opt, close_px, vol, spot_c in rows:
        if exp != chosen_exp:
            continue
        by_ts.setdefault(ts, []).append((float(k), str(opt), float(close_px), int(vol or 1), float(spot_c)))

    points: list[RollingStraddlePoint] = []
    cum_pv = 0.0
    cum_v = 0.0
    for ts in sorted(by_ts.keys()):
        bars = by_ts[ts]
        spot = bars[0][4]
        atm_k = float(round(spot / spec.strike_step) * spec.strike_step)
        ce_row = min((b for b in bars if b[1] == "CE"), key=lambda b: abs(b[0] - atm_k), default=None)
        pe_row = min((b for b in bars if b[1] == "PE"), key=lambda b: abs(b[0] - atm_k), default=None)
        if ce_row is None or pe_row is None:
            continue
        ce_ltp = ce_row[2]
        pe_ltp = pe_row[2]
        straddle = round(ce_ltp + pe_ltp, 2)
        vol_sum = max(1, ce_row[3] + pe_row[3])
        cum_pv += straddle * vol_sum
        cum_v += vol_sum
        vwap = round(cum_pv / cum_v, 2)
        points.append(
            RollingStraddlePoint(
                timestamp_ist=ts.replace(tzinfo=IST),
                spot=round(spot, 2),
                atm_strike=ce_row[0],
                ce_ltp=round(ce_ltp, 2),
                pe_ltp=round(pe_ltp, 2),
                straddle_premium=straddle,
                vwap=vwap,
            )
        )

    return RollingStraddleResponse(
        symbol=symbol,
        trade_date=target_date,
        expiry=chosen_exp,
        data_source="parquet",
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
    if not part_path.exists() or not active_legs:
        return IntradayMtmResponse(
            symbol=req.symbol,
            trade_date=req.trade_date,
            data_source="none",
            points=[],
        )

    p_sql = str(part_path).replace("'", "''")
    rows = await asyncio.to_thread(
        _query_parquet_rows,
        part_path,
        f"""
        SELECT timestamp_ist, expiry, strike, option_type, close, spot_close, futures_close
        FROM read_parquet('{p_sql}')
        WHERE CAST(timestamp_ist AS DATE) = ?
        ORDER BY timestamp_ist ASC
        """,
        [req.trade_date],
    )

    if not rows:
        return IntradayMtmResponse(
            symbol=req.symbol,
            trade_date=req.trade_date,
            data_source="none",
            points=[],
        )

    by_ts: dict[datetime, tuple[float, float, dict[tuple[date, float, str], float]]] = {}
    for ts, exp, k, opt, close_px, spot_c, fut_c in rows:
        if ts not in by_ts:
            by_ts[ts] = (float(spot_c), float(fut_c), {})
        by_ts[ts][2][(exp, float(k), str(opt))] = float(close_px)

    points: list[IntradayMtmPoint] = []
    for ts in sorted(by_ts.keys()):
        spot_c, fut_c, px_map = by_ts[ts]
        ts_ist = to_ist(ts.replace(tzinfo=IST))
        mtm = req.realized_pnl
        for leg in active_legs:
            qty = leg.lots * leg.lot_size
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
        data_source="parquet",
        points=points,
    )

