"""Alert history, Telegram connection and price alerts (/api/v1/alerts/*)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_notifier
from app.core.contracts import parse_contract_id
from app.db.models import AlertModel, PriceAlertModel
from app.db.session import get_db_session
from app.schemas.domain import (
    AlertSchema,
    AlertSettingsSchema,
    AlertSettingsUpdate,
    PriceAlertCreate,
    PriceAlertSchema,
    TelegramTokenRequest,
)
from app.services.discipline_guard import load_rules
from app.services.notifier import (
    Notifier,
    TelegramConfig,
    TelegramError,
    load_config,
    save_config,
)

router = APIRouter(prefix="/alerts", tags=["alerts"])

_MAX_PRICE_ALERTS = 50


@router.get("", response_model=list[AlertSchema])
async def list_alerts(
    limit: int = Query(default=50, ge=1, le=200), session: AsyncSession = Depends(get_db_session)
) -> list[AlertSchema]:
    rows = await session.scalars(select(AlertModel).order_by(AlertModel.at.desc()).limit(limit))
    return [AlertSchema.model_validate(row, from_attributes=True) for row in rows]


_NO_LONGER = "This bot is being disconnected, so you no longer approve large orders."


async def _tell_approver(
    session: AsyncSession, notifier: Notifier, config: TelegramConfig, message: str
) -> None:
    """Quietly removing the approver would defeat the point of having one."""
    if not config.token or config.approver is None:
        return
    try:
        await notifier.telegram.send(config.token, config.approver, message)
    except TelegramError as exc:
        rules = (await load_rules(session)).rules
        if rules.enabled and rules.approval_over_lots is not None:
            raise HTTPException(
                status_code=400,
                detail="Nothing was changed, because the person who approves large orders could not be told. "
                f"{exc} To go on without them, turn that rule off first; it ends tomorrow.",
            ) from exc


@router.get("/settings", response_model=AlertSettingsSchema)
async def get_alert_settings(session: AsyncSession = Depends(get_db_session)) -> AlertSettingsSchema:
    return (await load_config(session)).public()


@router.put("/settings", response_model=AlertSettingsSchema)
async def update_alert_settings(
    req: AlertSettingsUpdate,
    session: AsyncSession = Depends(get_db_session),
    notifier: Notifier = Depends(get_notifier),
) -> AlertSettingsSchema:
    config = await load_config(session)
    if req.muted is not None:
        config.muted = sorted(set(req.muted))
    if req.paused is not None:
        config.paused = req.paused
    if req.approver is not None:
        chat_id = next((c for c, name in config.chats.items() if name == req.approver), None)
        if chat_id is None or chat_id.startswith("-"):
            raise HTTPException(status_code=400, detail="Choose one person, not a group, as the approver.")
        if config.approver != chat_id:
            await _tell_approver(
                session, notifier, config, f"{req.approver} now approves large orders instead of you."
            )
        config.approver = chat_id
    await save_config(session, config)
    notifier.use(config)
    return config.public()


@router.post("/telegram", response_model=AlertSettingsSchema)
async def connect_telegram(
    req: TelegramTokenRequest,
    session: AsyncSession = Depends(get_db_session),
    notifier: Notifier = Depends(get_notifier),
) -> AlertSettingsSchema:
    """Save a bot token after checking it with Telegram. It is stored encrypted and never returned."""
    config = await load_config(session)
    try:
        name = await notifier.telegram.bot_name(req.token)
    except TelegramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    same_bot = config.token == req.token
    if not same_bot:
        await _tell_approver(session, notifier, config, _NO_LONGER)
    config = TelegramConfig(
        req.token,
        name,
        config.chats if same_bot else {},
        config.muted,
        config.approver if same_bot else None,
        config.paused,
    )
    try:
        await save_config(session, config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return config.public()


@router.post("/telegram/people", response_model=AlertSettingsSchema)
async def find_people(
    session: AsyncSession = Depends(get_db_session), notifier: Notifier = Depends(get_notifier)
) -> AlertSettingsSchema:
    """Add everyone who has written to the bot in the last day, and send them a hello."""
    config = await load_config(session)
    if not config.token:
        raise HTTPException(status_code=400, detail="Connect your Telegram bot first.")
    try:
        found = await notifier.telegram.recent_chats(config.token)
        new = {cid: name for cid, name in found.items() if cid not in config.chats}
        for chat_id in new:
            await notifier.telegram.send(
                config.token, chat_id, "Connected. Your trading alerts will arrive here."
            )
    except TelegramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not new:
        raise HTTPException(
            status_code=404,
            detail=f"No new message found. Open @{config.bot_name} in Telegram, press Start, then try again.",
        )
    config.chats |= new
    await save_config(session, config)
    return config.public()


@router.post("/telegram/test", status_code=204)
async def send_test(
    session: AsyncSession = Depends(get_db_session), notifier: Notifier = Depends(get_notifier)
) -> Response:
    config = await load_config(session)
    if not config.token or not config.chats:
        raise HTTPException(status_code=400, detail="Connect your Telegram bot first.")
    try:
        for chat_id in config.chats:
            await notifier.telegram.send(config.token, chat_id, "Test alert. Everything works.")
    except TelegramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(status_code=204)


@router.delete("/telegram", response_model=AlertSettingsSchema)
async def disconnect_telegram(
    session: AsyncSession = Depends(get_db_session), notifier: Notifier = Depends(get_notifier)
) -> AlertSettingsSchema:
    config = await load_config(session)
    await _tell_approver(session, notifier, config, _NO_LONGER)
    config = TelegramConfig(muted=config.muted, paused=config.paused)
    await save_config(session, config)
    return config.public()


@router.get("/prices", response_model=list[PriceAlertSchema])
async def list_price_alerts(session: AsyncSession = Depends(get_db_session)) -> list[PriceAlertSchema]:
    rows = await session.scalars(select(PriceAlertModel).order_by(PriceAlertModel.created_at.desc()))
    return [PriceAlertSchema.model_validate(row, from_attributes=True) for row in rows]


@router.post("/prices", response_model=PriceAlertSchema, status_code=201)
async def create_price_alert(
    req: PriceAlertCreate, session: AsyncSession = Depends(get_db_session)
) -> PriceAlertSchema:
    for contract_id in req.contract_ids:
        try:
            parse_contract_id(contract_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    waiting = await session.scalar(
        select(func.count(PriceAlertModel.id)).where(PriceAlertModel.triggered_at.is_(None))
    )
    if (waiting or 0) >= _MAX_PRICE_ALERTS:
        raise HTTPException(status_code=409, detail=f"You already have {waiting} price alerts waiting.")
    row = PriceAlertModel(**req.model_dump())
    session.add(row)
    await session.commit()
    return PriceAlertSchema.model_validate(row, from_attributes=True)


@router.delete("/prices/{alert_id}", status_code=204)
async def delete_price_alert(
    alert_id: UUID, session: AsyncSession = Depends(get_db_session)
) -> Response:
    row = await session.get(PriceAlertModel, alert_id)
    if row is None:
        raise HTTPException(status_code=404, detail="That alert no longer exists.")
    await session.delete(row)
    await session.commit()
    return Response(status_code=204)
