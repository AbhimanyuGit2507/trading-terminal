"""Stop losses, targets and the mode of saved strategies, slippage, and whether Dhan agrees with us."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.domain import OptionSide

GuardMode = Literal["MANUAL", "ASSISTED", "AUTOMATIC"]
LevelUnit = Literal["INR", "PCT"]
LevelKind = Literal["stop", "target"]
# RINGING: asks for an answer. KEPT: answered with "Keep it". REACHED: only shown. EXITING: being closed.
AlertState = Literal["RINGING", "KEPT", "REACHED", "EXITING"]


class GuardLevel(BaseModel):
    """A loss or a profit of the whole strategy, always written as a positive number."""

    value: float = Field(gt=0, le=1_000_000_000)
    unit: LevelUnit = "INR"


class GuardLevelSchema(GuardLevel):
    rupees: float  # the same for both units


class LegLevels(BaseModel):
    """Prices of one option."""

    stop: float | None = Field(default=None, gt=0, le=10_000_000)
    target: float | None = Field(default=None, gt=0, le=10_000_000)


class GuardUpdate(BaseModel):
    """Only what is sent is changed. An empty value takes the level away."""

    mode: GuardMode | None = None
    confirmed: bool = False  # a change of the mode needs it
    stop: GuardLevel | None = None
    target: GuardLevel | None = None
    legs: dict[str, LegLevels] = Field(default_factory=dict, max_length=100)  # by leg_id


class GuardAnswer(BaseModel):
    level: str = Field(max_length=120)  # the id of the alert


class GuardAlertSchema(BaseModel):
    level: str  # "strategy:stop" or "leg:<leg_id>:target"
    kind: LevelKind
    state: AlertState
    leg_id: str | None = None  # empty for the whole strategy
    name: str  # of the option, or of the strategy
    text: str  # such as "Stop loss of ₹120.00 reached, price ₹121.35"
    at: datetime
    message: str | None = None  # what came of it so far


class GuardLegSchema(BaseModel):
    leg_id: str
    contract_id: str
    side: OptionSide
    lots: int
    stop: float | None = None
    target: float | None = None
    at_dhan: bool = False  # Dhan watches the stop and target of a super order


class StrategyGuardSchema(BaseModel):
    strategy_id: UUID
    name: str
    real: bool  # holds real money
    mode: GuardMode
    asks_first: bool  # set to automatic, but automatic orders with real money are off
    stop: GuardLevelSchema | None = None
    target: GuardLevelSchema | None = None
    margin: float | None = None  # what a level in per cent is measured against
    legs: list[GuardLegSchema]
    alerts: list[GuardAlertSchema]
    blind: str | None = None  # why nothing is watched right now, while something should be
    exits: int  # goes up with every exit of the app, so that an open screen reads the strategy again


class GuardsStateSchema(BaseModel):
    automatic_real: bool
    guards: list[StrategyGuardSchema]  # every saved strategy that holds something


class AutomaticRealSchema(BaseModel):
    on: bool


class LegSlippageSchema(BaseModel):
    contract_id: str
    slippage_pct: float


class StrategySlippageSchema(BaseModel):
    strategy_id: UUID
    slippage_pct: float
    legs: list[LegSlippageSchema]


# --- Dhan status ---------------------------------------------------------------------------------

SyncStatus = Literal["SENDING", "WAITING", "FILLED", "IN_SYNC", "FAILED", "MISMATCH", "UNKNOWN"]


class SyncContractSchema(BaseModel):
    """One contract: Dhan gives a single quantity for it, so it is compared with everything the app holds."""

    contract_id: str
    app_quantity: int  # above 0 bought, below 0 sold
    dhan_quantity: int | None = None  # empty while Dhan does not answer
    status: SyncStatus
    detail: str = ""


class SyncOrderSchema(BaseModel):
    """One real order of today in the main account. An order sent in parts is one."""

    id: str
    press: str  # orders sent together share it
    strategy_id: UUID | None = None
    leg_id: str | None = None
    contract_id: str
    side: str
    quantity: int
    filled: int
    price: Decimal | None = None
    status: SyncStatus
    detail: str = ""
    at: datetime


class DhanSyncSchema(BaseModel):
    connected: bool
    problem: str | None = None
    checked_at: datetime | None = None  # when Dhan last answered
    contracts: list[SyncContractSchema]
    orders: list[SyncOrderSchema]
