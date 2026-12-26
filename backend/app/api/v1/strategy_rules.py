"""Saved strategies and their paper trading (/api/v1/strategy-rules/*). Nothing here can place an order."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.core.calendar import IST, is_trading_day
from app.core.config import get_settings
from app.db.models import StrategyRuleLogModel, StrategyRuleModel, StrategyRuleTradeModel
from app.db.session import get_db_session
from app.schemas.domain import (
    BacktestRunRequest,
    PaperCheckResponse,
    StrategyRuleCreate,
    StrategyRuleLogSchema,
    StrategyRuleSchema,
    StrategyRuleTradeSchema,
    StrategyRuleUpdate,
)
from app.services.backtest_engine import StrategyEngine, check_request
from app.services.live_strategies import compare_with_test, legs_text, load_state
from app.services.strategy_lab import heavy_work

router = APIRouter(prefix="/strategy-rules", tags=["strategy-rules"])

_LOG_LINES, _TRADES, _MAX_PAPER = 40, 100, 10


@router.get("", response_model=list[StrategyRuleSchema])
async def list_rules(session: AsyncSession = Depends(get_db_session)) -> list[StrategyRuleSchema]:
    rules = (await session.scalars(select(StrategyRuleModel).order_by(StrategyRuleModel.created_at.desc()))).all()
    return [await _describe(session, rule) for rule in rules]


@router.post("", response_model=StrategyRuleSchema, status_code=201)
async def save_rule(
    req: StrategyRuleCreate, session: AsyncSession = Depends(get_db_session)
) -> StrategyRuleSchema:
    try:
        check_request(req.request)
        StrategyEngine(req.request)  # refuses rules that contradict themselves
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    rule = StrategyRuleModel(name=req.name.strip(), request_json=req.request.model_dump(mode="json"))
    if req.paper:
        await _start_paper(session, rule)
    session.add(rule)
    await session.commit()
    return await _describe(session, rule)


@router.patch("/{rule_id}", response_model=StrategyRuleSchema)
async def update_rule(
    rule_id: UUID, req: StrategyRuleUpdate, session: AsyncSession = Depends(get_db_session)
) -> StrategyRuleSchema:
    """Rename, or start and stop paper trading. A stopped strategy still sees an open trade through."""
    for _ in range(3):
        rule = await _rule(session, rule_id)
        if req.name is not None:
            rule.name = req.name.strip()
        if req.paper is not None and req.paper != rule.paper:
            if req.paper:
                await _start_paper(session, rule)
            else:
                rule.paper = False
        try:
            await session.commit()
            return await _describe(session, rule)
        except StaleDataError:  # the paper trading loop saved a step in between
            await session.rollback()
    raise HTTPException(status_code=409, detail="The strategy is busy. Try again in a moment.")


@router.delete("/{rule_id}", status_code=204)
async def delete_rule(rule_id: UUID, session: AsyncSession = Depends(get_db_session)) -> None:
    await _rule(session, rule_id)
    for child in (StrategyRuleTradeModel, StrategyRuleLogModel):
        await session.execute(delete(child).where(child.rule_id == rule_id))
    await session.execute(delete(StrategyRuleModel).where(StrategyRuleModel.id == rule_id))
    await session.commit()


@router.get("/{rule_id}/check", response_model=PaperCheckResponse)
async def check_rule(rule_id: UUID, session: AsyncSession = Depends(get_db_session)) -> PaperCheckResponse:
    """Paper results next to the backtest of the same days."""
    rule = await _rule(session, rule_id)
    async with heavy_work:
        return await compare_with_test(session, rule, get_settings().parquet_data_dir, datetime.now(IST).date())


async def _rule(session: AsyncSession, rule_id: UUID) -> StrategyRuleModel:
    rule = await session.get(StrategyRuleModel, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="That strategy no longer exists.")
    return rule


async def _start_paper(session: AsyncSession, rule: StrategyRuleModel) -> None:
    running = await session.scalar(
        select(func.count()).select_from(StrategyRuleModel).where(StrategyRuleModel.paper.is_(True))
    )
    if (running or 0) >= _MAX_PAPER:
        raise HTTPException(
            status_code=400, detail=f"{_MAX_PAPER} strategies are already on paper. Stop one first."
        )
    rule.paper = True
    rule.paper_since = rule.paper_since or datetime.now(UTC)


async def _describe(session: AsyncSession, rule: StrategyRuleModel) -> StrategyRuleSchema:
    trades = (
        await session.scalars(
            select(StrategyRuleTradeModel)
            .where(StrategyRuleTradeModel.rule_id == rule.id)
            .order_by(StrategyRuleTradeModel.closed_at.desc())
            .limit(_TRADES)
        )
    ).all()
    total = await session.scalar(
        select(func.sum(StrategyRuleTradeModel.net_pnl)).where(StrategyRuleTradeModel.rule_id == rule.id)
    )
    log = (
        await session.scalars(
            select(StrategyRuleLogModel)
            .where(StrategyRuleLogModel.rule_id == rule.id)
            .order_by(StrategyRuleLogModel.at.desc())
            .limit(_LOG_LINES)
        )
    ).all()
    state = load_state(rule.state_json)
    now = datetime.now(IST)
    days = 0
    if rule.paper_since is not None:
        since = rule.paper_since if rule.paper_since.tzinfo else rule.paper_since.replace(tzinfo=UTC)
        started = since.astimezone(IST).date()
        days = sum(is_trading_day(started + timedelta(days=i)) for i in range((now.date() - started).days))
    if not rule.paper and not state.open:
        today = "Not paper trading"
    elif state.day == now.date():
        today = state.today
    else:
        today = "Starts at the next market open"
    return StrategyRuleSchema(
        id=rule.id,
        name=rule.name,
        request=BacktestRunRequest.model_validate(rule.request_json),
        paper=rule.paper,
        paper_since=rule.paper_since,
        trading_days=days,
        net_pnl=round(float(total or 0), 2),
        today=today,
        open_pnl=state.open_pnl if state.open else None,
        open_legs=[line for trade in state.open for line in legs_text(trade)],
        marked_at=state.marked_at,
        trades=[
            StrategyRuleTradeSchema(opened_at=t.opened_at, closed_at=t.closed_at, record=t.record_json)  # type: ignore[arg-type]
            for t in trades
        ],
        log=[StrategyRuleLogSchema(at=row.at, kind=row.kind, message=row.message) for row in log],  # type: ignore[arg-type]
    )
