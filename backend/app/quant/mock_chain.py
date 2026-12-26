"""Deterministic Black-76 analytical chain helper and StockMock chain summary calculator."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np

from app.core.calendar import (
    future_contract_for,
    get_instrument_spec,
    round_to_tick,
    time_to_expiry_years,
    to_ist,
)
from app.core.contracts import build_option_contract_id
from app.quant.black76 import compute_synthetic_forward, greeks_black76_vectorized

DEFAULT_SPOTS: dict[str, float] = {
    "NIFTY": 24350.0,
    "BANKNIFTY": 52240.0,
    "FINNIFTY": 23820.0,
    "SENSEX": 80180.0,
}

DEFAULT_VIX = 13.85


@dataclass(frozen=True, slots=True)
class MockOptionRow:
    strike: float
    ce_contract_id: str
    pe_contract_id: str
    ce_ltp: float
    ce_bid: float
    ce_ask: float
    ce_iv: float
    ce_delta: float
    ce_gamma: float
    ce_theta: float
    ce_vega: float
    ce_oi: int
    ce_oi_change: int
    pe_ltp: float
    pe_bid: float
    pe_ask: float
    pe_iv: float
    pe_delta: float
    pe_gamma: float
    pe_theta: float
    pe_vega: float
    pe_oi: int
    pe_oi_change: int


@dataclass(frozen=True, slots=True)
class MockChainData:
    symbol: str
    exchange: str
    expiry: date
    as_of: datetime
    spot: float
    futures_price: float
    forward_price: float
    india_vix: float
    atm_strike: float
    lot_size: int
    strike_step: int
    futures_contract_id: str
    rows: list[MockOptionRow]
    day_open: float = 0.0


@dataclass(frozen=True, slots=True)
class ChainAnalyticsSummary:
    day_open: float
    spot_change: float
    spot_change_pct: float
    atm_strike_fut: float
    atm_strike_synth: float
    atm_iv: float
    straddle_premium: float
    pcr: float
    total_call_oi: int
    total_put_oi: int
    total_call_oi_change: int
    total_put_oi_change: int
    max_pain: float


def compute_chain_analytics(
    rows: list[MockOptionRow] | list[object],
    spot: float,
    futures_price: float,
    forward_price: float,
    atm_strike: float,
    strike_step: int,
    day_open: float | None = None,
) -> ChainAnalyticsSummary:
    """Compute StockMock header metrics (Day Open delta, ATM IV, Straddle Prem, PCR, Max Pain)."""
    open_val = day_open if day_open and day_open > 0 and spot > 0 else 0.0  # 0: not known
    spot_chg = round(spot - open_val, 2) if open_val > 0 else 0.0
    spot_chg_pct = round((spot_chg / open_val) * 100.0, 2) if open_val > 0 else 0.0

    step = max(1, int(strike_step))
    atm_fut = float(round(futures_price / step) * step) if futures_price > 0 else atm_strike
    atm_synth = float(round(forward_price / step) * step) if forward_price > 0 else atm_strike

    if not rows:
        return ChainAnalyticsSummary(
            day_open=round(open_val, 2),
            spot_change=spot_chg,
            spot_change_pct=spot_chg_pct,
            atm_strike_fut=atm_fut,
            atm_strike_synth=atm_synth,
            atm_iv=0.0,
            straddle_premium=0.0,
            pcr=0.0,
            total_call_oi=0,
            total_put_oi=0,
            total_call_oi_change=0,
            total_put_oi_change=0,
            max_pain=0.0,
        )

    atm_row = min(rows, key=lambda r: abs(float(r.strike) - atm_strike))  # type: ignore[attr-defined]
    ivs = [iv for iv in (float(atm_row.ce_iv), float(atm_row.pe_iv)) if iv > 0]  # type: ignore[attr-defined]
    atm_iv = round(sum(ivs) / len(ivs), 2) if ivs else 0.0
    ce_px, pe_px = float(atm_row.ce_ltp), float(atm_row.pe_ltp)  # type: ignore[attr-defined]
    straddle_prem = round(ce_px + pe_px, 2) if ce_px > 0 and pe_px > 0 else 0.0

    tot_ce_oi = sum(int(r.ce_oi) for r in rows)  # type: ignore[attr-defined]
    tot_pe_oi = sum(int(r.pe_oi) for r in rows)  # type: ignore[attr-defined]
    tot_ce_chg = sum(int(r.ce_oi_change) for r in rows)  # type: ignore[attr-defined]
    tot_pe_chg = sum(int(r.pe_oi_change) for r in rows)  # type: ignore[attr-defined]
    pcr = round(tot_pe_oi / tot_ce_oi, 2) if tot_ce_oi > 0 else 0.0

    # Max Pain calculation across candidate strikes
    best_strike = 0.0  # unknown without open interest
    if tot_ce_oi + tot_pe_oi > 0:
        min_pain = float("inf")
        strikes_ois = [
            (float(r.strike), int(r.ce_oi), int(r.pe_oi))  # type: ignore[attr-defined]
            for r in rows
        ]
        for cand_k, _, _ in strikes_ois:
            pain = 0.0
            for k, ce_oi, pe_oi in strikes_ois:
                if cand_k > k:
                    pain += (cand_k - k) * ce_oi
                elif cand_k < k:
                    pain += (k - cand_k) * pe_oi
            if pain < min_pain:
                min_pain = pain
                best_strike = cand_k

    return ChainAnalyticsSummary(
        day_open=round(open_val, 2),
        spot_change=spot_chg,
        spot_change_pct=spot_chg_pct,
        atm_strike_fut=atm_fut,
        atm_strike_synth=atm_synth,
        atm_iv=atm_iv,
        straddle_premium=straddle_prem,
        pcr=pcr,
        total_call_oi=tot_ce_oi,
        total_put_oi=tot_pe_oi,
        total_call_oi_change=tot_ce_chg,
        total_put_oi_change=tot_pe_chg,
        max_pain=best_strike,
    )


def svi_skew_iv(
    strikes: np.ndarray,
    forward: float,
    atm_iv: float,
    t_years: float,
) -> np.ndarray:
    """Deterministic Indian index SVI-like volatility smile/skew."""
    k = np.log(np.maximum(strikes, 1.0) / max(forward, 1.0))
    wing_scale = min(1.6, max(0.85, 0.12 / math.sqrt(max(t_years, 2.0 / 365.0))))
    alpha = -0.34 * wing_scale
    beta = 0.95 * wing_scale
    iv = atm_iv + alpha * k + beta * (k * k)
    return np.clip(iv, 0.06, 1.25)


def generate_mock_option_chain(
    symbol: str,
    expiry: date,
    as_of: datetime | None = None,
    spot_override: float | None = None,
    vix_override: float | None = None,
    strikes_each_side: int = 30,
) -> MockChainData:
    """Generate a deterministic 61-strike Black-76 option chain (for tests & parity checks)."""
    sym = symbol.upper()
    now_ist = to_ist(as_of) if as_of is not None else datetime.now().astimezone()
    now_ist = to_ist(now_ist)
    spec = get_instrument_spec(sym, expiry)

    spot = float(spot_override if spot_override is not None else DEFAULT_SPOTS[sym])
    vix = float(vix_override if vix_override is not None else DEFAULT_VIX)

    t_years = max(time_to_expiry_years(now_ist, expiry), 1.0 / (365.0 * 24.0))
    futures_price = round_to_tick(spot * math.exp(0.065 * t_years), spec.tick_size)

    atm_strike = float(round(spot / spec.strike_step) * spec.strike_step)
    strikes = np.array(
        [atm_strike + i * spec.strike_step for i in range(-strikes_each_side, strikes_each_side + 1)],
        dtype=np.float64,
    )

    term_adj = 1.0 + 0.04 * math.exp(-t_years * 52.0)
    atm_iv = (vix / 100.0) * term_adj
    ivs = svi_skew_iv(strikes, futures_price, atm_iv, t_years)

    ce_greeks = greeks_black76_vectorized(
        forward=futures_price, strike=strikes, t_years=t_years, sigma=ivs, is_call=True, r=0.0
    )
    pe_greeks = greeks_black76_vectorized(
        forward=futures_price, strike=strikes, t_years=t_years, sigma=ivs, is_call=False, r=0.0
    )

    dist_steps = np.abs(strikes - atm_strike) / spec.strike_step
    ce_ltps = np.array([round_to_tick(float(p), spec.tick_size) for p in ce_greeks["price"]])
    pe_ltps = np.array([round_to_tick(float(p), spec.tick_size) for p in pe_greeks["price"]])

    fwd_price, syn_atm = compute_synthetic_forward(
        strikes=strikes,
        call_ltps=ce_ltps,
        put_ltps=pe_ltps,
        spot_fallback=futures_price,
        r=0.0,
        t_years=t_years,
    )

    rows: list[MockOptionRow] = []
    for i, k in enumerate(strikes):
        k_val = float(k)
        is_major_wall = int(k_val) % (spec.strike_step * 10) == 0
        wall_mult = 2.4 if is_major_wall else (1.5 if int(k_val) % (spec.strike_step * 5) == 0 else 1.0)
        base_oi = int(max(12000, 1_800_000 * math.exp(-0.018 * (dist_steps[i] ** 1.4)) * wall_mult))
        ce_oi = int(base_oi * (1.35 if k_val >= atm_strike else 0.45))
        pe_oi = int(base_oi * (1.35 if k_val <= atm_strike else 0.45))

        ce_ltp = float(ce_ltps[i])
        pe_ltp = float(pe_ltps[i])
        ce_spread = max(spec.tick_size, round_to_tick(ce_ltp * 0.004, spec.tick_size))
        pe_spread = max(spec.tick_size, round_to_tick(pe_ltp * 0.004, spec.tick_size))

        rows.append(
            MockOptionRow(
                strike=k_val,
                ce_contract_id=build_option_contract_id(spec.exchange, sym, expiry, k_val, "CE"),
                pe_contract_id=build_option_contract_id(spec.exchange, sym, expiry, k_val, "PE"),
                ce_ltp=ce_ltp,
                ce_bid=max(spec.tick_size, round(ce_ltp - ce_spread, 2)),
                ce_ask=round(ce_ltp + ce_spread, 2),
                ce_iv=round(float(ivs[i]) * 100.0, 2),
                ce_delta=round(float(ce_greeks["delta"][i]), 4),
                ce_gamma=round(float(ce_greeks["gamma"][i]), 6),
                ce_theta=round(float(ce_greeks["theta"][i]), 2),
                ce_vega=round(float(ce_greeks["vega"][i]), 2),
                ce_oi=ce_oi,
                ce_oi_change=0,
                pe_ltp=pe_ltp,
                pe_bid=max(spec.tick_size, round(pe_ltp - pe_spread, 2)),
                pe_ask=round(pe_ltp + pe_spread, 2),
                pe_iv=round(float(ivs[i]) * 100.0, 2),
                pe_delta=round(float(pe_greeks["delta"][i]), 4),
                pe_gamma=round(float(pe_greeks["gamma"][i]), 6),
                pe_theta=round(float(pe_greeks["theta"][i]), 2),
                pe_vega=round(float(pe_greeks["vega"][i]), 2),
                pe_oi=pe_oi,
                pe_oi_change=0,
            )
        )

    return MockChainData(
        symbol=sym,
        exchange=spec.exchange,
        expiry=expiry,
        as_of=now_ist,
        spot=round(spot, 2),
        futures_price=round(futures_price, 2),
        forward_price=round(fwd_price, 2),
        india_vix=round(vix, 2),
        atm_strike=syn_atm,
        lot_size=spec.lot_size,
        strike_step=spec.strike_step,
        futures_contract_id=future_contract_for(sym, expiry),
        rows=rows,
        day_open=round(spot, 2),
    )
