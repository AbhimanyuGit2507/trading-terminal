"""Trade journal, habits and the trader's own rules (/api/v1/journal/*)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_approvals, get_trade_book
from app.core.calendar import IST
from app.db.models import JournalNoteModel
from app.db.session import get_db_session
from app.providers.dhan_broker import DhanBrokerError
from app.schemas.domain import (
    ApprovalSchema,
    DisciplineRules,
    DisciplineStateSchema,
    FillQualityResponse,
    JournalNoteSchema,
    JournalResponse,
    RuleReplaySchema,
    TradeSyncRequest,
    TradeSyncResponse,
)
from app.services import journal
from app.services.approvals import Approvals
from app.services.dhan_auth import DhanAuthError
from app.services.discipline_guard import load_rules, save_rules
from app.services.fill_quality import fill_quality
from app.services.trade_book import TradeBook

router = APIRouter(prefix="/journal", tags=["journal"])

_SHOWN_TRADES = 300


@router.get("", response_model=JournalResponse)
async def get_journal(
    book: Literal["LIVE", "PAPER"] = "LIVE",
    days: int = Query(default=90, ge=1, le=1100),
    session: AsyncSession = Depends(get_db_session),
    trades: TradeBook = Depends(get_trade_book),
) -> JournalResponse:
    now = datetime.now(IST)
    start = journal.period_start(now, days)
    everything = await trades.load(session, book)
    habits_for = [t for t in everything if t.opened_at >= start]
    habits, tags = journal.find_habits(habits_for)
    state = await trades.state(session)
    notes = await session.scalars(
        select(JournalNoteModel).where(JournalNoteModel.day >= start.date()).order_by(JournalNoteModel.day)
    )
    shown = list(enumerate(habits_for))[-_SHOWN_TRADES:]
    return JournalResponse(
        book=book,
        from_day=start.date(),
        to_day=now.date(),
        synced_from=state.synced_from,
        synced_at=state.synced_at,
        ignored_trades=state.ignored if book == "LIVE" else 0,
        unreadable_trades=state.unreadable if book == "LIVE" else 0,
        summary=journal.summarise(habits_for),
        habits=habits,
        time_of_day=journal.by_time_of_day(habits_for),
        days=journal.by_day(habits_for),
        trades=[journal.describe(t, tags.get(i, [])) for i, t in reversed(shown)],
        notes=[JournalNoteSchema(day=n.day, note=n.note) for n in notes],
    )


@router.post("/sync", response_model=TradeSyncResponse)
async def sync_trades(
    req: TradeSyncRequest,
    session: AsyncSession = Depends(get_db_session),
    trades: TradeBook = Depends(get_trade_book),
) -> TradeSyncResponse:
    """Copy the account's trade history from Dhan. Reads only."""
    try:
        result = await trades.sync(session, req.days)
    except (DhanBrokerError, DhanAuthError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state = await trades.state(session)
    assert state.synced_from is not None
    return TradeSyncResponse(
        new_trades=len(result.new), ignored_trades=result.ignored, synced_from=state.synced_from
    )


@router.put("/notes", response_model=JournalNoteSchema)
async def save_note(
    note: JournalNoteSchema, session: AsyncSession = Depends(get_db_session)
) -> JournalNoteSchema:
    row = await session.get(JournalNoteModel, note.day)
    text = note.note.strip()
    if row is None:
        if text:
            session.add(JournalNoteModel(day=note.day, note=text))
    elif text:
        row.note = text
    else:
        await session.delete(row)
    await session.commit()
    return JournalNoteSchema(day=note.day, note=text)


@router.get("/rules", response_model=DisciplineStateSchema)
async def get_rules(session: AsyncSession = Depends(get_db_session)) -> DisciplineStateSchema:
    return await load_rules(session)


@router.put("/rules", response_model=DisciplineStateSchema)
async def put_rules(
    rules: DisciplineRules, session: AsyncSession = Depends(get_db_session)
) -> DisciplineStateSchema:
    """Stricter rules apply at once. Looser ones wait until the next day."""
    return await save_rules(session, rules)


@router.post("/rules/test", response_model=RuleReplaySchema)
async def try_rules(
    rules: DisciplineRules,
    book: Literal["LIVE", "PAPER"] = "LIVE",
    days: int = Query(default=365, ge=1, le=1100),
    session: AsyncSession = Depends(get_db_session),
    trades: TradeBook = Depends(get_trade_book),
) -> RuleReplaySchema:
    """What these rules would have done to past trades."""
    start = journal.period_start(datetime.now(IST), days)
    everything = await trades.load(session, book)
    return journal.replay_rules(rules, [t for t in everything if t.opened_at >= start])


@router.get("/approval", response_model=ApprovalSchema | None)
async def latest_approval(
    session: AsyncSession = Depends(get_db_session),
    approvals: Approvals = Depends(get_approvals),
) -> ApprovalSchema | None:
    """The newest request from the last ten minutes that has not been used."""
    row = await approvals.latest(session)
    return ApprovalSchema.model_validate(row, from_attributes=True) if row is not None else None


@router.get("/fills", response_model=FillQualityResponse)
async def get_fill_quality(
    days: int = Query(default=90, ge=1, le=1100), session: AsyncSession = Depends(get_db_session)
) -> FillQualityResponse:
    """Real fills against the market price at that moment."""
    return await fill_quality(session, journal.period_start(datetime.now(IST), days))
