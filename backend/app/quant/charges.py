"""Indian F&O statutory charges estimator (excluded by default per product decision)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

BROKERAGE_PER_ORDER = 20.0
# Securities Transaction Tax by effective date: (from, option sell, futures sell, exercised option)
_STT_RATES: tuple[tuple[date, float, float, float], ...] = (
    (date(2026, 4, 1), 0.0015, 0.0005, 0.0015),  # NSE circular FATAX73524
    (date(2024, 10, 1), 0.001, 0.0002, 0.00125),
    (date.min, 0.000625, 0.000125, 0.00125),
)
EXCHANGE_TXN_NSE_OPT = 0.0003503
EXCHANGE_TXN_BSE_OPT = 0.000325
EXCHANGE_TXN_FUT = 0.0000173
SEBI_TURNOVER_FEE = 0.000001  # ₹10 per crore
STAMP_DUTY_OPT_BUY = 0.00003  # 0.003% on buy side
STAMP_DUTY_FUT_BUY = 0.00002
GST_RATE = 0.18
STT_DELIVERY = 0.001  # shares bought or sold for delivery


def _stt_rates(on_date: date | None) -> tuple[float, float, float]:
    day = on_date or date.today()
    for start, option_sell, future_sell, exercise in _STT_RATES:
        if day >= start:
            return option_sell, future_sell, exercise
    raise AssertionError("STT table must cover every date")


@dataclass(frozen=True, slots=True)
class ChargesBreakdown:
    brokerage: float
    stt: float
    exchange_txn: float
    sebi_fee: float
    stamp_duty: float
    gst: float
    total: float


def estimate_leg_charges(
    price: float,
    quantity: int,
    side: Literal["BUY", "SELL"],
    option_type: Literal["CE", "PE", "FUT"],
    exchange: Literal["NSE_FNO", "BSE_FNO"] = "NSE_FNO",
    orders_count: int = 1,
    on_date: date | None = None,
    settled: bool = False,
    delivered_at: float = 0.0,
) -> ChargesBreakdown:
    """Estimate charges for one side of an F&O leg on a given date.

    `settled` means the option was held to expiry: no order is placed, but a holder of an
    in-the-money option pays STT on its intrinsic value. A stock contract then turns into shares:
    `delivered_at` is their price each, on which both sides pay STT as on any delivery.
    """
    delivery = round(delivered_at * abs(quantity) * STT_DELIVERY, 2) if settled else 0.0
    stt_option, stt_future, stt_exercise = _stt_rates(on_date)
    if settled and option_type != "FUT":
        stt = max(price, 0.0) * abs(quantity) * stt_exercise if side == "SELL" else 0.0
        stt += delivery
        return ChargesBreakdown(0.0, round(stt, 2), 0.0, 0.0, 0.0, 0.0, round(stt, 2))
    turnover = max(price, 0.0) * abs(quantity)
    brokerage = BROKERAGE_PER_ORDER * orders_count

    if option_type == "FUT":
        stt = (turnover * stt_future if side == "SELL" else 0.0) + delivery
        exch = turnover * EXCHANGE_TXN_FUT
        stamp = turnover * STAMP_DUTY_FUT_BUY if side == "BUY" else 0.0
    else:
        stt = turnover * stt_option if side == "SELL" else 0.0
        exch_rate = EXCHANGE_TXN_BSE_OPT if exchange == "BSE_FNO" else EXCHANGE_TXN_NSE_OPT
        exch = turnover * exch_rate
        stamp = turnover * STAMP_DUTY_OPT_BUY if side == "BUY" else 0.0

    sebi_fee = turnover * SEBI_TURNOVER_FEE
    gst = GST_RATE * (brokerage + exch + sebi_fee)
    total = brokerage + stt + exch + sebi_fee + stamp + gst
    return ChargesBreakdown(
        brokerage=round(brokerage, 2),
        stt=round(stt, 2),
        exchange_txn=round(exch, 2),
        sebi_fee=round(sebi_fee, 2),
        stamp_duty=round(stamp, 2),
        gst=round(gst, 2),
        total=round(total, 2),
    )

