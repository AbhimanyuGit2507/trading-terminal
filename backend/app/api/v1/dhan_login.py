"""Logging in to Dhan from a QR code (/api/v1/dhan-login/*). `main` is the main account."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_account_hub, get_qr_logins, get_token_manager
from app.api.v1.broker import schedule_recent_nifty_sync
from app.db.session import get_db_session
from app.schemas.domain import (
    DhanQrReturnRequest,
    DhanQrReturnResponse,
    DhanQrStartRequest,
    DhanQrStartResponse,
    DhanQrStatusResponse,
)
from app.services.accounts import AccountError, AccountHub
from app.services.dhan_auth import DhanAuthError, DhanTokenManager
from app.services.dhan_login import EXPIRED, DhanQrLogins

router = APIRouter(prefix="/dhan-login", tags=["dhan-login"])

MAIN = "main"


def _tokens(
    account: str,
    hub: AccountHub = Depends(get_account_hub),
    main: DhanTokenManager = Depends(get_token_manager),
) -> DhanTokenManager:
    if account == MAIN:
        return main
    try:
        return hub.get(account).tokens
    except AccountError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/return", response_model=DhanQrReturnResponse)
async def come_back_from_dhan(
    req: DhanQrReturnRequest,
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
    main: DhanTokenManager = Depends(get_token_manager),
    logins: DhanQrLogins = Depends(get_qr_logins),
) -> DhanQrReturnResponse:
    """The only call here without the passcode: the phone that scanned the code doesn't have it."""
    try:
        tokens = main if req.account == MAIN else hub.get(req.account).tokens
    except AccountError:
        raise HTTPException(status_code=400, detail=EXPIRED) from None

    async def save(client_id: str, token: str) -> Any:
        if tokens is main:
            await hub.note_main_holdings(session)
        return await tokens.validate_and_save_token(session, client_id, token)

    try:
        await logins.finish(tokens.slot, req.token_id, save)
    except DhanAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if tokens is main:
        schedule_recent_nifty_sync(main)
    return DhanQrReturnResponse(connected=True)


@router.post("/{account}/start", response_model=DhanQrStartResponse)
async def start_login(
    req: DhanQrStartRequest,
    tokens: DhanTokenManager = Depends(_tokens),
    session: AsyncSession = Depends(get_db_session),
    logins: DhanQrLogins = Depends(get_qr_logins),
) -> DhanQrStartResponse:
    try:
        return await logins.start(session, tokens.slot, req.client_id, req.api_key, req.api_secret)
    except DhanAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{account}", response_model=DhanQrStatusResponse)
async def login_status(
    tokens: DhanTokenManager = Depends(_tokens),
    session: AsyncSession = Depends(get_db_session),
    logins: DhanQrLogins = Depends(get_qr_logins),
) -> DhanQrStatusResponse:
    return await logins.status(session, tokens.slot)


@router.delete("/{account}", status_code=204)
async def forget_key(
    tokens: DhanTokenManager = Depends(_tokens),
    session: AsyncSession = Depends(get_db_session),
    logins: DhanQrLogins = Depends(get_qr_logins),
) -> None:
    await logins.forget(session, tokens.slot)
