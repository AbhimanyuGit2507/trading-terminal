"""Derivatives & Technical Charts API endpoints (/api/v1/charts/*)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from pathlib import Path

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

router = APIRouter(prefix="/charts", tags=["charts"])


def _query_parquet_rows(part_path: Path, sql: str, params: list[object]) -> list[tuple[object, ...]]:
    with duckdb.connect(":memory:") as con:
        con.execute("SET memory_limit='96MB'; SET threads=1;")
        return con.execute(sql, params).fetchall()


async def _fetch_today_intraday_straddle(
    symbol: IndexSymbol,
    target_date: date,
    market_provider: MarketDataProvider,
) -> RollingStraddleResponse | None:
    """Fallback to live Dhan /v2/charts/intraday for today's session before EOD rolling-option ingestion."""
    token_mgr = getattr(market_provider, "token_manager", None)
    scrip_master = getattr(market_provider, "scrip_master", None)
    if token_mgr is None or scrip_master is None or not token_mgr.has_live_credentials():
        return None
    try:
        from app.providers.dhan_ws import _UNDERLYING_SCRIP_ID, DHAN_INTRADAY_CHART_URL

        await scrip_master.ensure_loaded()
        chain, _ = await market_provider.get_option_chain(symbol, as_of=None)
        if not chain.rows or chain.spot <= 0:
            return None
        spec = get_instrument_spec(symbol, chain.expiry)
        atm_k = float(round(chain.spot / spec.strike_step) * spec.strike_step)
        ce_cid = build_option_contract_id(spec.exchange, symbol, chain.expiry, atm_k, "CE")
        pe_cid = build_option_contract_id(spec.exchange, symbol, chain.expiry, atm_k, "PE")
        ce_map = scrip_master.to_dhan(ce_cid)
        pe_map = scrip_master.to_dhan(pe_cid)
        idx_id = _UNDERLYING_SCRIP_ID.get(symbol.upper())
        headers = market_provider._dhan_headers()  # type: ignore[attr-defined]
        if not ce_map or not pe_map or not idx_id or not headers:
            return None

        from_s = f"{target_date.isoformat()} 09:15:00"
        to_s = f"{target_date.isoformat()} 15:30:00"
        idx_req = {
            "securityId": str(idx_id),
            "exchangeSegment": "IDX_I",
            "instrument": "INDEX",
            "interval": "1",
            "oi": False,
            "fromDate": from_s,
            "toDate": to_s,
        }
        ce_req = {
            "securityId": ce_map[1],
            "exchangeSegment": ce_map[0],
            "instrument": "OPTIDX",
            "interval": "1",
            "oi": False,
            "fromDate": from_s,
            "toDate": to_s,
        }
        pe_req = {
            "securityId": pe_map[1],
            "exchangeSegment": pe_map[0],
            "instrument": "OPTIDX",
            "interval": "1",
            "oi": False,
            "fromDate": from_s,
            "toDate": to_s,
        }
        idx_r, ce_r, pe_r = await asyncio.gather(
            market_provider._post_dhan(DHAN_INTRADAY_CHART_URL, headers, idx_req),  # type: ignore[attr-defined]
            market_provider._post_dhan(DHAN_INTRADAY_CHART_URL, headers, ce_req),  # type: ignore[attr-defined]
            market_provider._post_dhan(DHAN_INTRADAY_CHART_URL, headers, pe_req),  # type: ignore[attr-defined]
        )
        if idx_r.status_code >= 400 or ce_r.status_code >= 400 or pe_r.status_code >= 400:
            return None

        def _by_ts(payload: dict[str, object]) -> dict[int, tuple[float, int]]:
            ts_list = payload.get("timestamp") or []
            c_list = payload.get("close") or []
            v_list = payload.get("volume") or []
            out: dict[int, tuple[float, int]] = {}
            if isinstance(ts_list, list) and isinstance(c_list, list):
                for i, ts_val in enumerate(ts_list):
                    if i < len(c_list) and c_list[i] is not None:
                        vol = int(v_list[i]) if isinstance(v_list, list) and i < len(v_list) and v_list[i] else 1
                        out[int(float(ts_val))] = (float(c_list[i]), max(1, vol))
            return out

        spot_map = _by_ts(idx_r.json())
        ce_ts_map = _by_ts(ce_r.json())
        pe_ts_map = _by_ts(pe_r.json())
        common_ts = sorted(set(spot_map.keys()) & set(ce_ts_map.keys()) & set(pe_ts_map.keys()))
        if not common_ts:
            return None

        points: list[RollingStraddlePoint] = []
        cum_pv = 0.0
        cum_v = 0.0
        for epoch_s in common_ts:
            sp_val = spot_map[epoch_s][0]
            ce_px, ce_v = ce_ts_map[epoch_s]
            pe_px, pe_v = pe_ts_map[epoch_s]
            straddle = round(ce_px + pe_px, 2)
            v_sum = max(1, ce_v + pe_v)
            cum_pv += straddle * v_sum
            cum_v += v_sum
            points.append(
                RollingStraddlePoint(
                    timestamp_ist=datetime.fromtimestamp(epoch_s, tz=IST),
                    spot=round(sp_val, 2),
                    atm_strike=atm_k,
                    ce_ltp=round(ce_px, 2),
                    pe_ltp=round(pe_px, 2),
                    straddle_premium=straddle,
                    vwap=round(cum_pv / cum_v, 2),
                )
            )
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
    rows: list[tuple[object, ...]] = []
    if part_path.exists():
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

