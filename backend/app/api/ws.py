"""Unified WebSocket tick stream (/api/v1/ws/stream)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from datetime import date

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from app.api.deps import get_market_provider
from app.core.config import get_settings
from app.core.security import (
    auth_rate_limiter,
    get_client_ip,
    is_auth_required,
    verify_terminal_key,
)
from app.providers.base import MarketDataProvider
from app.schemas.domain import IndexSymbol, WsSubscribeMessage, WsTickFrameSchema

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ws"])


def _origin_allowed(origin: str | None, allowed_origins: list[str]) -> bool:
    if not origin:
        return True
    cleaned = origin.strip().rstrip("/")
    return cleaned in {o.strip().rstrip("/") for o in allowed_origins}


@router.websocket("/ws/stream")
async def websocket_stream(
    websocket: WebSocket,
    interval_ms: int | None = Query(default=None, ge=20, le=5000),
    token: str | None = Query(default=None),
    provider: MarketDataProvider = Depends(get_market_provider),
) -> None:
    settings = get_settings()
    origin = websocket.headers.get("origin")
    if not _origin_allowed(origin, settings.cors_origins):
        logger.warning("WS rejected disallowed Origin=%s", origin)
        await websocket.close(code=1008, reason="Origin not allowed")
        return

    client_host = get_client_ip(websocket)
    await websocket.accept()

    authenticated = not is_auth_required()
    if not authenticated:
        header_token = websocket.headers.get("x-terminal-key") or token
        if header_token is not None and not verify_terminal_key(header_token) and auth_rate_limiter.is_blocked(client_host):
            await websocket.send_json(
                WsTickFrameSchema(type="error", message="Too many failed auth attempts").model_dump(mode="json")
            )
            await websocket.close(code=4401, reason="Rate limited")
            return
        if header_token is not None:
            if verify_terminal_key(header_token):
                auth_rate_limiter.reset(client_host)
                authenticated = True
            else:
                auth_rate_limiter.record_failure(client_host, header_token)
                await websocket.send_json(
                    WsTickFrameSchema(type="error", message="Unauthorized").model_dump(mode="json")
                )
                await websocket.close(code=4401, reason="Unauthorized")
                return

    cadence_sec = (interval_ms if interval_ms is not None else settings.ws_tick_interval_ms) / 1000.0
    logger.info("WS connected from %s (cadence=%.0fms, authed=%s)", client_host, cadence_sec * 1000.0, authenticated)

    state: dict[str, object] = {
        "subscribed": False,
        "symbol": "NIFTY",
        "chain_expiry": None,
        "active_contracts": [],
    }
    sub_event = asyncio.Event()
    sub_wake_event = asyncio.Event()

    async def _push_once() -> None:
        sym: IndexSymbol = state["symbol"]  # type: ignore[assignment]
        exp: date | None = state["chain_expiry"]  # type: ignore[assignment]
        contracts: list[str] = list(state["active_contracts"])  # type: ignore[arg-type]
        frame = await provider.build_tick_frame(
            symbol=sym,
            chain_expiry=exp,
            active_contracts=contracts,
        )
        await websocket.send_json(frame.model_dump(mode="json"))

    async def _sender_loop() -> None:
        from datetime import datetime

        from app.core.calendar import IST
        from app.services.market_schedule import get_market_schedule

        last_closed_sub_key: tuple[object, object, tuple[str, ...]] | None = None
        try:
            while True:
                await sub_event.wait()
                while state["subscribed"]:
                    sub_wake_event.clear()
                    sched = get_market_schedule()
                    is_open, _ = sched.is_market_open_at(datetime.now(IST))
                    frozen = sched.freeze_off_market_hours and not is_open
                    cur_key = (
                        state["symbol"],
                        state["chain_expiry"],
                        tuple(state["active_contracts"]),  # type: ignore[arg-type]
                    )
                    if not frozen or last_closed_sub_key != cur_key:
                        try:
                            await _push_once()
                            last_closed_sub_key = cur_key if frozen else None
                        except (WebSocketDisconnect, RuntimeError):
                            return
                        except (ValueError, KeyError, TypeError, OSError) as exc:
                            logger.warning("WS tick build error (%s): %s", client_host, exc)
                            with suppress(WebSocketDisconnect, RuntimeError):
                                await websocket.send_json(
                                    WsTickFrameSchema(type="error", message="Live feed tick error").model_dump(mode="json")
                                )
                    timeout = 5.0 if frozen else cadence_sec
                    with suppress(TimeoutError):
                        await asyncio.wait_for(sub_wake_event.wait(), timeout=timeout)
                last_closed_sub_key = None
        except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
            return

    sender_task = asyncio.create_task(_sender_loop())
    try:
        if not authenticated:
            try:
                raw_auth = await asyncio.wait_for(websocket.receive_json(), timeout=5.0)
                auth_msg = WsSubscribeMessage.model_validate(raw_auth)
            except (TimeoutError, ValidationError, WebSocketDisconnect, RuntimeError, ValueError):
                await websocket.close(code=4401, reason="Authentication required")
                return
            if auth_msg.action != "auth" or not verify_terminal_key(auth_msg.token):
                if auth_msg.token:
                    auth_rate_limiter.record_failure(client_host, auth_msg.token)
                await websocket.send_json(
                    WsTickFrameSchema(type="error", message="Unauthorized").model_dump(mode="json")
                )
                await websocket.close(code=4401, reason="Unauthorized")
                return
            auth_rate_limiter.reset(client_host)
            authenticated = True
            await websocket.send_json(WsTickFrameSchema(type="pong").model_dump(mode="json"))

        while True:
            raw = await websocket.receive_json()
            try:
                msg = WsSubscribeMessage.model_validate(raw)
            except ValidationError as exc:
                err_frame = WsTickFrameSchema(type="error", message=str(exc))
                await websocket.send_json(err_frame.model_dump(mode="json"))
                continue

            if msg.action == "ping" or msg.action == "auth":
                await websocket.send_json(WsTickFrameSchema(type="pong").model_dump(mode="json"))
            elif msg.action == "subscribe":
                state["symbol"] = msg.symbol
                state["chain_expiry"] = msg.chain_expiry
                state["active_contracts"] = msg.active_contracts
                state["subscribed"] = True
                sub_event.set()
                sub_wake_event.set()
                logger.info(
                    "WS subscribe symbol=%s expiry=%s active_contracts=%d",
                    msg.symbol,
                    msg.chain_expiry,
                    len(msg.active_contracts),
                )
            elif msg.action == "unsubscribe":
                state["subscribed"] = False
                sub_event.clear()
                logger.info("WS unsubscribed (%s)", client_host)
    except WebSocketDisconnect:
        logger.info("WS disconnected (%s)", client_host)
    finally:
        sender_task.cancel()
        with suppress(asyncio.CancelledError):
            await sender_task

