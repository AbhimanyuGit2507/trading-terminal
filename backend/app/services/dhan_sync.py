"""Whether Dhan holds what the app shows. It only looks and compares, and never sends an order.

Dhan gives one net quantity for a contract, so it is compared with everything the app holds in it: the real
legs of all saved strategies and the open real trades of the Intraday page.
"""

from __future__ import annotations

import asyncio
import time as clock_time
from collections.abc import Callable
from datetime import datetime, time, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.calendar import IST
from app.db.models import IntradayTradeModel, LiveOrderModel, StrategyModel
from app.providers.dhan_broker import WORKING_STATUSES, DhanExecutionProvider
from app.schemas.domain import StrategyLegSchema
from app.schemas.guards import DhanSyncSchema, SyncContractSchema, SyncOrderSchema, SyncStatus
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.intraday_base import aware, reason_of
from app.services.strategy_book import REAL

_KEEP_S = 8.0  # several screens ask, Dhan is asked once
_SETTLING = timedelta(seconds=30)  # a fresh fill can take a moment to show in Dhan's positions
_FAILED_FOR = timedelta(minutes=10)
_DONE = ("CLOSED", "FAILED")


async def intraday_open(session: AsyncSession) -> dict[str, int]:
    """What the Intraday page holds with real money: contract -> quantity, below 0 when sold."""
    held: dict[str, int] = {}
    rows = await session.scalars(
        select(IntradayTradeModel).where(
            IntradayTradeModel.trading_mode.in_(REAL), IntradayTradeModel.status.not_in(_DONE)
        )
    )
    for trade in rows:
        quantity = max(0, trade.filled_quantity - trade.closed_quantity - trade.outside_quantity)
        held[trade.contract_id] = held.get(trade.contract_id, 0) + (quantity if trade.side == "BUY" else -quantity)
    return {contract: quantity for contract, quantity in held.items() if quantity}


async def _strategies_open(session: AsyncSession, now: datetime) -> dict[str, int]:
    held: dict[str, int] = {}
    for legs in await session.scalars(select(StrategyModel.legs_json)):
        for raw in legs:
            if raw.get("placed_mode") not in REAL or raw.get("status", "OPEN") != "OPEN":
                continue
            leg = StrategyLegSchema.model_validate(raw)
            if leg.expiry >= now.date():
                quantity = leg.lots * leg.lot_size
                held[leg.contract_id] = held.get(leg.contract_id, 0) + (quantity if leg.side == "BUY" else -quantity)
    return held


def order_status(row: LiveOrderModel) -> tuple[SyncStatus, str]:
    filled, quantity = row.filled_qty or 0, row.quantity
    if row.status == "SUBMITTING":
        return "SENDING", "On its way to Dhan."
    if row.status in WORKING_STATUSES:
        return "WAITING", f"{filled} of {quantity}"
    if row.status == "UNKNOWN":
        return "UNKNOWN", "Dhan has not confirmed this order."
    if row.status in ("TRADED", "FILLED"):
        return "FILLED", ""
    what = {"CANCELLED": "Cancelled", "EXPIRED": "Not filled before the market closed"}.get(row.status, "Refused by Dhan")
    some = f"{filled} of {quantity} filled. " if filled else ""
    return "FAILED", some + (row.oms_error or f"{what}.")


class DhanSync:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        broker: DhanExecutionProvider,
        tokens: DhanTokenManager,
        scrip: DhanScripMaster,
        clock: Callable[[], datetime] = lambda: datetime.now(IST),
    ) -> None:
        self._sessions, self._broker, self._tokens, self._scrip, self._clock = sessions, broker, tokens, scrip, clock
        self._lock = asyncio.Lock()
        self._last: tuple[float, DhanSyncSchema] | None = None
        self._checked_at: datetime | None = None
        self.keep_s = _KEEP_S

    async def state(self) -> DhanSyncSchema:
        async with self._lock:
            now = clock_time.monotonic()
            if self._last is None or now - self._last[0] >= self.keep_s:
                self._last = (now, await self._look())
            return self._last[1]

    async def _look(self) -> DhanSyncSchema:
        now = self._clock()
        connected = bool(self._tokens.client_id and self._tokens.access_token and not self._tokens.token_expired)
        problem = None if connected else "Dhan is not connected."
        at_dhan: dict[str, int] | None = None
        async with self._sessions() as session:
            contracts = set(await self._held(session, now)) | {o.contract_id for o in await self._orders(session, now)}
            if contracts and connected:
                try:
                    async with asyncio.timeout(10):
                        at_dhan = await self._ask(session, contracts)
                    self._checked_at = now
                except (RuntimeError, ValueError, httpx.HTTPError, SQLAlchemyError, OSError) as exc:
                    await session.rollback()
                    problem = f"Dhan does not answer: {reason_of(exc)}"
        async with self._sessions() as session:  # afresh, because asking Dhan may have settled an order
            orders = await self._orders(session, now)
            held = await self._held(session, now)
        by_contract: dict[str, list[LiveOrderModel]] = {}
        for row in orders:
            by_contract.setdefault(row.contract_id, []).append(row)
        return DhanSyncSchema(
            connected=connected,
            problem=problem,
            checked_at=self._checked_at,
            contracts=[
                self._compare(c, held.get(c, 0), at_dhan, by_contract.get(c, []), now, problem)
                for c in sorted(held.keys() | by_contract.keys())
            ],
            orders=[self._show(row) for row in orders],
        )

    @staticmethod
    async def _held(session: AsyncSession, now: datetime) -> dict[str, int]:
        held = await _strategies_open(session, now)
        for contract, quantity in (await intraday_open(session)).items():
            held[contract] = held.get(contract, 0) + quantity
        return held

    @staticmethod
    async def _orders(session: AsyncSession, now: datetime) -> list[LiveOrderModel]:
        """Today's real orders of the main account, newest first."""
        midnight = datetime.combine(now.astimezone(IST).date(), time(), IST)
        rows = await session.scalars(
            select(LiveOrderModel)
            .where(
                LiveOrderModel.account_id.is_(None),
                LiveOrderModel.environment == "LIVE",
                LiveOrderModel.slice_index == 0,
                LiveOrderModel.created_at >= midnight,
            )
            .order_by(LiveOrderModel.created_at.desc())
            .limit(300)
        )
        return list(rows)

    async def _ask(self, session: AsyncSession, contracts: set[str]) -> dict[str, int]:
        await self._broker.know_contracts(session, contracts)
        if await self._broker.has_unsettled_orders(session, "LIVE"):
            positions = (await self._broker.reconcile_orders(session, "LIVE")).positions
        else:
            positions = await self._broker.fetch_positions("LIVE")
        net = {c: 0 for c in contracts if self._knows(c)}
        for position in positions:
            if position.contract_id in net:
                net[position.contract_id] += position.net_qty
        return net

    def _knows(self, contract_id: str) -> bool:
        known = self._scrip.to_dhan(contract_id)
        return known is not None and self._scrip.to_contract(*known) == contract_id

    @staticmethod
    def _compare(
        contract_id: str, ours: int, at_dhan: dict[str, int] | None, orders: list[LiveOrderModel],
        now: datetime, problem: str | None,
    ) -> SyncContractSchema:
        theirs = at_dhan.get(contract_id) if at_dhan is not None else None

        def says(status: SyncStatus, detail: str = "") -> SyncContractSchema:
            return SyncContractSchema(
                contract_id=contract_id, app_quantity=ours, dhan_quantity=theirs, status=status, detail=detail
            )

        states = [order_status(row) for row in orders]
        for wanted in ("SENDING", "UNKNOWN", "WAITING"):
            if (found := next((s for s in states if s[0] == wanted), None)) is not None:
                return says(*found)
        last = orders[0] if orders else None
        if last is not None and last.status in ("REJECTED", "EXPIRED") and now - aware(last.created_at) < _FAILED_FOR:
            return says(*states[0])
        if theirs is None:
            return says("UNKNOWN", problem or "Dhan's list of contracts does not have it.")
        fresh = any(row.filled_qty and now - aware(row.updated_at) < _SETTLING for row in orders)
        if fresh:
            return says("FILLED")
        if theirs == ours:
            return says("IN_SYNC")
        return says("MISMATCH", f"App {_quantity(ours)}, Dhan {_quantity(theirs)}")

    @staticmethod
    def _show(row: LiveOrderModel) -> SyncOrderSchema:
        status, detail = order_status(row)
        return SyncOrderSchema(
            id=str(row.id), press=str(row.metadata_json.get("batch_idempotency_key") or row.idempotency_key),
            strategy_id=row.strategy_id, leg_id=row.metadata_json.get("leg_id"), contract_id=row.contract_id,
            side=row.side, quantity=row.quantity, filled=row.filled_qty or 0,
            price=row.fill_price if row.filled_qty else None, status=status, detail=detail, at=aware(row.created_at),
        )


def _quantity(net: int) -> str:
    return "nothing" if net == 0 else f"{abs(net)} {'bought' if net > 0 else 'sold'}"
