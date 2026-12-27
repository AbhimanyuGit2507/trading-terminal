"""The Intraday page: big buttons, their setup, the rules and the trades (/api/v1/intraday/*)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_intraday_desk, get_notifier
from app.core.bad_input import BAD_INPUT, is_bad_input
from app.core.security import redact_secrets
from app.db.session import get_db_session
from app.providers.virtual_broker import KillSwitchEngagedError, TradingModeMismatchError
from app.schemas.domain import (
    IntradayButtonsSchema,
    IntradayCloseRequest,
    IntradayExitRequest,
    IntradayLevelCreate,
    IntradayOrdersSchema,
    IntradayRulesSchema,
    IntradaySetCreate,
    IntradayStateSchema,
    IntradayStocksSchema,
    IntradayTradeCreate,
    IntradayTradeSchema,
    IntradayTradeUpdate,
)
from app.services.discipline_guard import DisciplineError
from app.services.intraday import IntradayDesk
from app.services.notifier import Notifier
from app.services.risk_guard import RiskLimitError

router = APIRouter(prefix="/intraday", tags=["intraday"])


@contextmanager
def _explained() -> Iterator[None]:
    """Problems as answers the screen can show."""
    try:
        yield
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (DisciplineError, KillSwitchEngagedError, TradingModeMismatchError, RiskLimitError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="This trade is already being placed.") from exc
    except SQLAlchemyError as exc:
        if is_bad_input(exc):
            raise HTTPException(status_code=422, detail=BAD_INPUT) from exc
        raise HTTPException(status_code=503, detail="The database is not available right now.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Dhan could not be reached: {redact_secrets(str(exc))}") from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@router.get("", response_model=IntradayStateSchema)
async def get_intraday(
    session: AsyncSession = Depends(get_db_session), desk: IntradayDesk = Depends(get_intraday_desk)
) -> IntradayStateSchema:
    with _explained():
        return await desk.state(session)


@router.put("/rules", response_model=IntradayRulesSchema)
async def save_intraday_rules(
    req: IntradayRulesSchema,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayRulesSchema:
    with _explained():
        return await desk.save_rules(session, req)


@router.put("/buttons", response_model=IntradayButtonsSchema)
async def save_intraday_buttons(
    req: IntradayButtonsSchema,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayButtonsSchema:
    with _explained():
        return await desk.save_buttons(session, req)


@router.put("/stocks", response_model=IntradayStocksSchema)
async def save_intraday_stocks(
    req: IntradayStocksSchema,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStocksSchema:
    with _explained():
        return await desk.save_stocks(session, req)


@router.post("/levels", response_model=IntradayStateSchema)
async def save_intraday_level(
    req: IntradayLevelCreate,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    """Enter, take the profit or get out at a level. Takes the place of the one set for the same thing."""
    with _explained():
        await desk.levels.save(session, req)
        return await desk.state(session)


@router.delete("/levels/{level_id}", response_model=IntradayStateSchema)
async def remove_intraday_level(
    level_id: UUID,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    with _explained():
        await desk.levels.remove(session, level_id)
        return await desk.state(session)


@router.post("/sets", response_model=IntradayOrdersSchema)
async def open_intraday_set(
    req: IntradaySetCreate,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
    notifier: Notifier = Depends(get_notifier),
) -> IntradayOrdersSchema:
    """UP, DOWN or SIDEWAYS: bought options first, and nothing at all if the margin is not enough."""
    with _explained():
        try:
            return await desk.open_set(session, req)
        except DisciplineError as exc:
            notifier.notify("DISCIPLINE", str(exc))
            raise


@router.post("/exit-all", response_model=IntradayOrdersSchema)
async def exit_all_intraday(
    req: IntradayExitRequest,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayOrdersSchema:
    with _explained():
        return await desk.exit_all(session, req)


@router.post("/trades", response_model=IntradayTradeSchema)
async def open_intraday_trade(
    req: IntradayTradeCreate,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
    notifier: Notifier = Depends(get_notifier),
) -> IntradayTradeSchema:
    with _explained():
        try:
            return await desk.open(session, req)
        except DisciplineError as exc:
            notifier.notify("DISCIPLINE", str(exc))
            raise


@router.patch("/trades/{trade_id}", response_model=IntradayTradeSchema)
async def change_intraday_trade(
    trade_id: UUID,
    req: IntradayTradeUpdate,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayTradeSchema:
    with _explained():
        return await desk.change(session, trade_id, req)


@router.post("/trades/{trade_id}/close", response_model=IntradayTradeSchema)
async def close_intraday_trade(
    trade_id: UUID,
    req: IntradayCloseRequest | None = None,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayTradeSchema:
    with _explained():
        req = req or IntradayCloseRequest()
        await desk.close(trade_id, "Closed by you", lots=req.lots, out_of=req.out_of)
        return await desk.show(session, trade_id)
