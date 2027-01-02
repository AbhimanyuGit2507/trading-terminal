"""What the big buttons would do right now, and what was learned about sending orders."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from app.schemas.domain import OptionSide

Decision = Literal["FAST", "WAIT", "NORMAL"]


class ReadyLegSchema(BaseModel):
    contract_id: str
    name: str
    side: OptionSide
    lots: int
    closes: bool  # of the other direction, done first
    bid: float | None
    ask: float | None
    gap: float | None
    fair: float | None  # its price lately, moved along with the index
    first_price: float | None
    limit_price: float | None  # a new trade never goes beyond this
    decision: Decision | None


class ReadyPlanSchema(BaseModel):
    text: str  # one line under the button
    legs: list[ReadyLegSchema]
    decision: Decision | None = None  # shown and recorded; the order takes the normal steps
    notes: list[str] = []
    margin: float | None = None  # of everything of the strategy after the press
    enough: bool | None = None  # empty: not known
    possible: bool = True


class ReadySchema(BaseModel):
    at: datetime
    live: bool  # False: the market is closed, these are the last prices
    spot: float | None
    move_5s: float | None
    move_30s: float | None
    plans: dict[Literal["UP", "DOWN", "SIDEWAYS"], ReadyPlanSchema]


class WayCosts(BaseModel):
    """Average slippage in % of the option's price. Above 0: lost."""

    cases: int
    fast: float
    normal: float
    wait: float


class PracticeGroup(WayCosts):
    gap: Literal["narrow", "middle", "wide"]
    move: Literal["against", "calm", "with"]


class PracticeSchema(BaseModel):
    days: int
    first_day: date | None
    last_day: date | None
    total: WayCosts | None
    groups: list[PracticeGroup]
    real_orders: int
    real_slippage: float | None  # of the real orders of the same days
    paper_orders: int
    paper_slippage: float | None
