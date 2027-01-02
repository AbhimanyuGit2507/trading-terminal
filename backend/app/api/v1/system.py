"""System utilities for SEBI Static-IP deployment checks (/api/v1/system/*)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.network import create_dhan_httpx_client
from app.core.security import (
    auth_rate_limiter,
    get_client_ip,
    is_auth_required,
    redact_secrets,
    verify_terminal_key,
)
from app.db.session import get_db_session
from app.schemas.domain import (
    AuthStatusResponse,
    AuthVerifyRequest,
    AuthVerifyResponse,
    ClientLogEventRequest,
    ClientLogEventResponse,
    EgressIpResponse,
)
from app.services.market_schedule import get_market_schedule, run_daily_auto_ingest

router = APIRouter(prefix="/system", tags=["system"])
ui_logger = logging.getLogger("app.ui")


@router.get("/auth-status", response_model=AuthStatusResponse)
async def get_auth_status() -> AuthStatusResponse:
    settings = get_settings()
    return AuthStatusResponse(
        auth_required=is_auth_required(),
        environment=settings.environment,
    )


@router.post("/auth-verify", response_model=AuthVerifyResponse)
async def verify_auth(req: AuthVerifyRequest, request: Request) -> AuthVerifyResponse:
    client_ip = get_client_ip(request)
    known = verify_terminal_key(req.key)
    if not known and auth_rate_limiter.is_blocked(client_ip):
        raise HTTPException(
            status_code=429,
            detail="Too many invalid passcode attempts. Wait 60 seconds and retry.",
        )
    if not known:
        auth_rate_limiter.record_failure(client_ip, req.key)
        raise HTTPException(status_code=401, detail="Invalid terminal passcode")
    auth_rate_limiter.reset(client_ip)
    return AuthVerifyResponse(authenticated=True)


@router.get("/egress-ip", response_model=EgressIpResponse)
async def get_egress_ip() -> EgressIpResponse:
    settings = get_settings()
    now_utc = datetime.now(UTC)
    proxy_url, proxy_err = settings.egress_proxy_status()
    provider_label = "api64.ipify.org (via static proxy)" if proxy_url else "api64.ipify.org"
    if proxy_err:
        return EgressIpResponse(
            public_ip=None,
            provider="static-egress-proxy",
            checked_at=now_utc,
            error=proxy_err,
        )
    try:
        async with create_dhan_httpx_client(strict=True, timeout=8.0) as client:
            resp = await client.get(settings.egress_ip_check_url)
            resp.raise_for_status()
            data = resp.json()
            ip = str(data.get("ip") or "").strip() or None
            mismatch_err: str | None = None
            expected = settings.static_egress_expected_ip.strip()
            if ip and expected and ip != expected:
                mismatch_err = f"Expected {expected}, got {ip}"
            return EgressIpResponse(
                public_ip=ip,
                provider=provider_label,
                checked_at=now_utc,
                error=mismatch_err if mismatch_err else (None if ip else "Empty IP returned"),
            )
    except (httpx.HTTPError, ValueError) as exc:
        return EgressIpResponse(
            public_ip=None,
            provider=provider_label,
            checked_at=now_utc,
            error=redact_secrets(str(exc)),
        )


@router.post("/client-log", response_model=ClientLogEventResponse)
async def ingest_client_log(req: ClientLogEventRequest) -> ClientLogEventResponse:
    """Bridge key browser events & uncaught errors into the unified backend terminal log."""
    safe_scope = redact_secrets(req.scope)[:32]
    safe_msg = redact_secrets(req.message)[:1000]
    meta_str = ""
    if req.meta:
        try:
            serialized = json.dumps(req.meta, default=str)[:2048]
        except (TypeError, ValueError):
            serialized = "{}"
        meta_str = f" | meta={redact_secrets(serialized)}"
    text = f"[{safe_scope}] {safe_msg}{meta_str}"
    if req.level == "error":
        ui_logger.error(text)
    elif req.level == "warn":
        ui_logger.warning(text)
    elif req.level == "debug":
        ui_logger.debug(text)
    else:
        ui_logger.info(text)
    return ClientLogEventResponse(accepted=True)


class MarketScheduleUpdatePayload(BaseModel):
    market_open_ist: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    market_close_ist: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    trading_weekdays: list[int] | None = None
    holidays: list[str] | None = None
    freeze_off_market_hours: bool | None = None
    auto_ingest_enabled: bool | None = None
    auto_ingest_time_ist: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")


@router.get("/market-schedule")
async def get_market_schedule_endpoint() -> dict[str, object]:
    return get_market_schedule().to_dict()


@router.put("/market-schedule")
async def update_market_schedule_endpoint(
    req: MarketScheduleUpdatePayload,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    from app.api.deps import get_market_provider

    sched = get_market_schedule()
    sched.apply_payload(req.model_dump(exclude_none=True))
    await sched.save_to_db(session)
    provider = get_market_provider()
    if hasattr(provider, "_expiry_cache"):
        provider._expiry_cache.clear()
    if hasattr(provider, "_rest_chain_cache"):
        provider._rest_chain_cache.clear()
    return sched.to_dict()


@router.post("/auto-ingest-now")
async def trigger_auto_ingest_now() -> dict[str, object]:
    return await run_daily_auto_ingest(force=True)

