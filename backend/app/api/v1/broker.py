"""DhanHQ daily API token & live orderbook/positions/funds endpoints (/api/v1/broker/dhan/*)."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_account_hub, get_dhan_broker, get_risk_guard, get_token_manager
from app.core.config import get_settings
from app.db.session import AsyncSessionLocal, get_db_session
from app.providers.dhan_broker import DhanBrokerError, DhanExecutionProvider
from app.schemas.domain import (
    BrokerActionResponse,
    BrokerOrderRecordSchema,
    BrokerPositionRecordSchema,
    BrokerReconcileResponse,
    DhanStatusResponse,
    DhanTokenSaveRequest,
    DhanTotpGenerateRequest,
    FundLimitResponse,
    ModifyBrokerOrderRequest,
)
from app.services.accounts import AccountHub
from app.services.dhan_auth import DhanAuthError, DhanTokenManager
from app.services.parquet_persistence import save_parquet_dir_to_db
from app.services.recent_nifty_sync import ensure_recent_nifty_parquet
from app.services.risk_guard import RiskGuardService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/broker/dhan", tags=["broker"])


def _resolve_env(
    requested: Literal["SANDBOX", "LIVE"] | None, risk_guard: RiskGuardService
) -> Literal["SANDBOX", "LIVE"]:
    if requested is not None:
        return requested
    return "SANDBOX" if risk_guard.active_execution_mode == "DHAN_SANDBOX" else "LIVE"


@router.get("/status", response_model=DhanStatusResponse)
async def get_dhan_status(
    manager: DhanTokenManager = Depends(get_token_manager),
) -> DhanStatusResponse:
    return manager.get_status()


async def _sync_recent_nifty(client_id: str, access_token: str) -> None:
    parquet_dir = get_settings().parquet_data_dir
    if await ensure_recent_nifty_parquet(parquet_dir, client_id, access_token) > 0:
        try:
            async with AsyncSessionLocal() as session:
                await save_parquet_dir_to_db(session, parquet_dir, symbol_filter="NIFTY")
        except (OSError, SQLAlchemyError) as exc:
            logger.warning("Could not back up recent NIFTY prices: %s", exc.__class__.__name__)


def _schedule_recent_nifty_sync(manager: DhanTokenManager) -> None:
    if manager.has_live_credentials():
        asyncio.create_task(
            _sync_recent_nifty(str(manager.client_id or ""), str(manager.access_token or ""))
        )


@router.post("/token", response_model=DhanStatusResponse)
async def save_dhan_token(
    req: DhanTokenSaveRequest,
    session: AsyncSession = Depends(get_db_session),
    manager: DhanTokenManager = Depends(get_token_manager),
    hub: AccountHub = Depends(get_account_hub),
) -> DhanStatusResponse:
    try:
        await hub.note_main_holdings(session)
        status = await manager.validate_and_save_token(
            session=session,
            client_id=req.client_id,
            access_token=req.access_token,
        )
        _schedule_recent_nifty_sync(manager)
        return status
    except DhanAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/renew", response_model=DhanStatusResponse)
async def renew_dhan_token(
    session: AsyncSession = Depends(get_db_session),
    manager: DhanTokenManager = Depends(get_token_manager),
) -> DhanStatusResponse:
    try:
        status = await manager.renew_active_token(session=session)
        _schedule_recent_nifty_sync(manager)
        return status
    except DhanAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/generate-totp", response_model=DhanStatusResponse)
async def generate_dhan_totp_token(
    req: DhanTotpGenerateRequest,
    session: AsyncSession = Depends(get_db_session),
    manager: DhanTokenManager = Depends(get_token_manager),
    hub: AccountHub = Depends(get_account_hub),
) -> DhanStatusResponse:
    try:
        await hub.note_main_holdings(session)
        status = await manager.generate_totp_token(
            session=session,
            client_id=req.client_id,
            pin=req.pin,
            totp=req.totp,
        )
        _schedule_recent_nifty_sync(manager)
        return status
    except DhanAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/disconnect", response_model=DhanStatusResponse)
async def disconnect_dhan(
    session: AsyncSession = Depends(get_db_session),
    manager: DhanTokenManager = Depends(get_token_manager),
    risk_guard: RiskGuardService = Depends(get_risk_guard),
) -> DhanStatusResponse:
    """Stop using Dhan. New real orders are blocked; the loss limit keeps watching open trades."""
    status = await manager.disconnect_to_mock()
    if risk_guard.active_execution_mode in ("DHAN_LIVE", "DHAN_SANDBOX"):
        await risk_guard.switch_execution_mode(session, "PAPER_LIVE", confirmed=True)
    return status


@router.get("/funds", response_model=FundLimitResponse)
async def get_dhan_funds(
    env: Literal["SANDBOX", "LIVE"] | None = Query(default=None),
    dhan_broker: DhanExecutionProvider = Depends(get_dhan_broker),
    risk_guard: RiskGuardService = Depends(get_risk_guard),
) -> FundLimitResponse:
    resolved_env = _resolve_env(env, risk_guard)
    try:
        return await dhan_broker.fetch_fund_limits(resolved_env)
    except (DhanAuthError, DhanBrokerError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/orders", response_model=list[BrokerOrderRecordSchema])
async def get_dhan_orderbook(
    env: Literal["SANDBOX", "LIVE"] | None = Query(default=None),
    dhan_broker: DhanExecutionProvider = Depends(get_dhan_broker),
    risk_guard: RiskGuardService = Depends(get_risk_guard),
) -> list[BrokerOrderRecordSchema]:
    resolved_env = _resolve_env(env, risk_guard)
    try:
        return await dhan_broker.fetch_orders(resolved_env)
    except (DhanAuthError, DhanBrokerError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/positions", response_model=list[BrokerPositionRecordSchema])
async def get_dhan_positions(
    env: Literal["SANDBOX", "LIVE"] | None = Query(default=None),
    dhan_broker: DhanExecutionProvider = Depends(get_dhan_broker),
    risk_guard: RiskGuardService = Depends(get_risk_guard),
) -> list[BrokerPositionRecordSchema]:
    resolved_env = _resolve_env(env, risk_guard)
    try:
        return await dhan_broker.fetch_positions(resolved_env)
    except (DhanAuthError, DhanBrokerError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/reconcile", response_model=BrokerReconcileResponse)
async def reconcile_dhan_orders(
    env: Literal["SANDBOX", "LIVE"] | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    dhan_broker: DhanExecutionProvider = Depends(get_dhan_broker),
    risk_guard: RiskGuardService = Depends(get_risk_guard),
) -> BrokerReconcileResponse:
    resolved_env = _resolve_env(env, risk_guard)
    try:
        return await dhan_broker.reconcile_orders(session, resolved_env)
    except (DhanAuthError, DhanBrokerError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/orders/{order_id}", response_model=BrokerActionResponse)
async def cancel_dhan_order(
    order_id: str = Path(pattern=r"^[A-Za-z0-9-]{1,40}$"),
    env: Literal["SANDBOX", "LIVE"] | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    dhan_broker: DhanExecutionProvider = Depends(get_dhan_broker),
    risk_guard: RiskGuardService = Depends(get_risk_guard),
    hub: AccountHub = Depends(get_account_hub),
) -> BrokerActionResponse:
    resolved = _resolve_env(env, risk_guard)
    try:
        result = await dhan_broker.cancel_order(resolved, order_id)
        if resolved == "LIVE":
            result.accounts = await hub.follow(session, order_id, None, None)
        return result
    except (DhanAuthError, DhanBrokerError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/orders/{order_id}", response_model=BrokerActionResponse)
async def modify_dhan_order(
    req: ModifyBrokerOrderRequest,
    order_id: str = Path(pattern=r"^[A-Za-z0-9-]{1,40}$"),
    env: Literal["SANDBOX", "LIVE"] | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    dhan_broker: DhanExecutionProvider = Depends(get_dhan_broker),
    risk_guard: RiskGuardService = Depends(get_risk_guard),
    hub: AccountHub = Depends(get_account_hub),
) -> BrokerActionResponse:
    if risk_guard.daily_kill_switch_active:
        raise HTTPException(status_code=403, detail="Kill switch is on. Unlock it first.")
    resolved = _resolve_env(env, risk_guard)
    try:
        result = await dhan_broker.modify_order(resolved, order_id, req.price, req.quantity)
        if resolved == "LIVE":
            result.accounts = await hub.follow(session, order_id, req.price, req.quantity)
        return result
    except (DhanAuthError, DhanBrokerError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/broker-loss-limit")
async def set_broker_loss_limit(
    dhan_broker: DhanExecutionProvider = Depends(get_dhan_broker),
    risk_guard: RiskGuardService = Depends(get_risk_guard),
) -> dict[str, str]:
    """Copy today's max loss to Dhan's own P&L exit, which works even if this server is asleep."""
    if risk_guard.daily_max_loss_inr <= 0:
        raise HTTPException(status_code=400, detail="Set a daily max loss first.")
    try:
        status = await dhan_broker.configure_pnl_exit("LIVE", risk_guard.daily_max_loss_inr)
    except (DhanAuthError, DhanBrokerError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": status}
