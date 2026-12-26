"""Extra Dhan accounts that copy the main one (/api/v1/accounts/*)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_account_hub
from app.db.session import get_db_session
from app.providers.dhan_broker import DhanBrokerError
from app.schemas.domain import (
    AccountActionResponse,
    AccountCopySchema,
    AccountPositionsSchema,
    BrokerAccountCreate,
    BrokerAccountSchema,
    BrokerAccountUpdate,
    DhanTokenSaveRequest,
    DhanTotpGenerateRequest,
    FundLimitResponse,
    KillSwitchUnlockRequest,
)
from app.services.accounts import Account, AccountError, AccountHub
from app.services.dhan_auth import DhanAuthError
from app.services.risk_guard import RiskLimitError

router = APIRouter(prefix="/accounts", tags=["accounts"])


@contextmanager
def _readable_errors() -> Iterator[None]:
    try:
        yield
    except (AccountError, DhanAuthError, DhanBrokerError, RiskLimitError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _account(account_id: str, hub: AccountHub = Depends(get_account_hub)) -> Account:
    try:
        return hub.get(account_id)
    except AccountError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("", response_model=list[BrokerAccountSchema])
async def list_accounts(hub: AccountHub = Depends(get_account_hub)) -> list[BrokerAccountSchema]:
    try:
        hub.check_loaded()
    except AccountError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    await hub.refresh_waiting()
    return [hub.describe(a) for a in hub.accounts.values()]


@router.post("", response_model=BrokerAccountSchema, status_code=201)
async def add_account(
    req: BrokerAccountCreate,
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
) -> BrokerAccountSchema:
    with _readable_errors():
        return hub.describe(await hub.add(session, req))


@router.post("/renew-tokens", response_model=AccountActionResponse)
async def renew_tokens(
    session: AsyncSession = Depends(get_db_session), hub: AccountHub = Depends(get_account_hub)
) -> AccountActionResponse:
    """Extend every login by a day, the main account's included."""
    return AccountActionResponse(accounts=await hub.renew_all(session))


@router.patch("/{account_id}", response_model=BrokerAccountSchema)
async def change_account(
    req: BrokerAccountUpdate,
    account: Account = Depends(_account),
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
) -> BrokerAccountSchema:
    with _readable_errors():
        await hub.update(session, account, req)
    return hub.describe(account)


@router.delete("/{account_id}", status_code=204)
async def remove_account(
    account: Account = Depends(_account),
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
) -> None:
    with _readable_errors():
        await hub.remove(session, account)


@router.post("/{account_id}/token", response_model=BrokerAccountSchema)
async def save_account_token(
    req: DhanTokenSaveRequest,
    account: Account = Depends(_account),
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
) -> BrokerAccountSchema:
    with _readable_errors():
        await account.tokens.validate_and_save_token(session, req.client_id, req.access_token)
    return hub.describe(account)


@router.post("/{account_id}/generate-totp", response_model=BrokerAccountSchema)
async def generate_account_token(
    req: DhanTotpGenerateRequest,
    account: Account = Depends(_account),
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
) -> BrokerAccountSchema:
    with _readable_errors():
        await account.tokens.generate_totp_token(session, req.client_id, req.pin, req.totp)
    return hub.describe(account)


@router.get("/{account_id}/funds", response_model=FundLimitResponse)
async def account_funds(account: Account = Depends(_account)) -> FundLimitResponse:
    with _readable_errors():
        return await account.broker.fetch_fund_limits("LIVE")


@router.get("/{account_id}/positions", response_model=AccountPositionsSchema)
async def account_positions(
    live: bool, account: Account = Depends(_account), hub: AccountHub = Depends(get_account_hub)
) -> AccountPositionsSchema:
    with _readable_errors():
        return await hub.positions(account, live)


@router.post("/{account_id}/close", response_model=AccountCopySchema)
async def close_account_trades(
    live: bool, account: Account = Depends(_account), hub: AccountHub = Depends(get_account_hub)
) -> AccountCopySchema:
    """Close what this app opened in one account. The owner's own trades are left alone."""
    with _readable_errors():
        return await hub.close_copied(account, live)


@router.post("/{account_id}/stop", response_model=AccountCopySchema)
async def stop_account(
    account: Account = Depends(_account), hub: AccountHub = Depends(get_account_hub)
) -> AccountCopySchema:
    """Block one account and close everything in it. The others carry on."""
    return await hub.stop(account)


@router.post("/{account_id}/unlock", response_model=BrokerAccountSchema)
async def unlock_account(
    req: KillSwitchUnlockRequest,
    account: Account = Depends(_account),
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
) -> BrokerAccountSchema:
    with _readable_errors():
        await account.guard.unlock_kill_switch(session, req.confirmation_text)
    return hub.describe(account)
