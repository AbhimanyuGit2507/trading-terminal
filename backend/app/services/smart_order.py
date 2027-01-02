"""How a smart order is priced: it starts in the middle between the buying and the selling price and goes to the
other side in steps, so that little is paid for the gap and the order still gets done.

Pure rules here; the brokers carry them out. What is being worked on is on the WorkBoard, where the screen reads
it and where "Fill now" and "Cancel" are noted.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.schemas.domain import LegQuoteSchema, SmartRule

STEPS = 3
STEP_S = 3.0  # how long one step is given
_WIDE_PCT, _WIDE_TICKS = 2.0, 6
_WAIT_FOR_GAP = 0.25  # of the time a new trade has: a wide gap often closes again


def gap(quote: LegQuoteSchema | None) -> float | None:
    """Between the best buying and selling price. None if one of them is not known."""
    if quote is None or quote.bid <= 0 or quote.ask < quote.bid:
        return None
    return quote.ask - quote.bid


def is_wide(quote: LegQuoteSchema | None, tick: float) -> bool:
    width = gap(quote)
    if quote is None or width is None:
        return False
    return width > max(_WIDE_TICKS * tick, (quote.bid + quote.ask) / 2 * _WIDE_PCT / 100)


def step_at(elapsed: float, patience: float) -> int:
    """1 in the middle, 2 half way, 3 at the other side."""
    return min(STEPS, 1 + int(elapsed / min(STEP_S, patience / STEPS) + 1e-9))


def price_at(step: int, side: str, quote: LegQuoteSchema) -> float:
    """What to ask for in this step. Without both prices: the last one."""
    if gap(quote) is None:
        return quote.ask if side == "BUY" and quote.ask > 0 else quote.bid if side == "SELL" and quote.bid > 0 else quote.ltp
    middle, far = (quote.bid + quote.ask) / 2, quote.ask if side == "BUY" else quote.bid
    return middle + (far - middle) * (step - 1) / (STEPS - 1)


def start_price(quote: LegQuoteSchema) -> float:
    return (quote.bid + quote.ask) / 2 if gap(quote) is not None else quote.ltp


def worst(side: str, start: float, pct: float) -> float:
    """The price a new trade never goes beyond."""
    return start * (1 + pct / 100 if side == "BUY" else 1 - pct / 100)


@dataclass(slots=True)
class Work:
    """One order on its way."""

    contract_id: str
    side: str
    live: bool
    opening: bool
    since: datetime
    price: float
    step: int = 1
    asked: Literal["", "FILL", "CANCEL"] = ""  # by the user
    waiting: bool = False  # for a wide gap to close


class WorkBoard:
    def __init__(self) -> None:
        self._work: dict[tuple[bool, str], Work] = {}

    def begin(self, contract_id: str, side: str, live: bool, opening: bool, price: float) -> Work:
        work = Work(contract_id, side, live, opening, datetime.now(UTC), price)
        self._work[live, contract_id] = work
        return work

    def end(self, works: Iterable[Work]) -> None:
        for work in works:
            if self._work.get((work.live, work.contract_id)) is work:
                del self._work[work.live, work.contract_id]

    def of(self, contract_id: str, live: bool) -> Work | None:
        return self._work.get((live, contract_id))

    def cancel_entries(self, live: bool) -> None:
        for work in self._work.values():
            if work.live == live and work.opening:
                work.asked = "CANCEL"


def wait_for_gap(rule: SmartRule) -> float:
    return rule.patience_s * _WAIT_FOR_GAP
