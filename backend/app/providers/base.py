"""Strict Provider Adapter protocols decoupling UI/services from data & broker implementations."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import ExpiryInfo, InstrumentSpec
from app.quant.margin import MarginBreakdown
from app.quant.mock_chain import MockChainData
from app.quant.payoff import PayoffLeg
from app.schemas.domain import (
    BatchOrderRequest,
    ExecutionResultSchema,
    LegQuoteSchema,
    Symbol,
    WsTickFrameSchema,
)


class MarketDataProvider(Protocol):
    async def get_instrument_spec(
        self, symbol: str, as_of: datetime | date | None = None
    ) -> InstrumentSpec: ...

    async def get_expiries(
        self, symbol: str, as_of: datetime | None = None, count: int = 8
    ) -> list[ExpiryInfo]: ...

    async def get_option_chain(
        self, symbol: str, expiry: date | None = None, as_of: datetime | None = None
    ) -> tuple[MockChainData, list[ExpiryInfo]]: ...

    async def get_contract_quotes(
        self, contract_ids: list[str], as_of: datetime | None = None
    ) -> dict[str, LegQuoteSchema]: ...

    async def live_spot(self, symbol: str, now: datetime, within: timedelta = ...) -> float | None:
        """The current price of the index or share, never a stored one."""

    def spot_now(self, symbol: str) -> float | None:
        """The same from the stream alone, at once. None without a fresh one."""

    def sizes(self, contract_id: str) -> tuple[int, int] | None:
        """How much is wanted and offered altogether: (buy, sell). None while not known."""

    async def live_option_chain(self, symbol: str, expiry: date) -> MockChainData | None:
        """Current prices of all strikes, never stored ones."""

    def keep_streaming(self, contract_ids: set[str]) -> None:
        """Contracts whose price is watched on the server, also when no screen is open."""

    def is_streamed(self, contract_ids: list[str]) -> bool:
        """Whether the feed has sent a current price for each of these."""

    async def build_tick_frame(
        self,
        symbol: Symbol,
        chain_expiry: date | None,
        active_contracts: list[str],
        as_of: datetime | None = None,
    ) -> WsTickFrameSchema: ...


class ExecutionProvider(Protocol):
    async def execute_orders(
        self,
        session: AsyncSession,
        req: BatchOrderRequest,
        idempotency_key: UUID,
    ) -> ExecutionResultSchema: ...


class MarginProvider(Protocol):
    async def estimate_margin(
        self,
        legs: list[PayoffLeg],
        spot: float,
        as_of: datetime,
    ) -> MarginBreakdown: ...

