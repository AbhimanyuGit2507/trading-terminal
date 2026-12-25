"""Condor testing, the "worth selling?" check and paper trading (/api/v1/automation/*)."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from uuid import UUID

import duckdb
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_eod_history, get_market_provider
from app.core.calendar import IST, is_trading_day
from app.db.models import PaperLogModel, PaperRuleModel, PaperTradeModel
from app.db.session import get_db_session
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.schemas.domain import (
    CondorLegSchema,
    CondorRule,
    CondorTestRequest,
    CondorTestResponse,
    EodHistoryStatusSchema,
    MonthlyEdgeSchema,
    PaperLogSchema,
    PaperRuleCreate,
    PaperRuleSchema,
    PaperRuleUpdate,
    PaperTradeSchema,
    SellCheckSchema,
)
from app.services.condor import (
    MIN_DAYS_LEFT,
    MarketView,
    NoTrade,
    edge_history,
    read_market,
    realised_vol,
    results_for,
    run_condor_test,
)
from app.services.eod_history import EOD_FIRST_DAY, EodHistoryService, load_index_closes
from app.services.market_schedule import get_market_schedule
from app.services.paper_engine import chain_prices, previous_trading_day, trading_days_between

router = APIRouter(prefix="/automation", tags=["automation"])

_LOG_LINES = 60

# Reading years of prices takes memory the small server shares with the live terminal,
# so these jobs wait for each other.
_one_at_a_time = asyncio.Lock()


@router.get("/history", response_model=EodHistoryStatusSchema)
async def history_status(
    history: EodHistoryService = Depends(get_eod_history),
) -> EodHistoryStatusSchema:
    stored = await asyncio.to_thread(load_index_closes, history.parquet_dir)
    status = history.status
    return EodHistoryStatusSchema(
        first_day=stored[0][0] if stored else None,
        last_day=stored[-1][0] if stored else None,
        days=len(stored),
        running=status.running,
        done_days=status.done_days,
        total_days=status.total_days,
        message=status.message,
    )


@router.post("/history/download", response_model=EodHistoryStatusSchema)
async def download_history(
    history: EodHistoryService = Depends(get_eod_history),
) -> EodHistoryStatusSchema:
    """Fetch every missing day since 2021 from NSE's free daily files."""
    if not history.start(EOD_FIRST_DAY, datetime.now(IST).date()):
        raise HTTPException(status_code=409, detail="A download is already running.")
    return await history_status(history)


@router.post("/condor/test", response_model=CondorTestResponse)
async def condor_test(
    req: CondorTestRequest, history: EodHistoryService = Depends(get_eod_history)
) -> CondorTestResponse:
    try:
        async with _one_at_a_time:
            return await asyncio.to_thread(
                run_condor_test, history.parquet_dir, req.rule, req.from_date, req.to_date
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (duckdb.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"Stored prices can't be read: {exc}") from exc


@lru_cache(maxsize=2)
def _edges(parquet_dir: str, last_day: date) -> list[tuple[date, date, MarketView, float]]:
    del last_day  # part of the cache key: a new day means a new answer
    return edge_history(parquet_dir)


@router.get("/sell-check", response_model=SellCheckSchema)
async def sell_check(
    history: EodHistoryService = Depends(get_eod_history),
    provider: DhanLiveMarketProvider = Depends(get_market_provider),
) -> SellCheckSchema:
    """Compare what options charge for movement with how much NIFTY has really been moving."""
    stored = await asyncio.to_thread(load_index_closes, history.parquet_dir)
    if not stored:
        raise HTTPException(status_code=404, detail="No daily NSE prices are stored yet.")
    async with _one_at_a_time:
        edges = await asyncio.to_thread(_edges, str(history.parquet_dir), stored[-1][0])
    if not edges:
        raise HTTPException(status_code=404, detail="Not enough daily prices are stored yet.")

    day, expiry, view, edge = edges[-1]
    as_of = datetime(day.year, day.month, day.day, 15, 30, tzinfo=IST)
    spot, vix = next((s, v) for d, s, v in reversed(stored) if d == day)
    left = float(trading_days_between(day, expiry))
    source = "nse_close"
    now = datetime.now(IST)
    fresh = stored[-1][0] >= previous_trading_day(now.date())
    if fresh and get_market_schedule().is_market_open_at(now)[0]:
        expiries = await provider.get_expiries("NIFTY", as_of=now, count=4)
        live_expiry = next(
            (
                e.expiry_date
                for e in expiries
                if trading_days_between(now.date(), e.expiry_date) >= MIN_DAYS_LEFT
            ),
            None,
        )
        chain = await provider.live_option_chain("NIFTY", live_expiry) if live_expiry else None
        if chain is not None and live_expiry is not None:
            session_left = (15.5 - now.hour - now.minute / 60) / 6.25
            live_left = trading_days_between(now.date(), live_expiry) + max(0.0, session_left)
            closes = [s for d, s, _ in stored if d < now.date()] + [chain.spot]
            recent = realised_vol(closes)
            try:
                live_view = read_market(chain_prices(chain), chain.spot, live_left)
                if recent is not None:
                    view, edge = live_view, live_view.implied_vol - recent
                    as_of, expiry, spot, left = now, live_expiry, chain.spot, live_left
                    vix, source = provider.live_vix(), "live"
            except NoTrade:
                pass  # keep the last close

    months: dict[date, list[float]] = defaultdict(list)
    for d, _, _, value in edges:
        months[d.replace(day=1)].append(value)
    return SellCheckSchema(
        as_of=as_of,
        expiry=expiry,
        trading_days_left=round(left, 2),
        spot=round(spot, 2),
        vix=round(vix, 2) if vix is not None else None,
        implied_vol=round(view.implied_vol, 2),
        realised_vol=round(view.implied_vol - edge, 2),
        edge=round(edge, 2),
        expected_move=round(view.points, 1),
        edge_percentile=round(100 * sum(e[3] < edge for e in edges) / len(edges), 1),
        source=source,  # type: ignore[arg-type]
        history=[
            MonthlyEdgeSchema(month=m, edge=round(sum(v) / len(v), 2))
            for m, v in sorted(months.items())
        ],
    )


# ------------------------------------------------------------------ paper trading


@router.get("/paper", response_model=list[PaperRuleSchema])
async def list_paper_rules(
    session: AsyncSession = Depends(get_db_session),
    history: EodHistoryService = Depends(get_eod_history),
) -> list[PaperRuleSchema]:
    rules = (await session.scalars(select(PaperRuleModel).order_by(PaperRuleModel.created_at))).all()
    return [await _describe(session, rule, history) for rule in rules]


@router.post("/paper", response_model=PaperRuleSchema, status_code=201)
async def start_paper_rule(
    req: PaperRuleCreate,
    session: AsyncSession = Depends(get_db_session),
    history: EodHistoryService = Depends(get_eod_history),
) -> PaperRuleSchema:
    if not await asyncio.to_thread(load_index_closes, history.parquet_dir):
        raise HTTPException(status_code=400, detail="Download NSE's daily prices first.")
    rule = PaperRuleModel(name=req.name.strip(), rule_json=req.rule.model_dump(mode="json"))
    session.add(rule)
    await session.commit()
    return await _describe(session, rule, history)


@router.patch("/paper/{rule_id}", response_model=PaperRuleSchema)
async def update_paper_rule(
    rule_id: UUID,
    req: PaperRuleUpdate,
    session: AsyncSession = Depends(get_db_session),
    history: EodHistoryService = Depends(get_eod_history),
) -> PaperRuleSchema:
    """Pause or resume. A paused rule opens nothing new; its open trade still runs to its exit."""
    rule = await _rule(session, rule_id)
    rule.active = req.active
    await session.commit()
    return await _describe(session, rule, history)


@router.delete("/paper/{rule_id}", status_code=204)
async def delete_paper_rule(rule_id: UUID, session: AsyncSession = Depends(get_db_session)) -> None:
    rule = await _rule(session, rule_id)
    for child in (PaperTradeModel, PaperLogModel):
        for row in (await session.scalars(select(child).where(child.rule_id == rule_id))).all():
            await session.delete(row)
    await session.delete(rule)
    await session.commit()


async def _rule(session: AsyncSession, rule_id: UUID) -> PaperRuleModel:
    rule = await session.get(PaperRuleModel, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="That paper rule no longer exists.")
    return rule


async def _describe(
    session: AsyncSession, model: PaperRuleModel, history: EodHistoryService
) -> PaperRuleSchema:
    trades = (
        await session.scalars(
            select(PaperTradeModel)
            .where(PaperTradeModel.rule_id == model.id)
            .order_by(PaperTradeModel.expiry.desc())
        )
    ).all()
    log = (
        await session.scalars(
            select(PaperLogModel)
            .where(PaperLogModel.rule_id == model.id)
            .order_by(PaperLogModel.at.desc())
            .limit(_LOG_LINES)
        )
    ).all()
    rule = CondorRule.model_validate(model.rule_json)
    closed = [t.expiry for t in trades if t.status == "CLOSED"]
    tested = (
        await asyncio.to_thread(results_for, history.parquet_dir, rule, closed) if closed else {}
    )
    started = model.created_at.astimezone(IST).date() if model.created_at.tzinfo else model.created_at.date()
    today = datetime.now(IST).date()
    days = sum(is_trading_day(started + timedelta(days=i)) for i in range((today - started).days))
    return PaperRuleSchema(
        id=model.id,
        name=model.name,
        rule=rule,
        active=model.active,
        created_at=model.created_at,
        trading_days=days,
        net_pnl=round(sum(float(t.net_pnl or 0) for t in trades), 2),
        trades=[
            PaperTradeSchema(
                id=t.id,
                expiry=t.expiry,
                status=t.status,  # type: ignore[arg-type]
                quantity=t.quantity,
                credit=float(t.credit),
                edge=float(t.edge),
                legs=[CondorLegSchema.model_validate(leg) for leg in t.legs_json],
                spot_entry=float(t.spot_entry),
                opened_at=t.opened_at,
                open_pnl=float(t.open_pnl) if t.open_pnl is not None else None,
                marked_at=t.marked_at,
                closed_at=t.closed_at,
                exit_reason=t.exit_reason,
                charges=float(t.charges) if t.charges is not None else None,
                net_pnl=float(t.net_pnl) if t.net_pnl is not None else None,
                tested_pnl=tested.get(t.expiry),
            )
            for t in trades
        ],
        log=[PaperLogSchema(at=row.at, kind=row.kind, message=row.message) for row in log],  # type: ignore[arg-type]
    )
