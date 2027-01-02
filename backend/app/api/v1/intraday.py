"""The Assisted Execution page: big buttons, their setup, the rules and the trades (/api/v1/intraday/*)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_intraday_desk, get_notifier, get_ready_plans
from app.core.bad_input import BAD_INPUT, is_bad_input
from app.core.security import redact_secrets
from app.db.session import get_db_session
from app.providers.virtual_broker import KillSwitchEngagedError, TradingModeMismatchError
from app.schemas.domain import (
    IntradayButtonsSchema,
    IntradayCloseRequest,
    IntradayExitRequest,
    IntradayLevelCreate,
    IntradayMarker,
    IntradayModeChange,
    IntradayOrdersSchema,
    IntradayPress,
    IntradayRulesSchema,
    IntradayRunChange,
    IntradayRunMove,
    IntradayStateSchema,
    IntradayStocksSchema,
    IntradayTradeCreate,
    IntradayTradeSchema,
    IntradayTradeUpdate,
    IntradayWorkingAction,
)
from app.schemas.ready import PracticeSchema, ReadySchema
from app.services.discipline_guard import DisciplineError
from app.services.intraday import IntradayDesk
from app.services.notifier import Notifier
from app.services.ready_plans import ReadyPlans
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


@router.post("/press", response_model=IntradayOrdersSchema)
async def press_intraday_button(
    req: IntradayPress,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
    notifier: Notifier = Depends(get_notifier),
) -> IntradayOrdersSchema:
    """UP, DOWN or SIDEWAYS, for every strategy that follows the buttons. The other direction is closed first."""
    with _explained():
        try:
            return await desk.runs.press(session, req)
        except DisciplineError as exc:
            notifier.notify("DISCIPLINE", str(exc))
            raise


@router.post("/ready", response_model=ReadySchema)
async def what_the_buttons_would_do(
    req: IntradayPress, ready: ReadyPlans = Depends(get_ready_plans)
) -> ReadySchema:
    """What each button would trade right now. Places nothing."""
    with _explained():
        return await ready.get(req)


@router.get("/practice", response_model=PracticeSchema)
async def what_was_learned(ready: ReadyPlans = Depends(get_ready_plans)) -> PracticeSchema:
    with _explained():
        return await ready.practice()


@router.put("/mode", response_model=IntradayStateSchema)
async def set_intraday_mode(
    req: IntradayModeChange,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    with _explained():
        await desk.runs.set_mode(session, req, req.mode)
        return await desk.state(session)


@router.patch("/runs/{run_id}", response_model=IntradayStateSchema)
async def change_running_strategy(
    run_id: UUID,
    req: IntradayRunChange,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    with _explained():
        await desk.runs.change(session, run_id, req)
        return await desk.state(session)


@router.post("/runs/{run_id}/move", response_model=IntradayStateSchema)
async def move_open_legs(
    run_id: UUID,
    req: IntradayRunMove,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    """Open options become part of another strategy. Places nothing."""
    with _explained():
        await desk.runs.move(session, run_id, req)
        return await desk.state(session)


@router.post("/markers", response_model=IntradayStateSchema)
async def set_intraday_marker(
    req: IntradayMarker,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    """An entry, target, stop or trailing stop of one strategy. Takes the place of the one it had."""
    with _explained():
        await desk.levels.mark(session, req)
        return await desk.state(session)


@router.post("/levels/{level_id}/act", response_model=IntradayOrdersSchema)
async def do_what_the_level_asks(
    level_id: UUID,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayOrdersSchema:
    with _explained():
        return await desk.levels.act(session, level_id)


@router.post("/levels/{level_id}/dismiss", response_model=IntradayStateSchema)
async def do_nothing_at_the_level(
    level_id: UUID,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    with _explained():
        await desk.levels.dismiss(session, level_id)
        return await desk.state(session)


@router.post("/trades/{trade_id}/keep", response_model=IntradayStateSchema)
async def keep_trade_open(
    trade_id: UUID,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    """The stop or target was reached, and the user wants to stay in."""
    with _explained():
        await desk.keep_open(session, trade_id)
        return await desk.state(session)


@router.post("/trades/{trade_id}/working", response_model=IntradayStateSchema)
async def change_working_order(
    trade_id: UUID,
    req: IntradayWorkingAction,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradayStateSchema:
    """Fill the waiting order now at the market price, or cancel it."""
    with _explained():
        await desk.hurry(session, trade_id, req.do)
        return await desk.state(session)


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
