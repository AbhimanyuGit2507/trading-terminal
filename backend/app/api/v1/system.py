"""System utilities for SEBI Static-IP deployment checks (/api/v1/system/*)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter

from app.core.config import get_settings
from app.schemas.domain import ClientLogEventRequest, ClientLogEventResponse, EgressIpResponse

router = APIRouter(prefix="/system", tags=["system"])
ui_logger = logging.getLogger("app.ui")


@router.get("/egress-ip", response_model=EgressIpResponse)
async def get_egress_ip() -> EgressIpResponse:
    settings = get_settings()
    now_utc = datetime.now(UTC)
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(settings.egress_ip_check_url)
            resp.raise_for_status()
            data = resp.json()
            ip = str(data.get("ip") or "").strip() or None
            return EgressIpResponse(
                public_ip=ip,
                provider="api.ipify.org",
                checked_at=now_utc,
                error=None if ip else "Empty IP returned",
            )
    except (httpx.HTTPError, ValueError) as exc:
        return EgressIpResponse(
            public_ip=None,
            provider="api.ipify.org",
            checked_at=now_utc,
            error=str(exc),
        )


@router.post("/client-log", response_model=ClientLogEventResponse)
async def ingest_client_log(req: ClientLogEventRequest) -> ClientLogEventResponse:
    """Bridge key browser events & uncaught errors into the unified backend terminal log."""
    meta_str = f" | meta={req.meta}" if req.meta else ""
    text = f"[{req.scope}] {req.message}{meta_str}"
    if req.level == "error":
        ui_logger.error(text)
    elif req.level == "warn":
        ui_logger.warning(text)
    elif req.level == "debug":
        ui_logger.debug(text)
    else:
        ui_logger.info(text)
    return ClientLogEventResponse(accepted=True)

