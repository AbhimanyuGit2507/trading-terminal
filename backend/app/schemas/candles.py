"""Live charts: candles, and the lines drawn on them."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

# [start in unix seconds, open, high, low, close]
CandleBar = tuple[int, float, float, float, float]
_Price = Annotated[float, Field(gt=0, lt=10_000_000, allow_inf_nan=False)]
_Time = Annotated[int, Field(gt=0, lt=100_000_000_000)]


class CandlesResponse(BaseModel):
    symbol: str
    live: bool  # the market is open and Dhan is sending this price
    s5: list[CandleBar]
    m1: list[CandleBar]
    m5: list[CandleBar]


class ChartLineSchema(BaseModel):
    """A ray runs from its point to the right. A trend line goes through two points."""

    id: str = Field(min_length=1, max_length=40)
    kind: Literal["RAY", "TREND"]
    t1: _Time
    p1: _Price
    t2: _Time | None = None
    p2: _Price | None = None

    @model_validator(mode="after")
    def _two_points(self) -> ChartLineSchema:
        if self.kind == "TREND" and (self.t2 is None or self.p2 is None):
            raise ValueError("A trend line needs two points.")
        return self


class ChartLinesSchema(BaseModel):
    lines: list[ChartLineSchema] = Field(default_factory=list, max_length=40)
    locked: bool = False
