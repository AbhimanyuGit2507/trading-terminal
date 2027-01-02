"""Stop losses, targets and modes of saved strategies, slippage, and the Dhan status (/api/v1/guards/*)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_dhan_sync, get_strategy_guards
from app.core.bad_input import BAD_INPUT, is_bad_input
from app.core.security import redact_secrets
from app.db.session import get_db_session
from app.schemas.guards import (
    AutomaticRealSchema,
    DhanSyncSchema,
    GuardAnswer,
    GuardsStateSchema,
    GuardUpdate,
    StrategySlippageSchema,
)
from app.services.automatic import automatic_real, set_automatic_real
from app.services.dhan_sync import DhanSync
from app.services.guards import StrategyGuards
from app.services.order_history import strategy_slippage

router = APIRouter(prefix="/guards", tags=["guards"])


@contextmanager
def _explained() -> Iterator[None]:
    """Problems as answers the screen can show."""
    try:
        yield
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        if is_bad_input(exc):
            raise HTTPException(status_code=422, detail=BAD_INPUT) from exc
        raise HTTPException(status_code=503, detail="The database is not available right now.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Dhan could not be reached: {redact_secrets(str(exc))}") from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@router.get("", response_model=GuardsStateSchema)
async def get_guards(
    session: AsyncSession = Depends(get_db_session), guards: StrategyGuards = Depends(get_strategy_guards)
) -> GuardsStateSchema:
    with _explained():
        return await guards.state(session)


@router.get("/automatic-real", response_model=AutomaticRealSchema)
async def get_automatic_real(session: AsyncSession = Depends(get_db_session)) -> AutomaticRealSchema:
    with _explained():
        return AutomaticRealSchema(on=await automatic_real(session))


@router.put("/automatic-real", response_model=AutomaticRealSchema)
async def put_automatic_real(
    req: AutomaticRealSchema, session: AsyncSession = Depends(get_db_session)
) -> AutomaticRealSchema:
    """Whether the app may close trades with real money by itself."""
    with _explained():
        return AutomaticRealSchema(on=await set_automatic_real(session, req.on))


@router.get("/slippage", response_model=list[StrategySlippageSchema])
async def get_slippage(session: AsyncSession = Depends(get_db_session)) -> list[StrategySlippageSchema]:
    """Of every saved strategy whose orders have it."""
    with _explained():
        return await strategy_slippage(session)


@router.get("/dhan-sync", response_model=DhanSyncSchema)
async def get_dhan_state(sync: DhanSync = Depends(get_dhan_sync)) -> DhanSyncSchema:
    """Every real position and order of today, compared with Dhan. Sends nothing."""
    with _explained():
        return await sync.state()


@router.put("/{strategy_id}", response_model=GuardsStateSchema)
async def put_guard(
    strategy_id: UUID,
    req: GuardUpdate,
    session: AsyncSession = Depends(get_db_session),
    guards: StrategyGuards = Depends(get_strategy_guards),
) -> GuardsStateSchema:
    with _explained():
        await guards.change(strategy_id, req)
        return await guards.state(session)


@router.post("/{strategy_id}/exit", response_model=GuardsStateSchema)
async def post_guard_exit(
    strategy_id: UUID,
    req: GuardAnswer,
    session: AsyncSession = Depends(get_db_session),
    guards: StrategyGuards = Depends(get_strategy_guards),
) -> GuardsStateSchema:
    """The "Exit now" button: closes what belongs to this level, and nothing else."""
    with _explained():
        await guards.exit_now(strategy_id, req.level)
        return await guards.state(session)


@router.post("/{strategy_id}/keep", response_model=GuardsStateSchema)
async def post_guard_keep(
    strategy_id: UUID,
    req: GuardAnswer,
    session: AsyncSession = Depends(get_db_session),
    guards: StrategyGuards = Depends(get_strategy_guards),
) -> GuardsStateSchema:
    with _explained():
        await guards.keep(strategy_id, req.level)
        return await guards.state(session)
