"""What was lost between giving an order and getting it done, without the part the index moved meanwhile.

Kept with the order, in its metadata under "slip": the option's price, the price of the index or share and the
option's delta when the command was given, and the price of the index or share when it was done.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from app.schemas.domain import LegQuoteSchema


def at_command(quote: LegQuoteSchema | None, spot: float | None) -> dict[str, float | None] | None:
    """What to remember when the command is given. The last trade may be old: it counts only between bid and ask."""
    if quote is None or quote.ltp <= 0:
        return None
    price = quote.ltp
    if 0 < quote.bid <= quote.ask:
        price = min(max(price, quote.bid), quote.ask)
    return {"price": round(price, 2), "spot": spot, "delta": 1.0 if quote.option_type == "FUT" else quote.delta, "spot_done": None}


def slip_pct(metadata: Mapping[str, Any] | None, side: str, fill_price: Decimal | float | None) -> float | None:
    """In % of the option's price at the command. Above 0: lost. Below 0: gained. None: not known."""
    slip = (metadata or {}).get("slip") or {}
    price, fill = slip.get("price"), float(fill_price or 0)
    if not price or fill <= 0:
        return None
    fair = price
    spot, done, delta = slip.get("spot"), slip.get("spot_done"), slip.get("delta")
    if spot and done and delta is not None:
        fair += delta * (done - spot)
    worse = fill - fair if side == "BUY" else fair - fill
    return round(worse / price * 100, 2)


def together(parts: Iterable[tuple[float | None, float]]) -> float | None:
    """Of several orders: each (per cent, money at the command), weighted by money. None if none is known."""
    known = [(pct, abs(money)) for pct, money in parts if pct is not None and money]
    total = sum(money for _, money in known)
    return round(sum(pct * money for pct, money in known) / total, 2) if total else None
