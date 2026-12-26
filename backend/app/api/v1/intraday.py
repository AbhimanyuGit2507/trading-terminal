"""The Intraday page: one option, one trade, closed at a set time (/api/v1/intraday/*)."""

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
    IntradayCloseRequest,
    IntradaySettingsSchema,
    IntradayStateSchema,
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


@router.put("/settings", response_model=IntradaySettingsSchema)
async def save_intraday_settings(
    req: IntradaySettingsSchema,
    session: AsyncSession = Depends(get_db_session),
    desk: IntradayDesk = Depends(get_intraday_desk),
) -> IntradaySettingsSchema:
    with _explained():
        return await desk.save_settings(session, req)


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
