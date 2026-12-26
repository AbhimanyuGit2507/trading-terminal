"""What a position would make or lose if tomorrow repeated any real day since 2021.

Each past day's NIFTY move and change in India VIX is applied to the position as it stands now.
On big days option prices rise by more than VIX alone suggests, and most for contracts close to
expiry, so volatility also gets a share of the size of the move. That share was chosen on half of
the 60 biggest moves since 2021 and checked on the other half against NSE's real prices. On the
20 biggest days a weekly straddle missed by 8% on average. Condors lost 13% more than shown, and
17,053 instead of 9,928 on 4 June 2024, because far strikes jump by more than near ones. Closing
prices are used, so the worst moment inside a day can be deeper.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import numpy as np
from numpy.typing import NDArray

from app.core.calendar import IST, is_trading_day, time_to_expiry_years, to_ist
from app.quant.black76 import greeks_black76_vectorized
from app.quant.payoff import PayoffLeg
from app.schemas.domain import CrashBucketSchema, CrashDaySchema, CrashDrillResponse

_CLOSE = time(15, 30)
_SHOWN = 5
_BUCKETS = 24
_MOVE_SHARE = 2.0

IndexClose = tuple[date, float, float]  # day, NIFTY, India VIX


def next_close(as_of: datetime) -> datetime:
    """The close the drill values the position at: the next trading day's."""
    day = to_ist(as_of).date() + timedelta(days=1)
    while not is_trading_day(day):
        day += timedelta(days=1)
    return datetime.combine(day, _CLOSE, IST)


def _values(
    leg: PayoffLeg, spots: NDArray[np.float64], iv_times: NDArray[np.float64], spot: float, base: datetime, at: datetime
) -> NDArray[np.float64]:
    """Price of one unit of the leg on each past day's move."""
    t_base, t_then = time_to_expiry_years(base, leg.expiry), time_to_expiry_years(at, leg.expiry)
    forward = leg.forward_at_base if leg.forward_at_base else spot
    basis = (forward - spot) * (t_then / t_base if t_base > 1e-9 else 0.0)
    forwards = np.maximum(spots + basis, 0.01)
    if leg.option_type == "FUT" or leg.strike is None:
        return forwards
    call = leg.option_type == "CE"
    if t_then <= 0:
        return np.maximum(spots - leg.strike if call else leg.strike - spots, 0.0)
    result = np.empty_like(forwards)
    # The vectorised pricer takes one volatility at a time, so price days with alike VIX together.
    steps = np.round(iv_times, 2)
    for step in np.unique(steps):
        mask = steps == step
        result[mask] = greeks_black76_vectorized(
            forward=forwards[mask],
            strike=float(leg.strike),
            t_years=t_then,
            sigma=max(leg.entry_iv * float(step), 0.005),
            is_call=call,
        )["price"]
    return result


def run_crash_drill(
    legs: list[PayoffLeg], spot: float, as_of: datetime, history: list[IndexClose], loss_limit: float
) -> CrashDrillResponse:
    """`legs` carry the current volatility of each contract in `entry_iv`."""
    if len(history) < 2:
        raise ValueError("No NSE prices are stored yet. Download them under Automation first.")
    legs = [leg for leg in legs if leg.enabled and leg.status == "OPEN"]
    if not legs:
        raise ValueError("Add at least one open leg to run the drill.")
    base = to_ist(as_of)
    if any(leg.expiry < base.date() for leg in legs):
        raise ValueError("A leg has already expired. Remove it to run the drill.")
    at = next_close(base)
    closes = np.array([row[1] for row in history])
    vix = np.array([row[2] for row in history])
    moves = closes[1:] / closes[:-1] - 1.0
    iv_times = np.where((vix[1:] > 0) & (vix[:-1] > 0), vix[1:] / np.maximum(vix[:-1], 1e-6), 1.0)
    spots = spot * (1.0 + moves)

    pnl = np.zeros_like(spots)
    one, same = np.array([spot]), np.array([1.0])
    for leg in legs:
        signed = leg.lots * leg.lot_size * (1 if leg.side == "BUY" else -1)
        # A contract that expires before the drill's close settles on the day it expires.
        when = min(at, datetime.combine(leg.expiry, _CLOSE, IST))
        now = _values(leg, one, same, spot, base, base)[0]
        days_left = max(1, (leg.expiry - base.date()).days)
        extra = _MOVE_SHARE * min(2.5, max(1.0, (30 / days_left) ** 0.5))
        iv = iv_times * (1 + extra * np.abs(moves))
        pnl += signed * (_values(leg, spots, iv, spot, base, when) - now)

    def day(i: int) -> CrashDaySchema:
        return CrashDaySchema(
            day=history[i + 1][0],
            index_move_pct=round(float(moves[i]) * 100, 2),
            vix_from=round(float(vix[i]), 2),
            vix_to=round(float(vix[i + 1]), 2),
            spot=round(float(spots[i]), 2),
            pnl=round(float(pnl[i]), 2),
        )

    order = np.argsort(pnl)
    by_move = np.argsort(moves)
    counts, edges = np.histogram(pnl, bins=_BUCKETS)
    return CrashDrillResponse(
        symbol=legs[0].symbol,  # type: ignore[arg-type]
        days=len(pnl),
        first_day=history[1][0],
        last_day=history[-1][0],
        losing_days=int((pnl < 0).sum()),
        typical_bad_day=round(float(np.percentile(pnl, 5)), 2),
        rare_bad_day=round(float(np.percentile(pnl, 1)), 2),
        loss_limit=loss_limit,
        days_over_limit=int((pnl <= -loss_limit).sum()) if loss_limit > 0 else 0,
        worst=[day(int(i)) for i in order[:_SHOWN]],
        best=[day(int(i)) for i in order[::-1][:3]],
        crashes=[day(int(i)) for i in (*by_move[:4], *by_move[::-1][:3])],
        buckets=[
            CrashBucketSchema(from_pnl=round(float(a), 2), to_pnl=round(float(b), 2), days=int(n))
            for n, a, b in zip(counts, edges[:-1], edges[1:], strict=True)
        ],
    )
