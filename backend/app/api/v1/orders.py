"""Idempotent order execution and audit log endpoints (/api/v1/orders/*)."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_account_hub,
    get_dhan_broker,
    get_execution_provider,
    get_notifier,
    get_strategy_guards,
)
from app.core.bad_input import BAD_INPUT, is_bad_input
from app.core.contracts import contract_name
from app.db.models import LiveOrderModel, VirtualOrderModel
from app.db.session import get_db_session
from app.providers.base import ExecutionProvider
from app.providers.dhan_broker import DhanBrokerError, DhanExecutionProvider
from app.providers.virtual_broker import KillSwitchEngagedError, TradingModeMismatchError
from app.schemas.domain import (
    BatchOrderRequest,
    ExecutionResultSchema,
    OrderAuditLogSchema,
    OrderHistoryResponse,
)
from app.services.accounts import AccountHub
from app.services.dhan_auth import DhanAuthError
from app.services.discipline_guard import DisciplineError
from app.services.guards import StrategyGuards
from app.services.notifier import Notifier
from app.services.order_history import order_history
from app.services.risk_guard import RiskLimitError

router = APIRouter(prefix="/orders", tags=["orders"])


def _tell_problems(notifier: Notifier, result: ExecutionResultSchema) -> None:
    """Fills are reported from Dhan's own trade list; this covers live orders that did not work."""
    if result.trading_mode not in ("DHAN_LIVE", "LIVE") or result.deduplicated:
        return
    bad = [f for f in result.fills if not f.is_parent and f.status in ("REJECTED", "UNKNOWN")]
    if bad or result.message:
        names = ", ".join(f"{f.side} {contract_name(f.contract_id)} {f.status}" for f in bad)
        text = ". ".join(filter(None, (names, result.message)))
        notifier.notify("ORDERS", f"⚠️ Order problem: {text}", key=f"problem:{result.idempotency_key}")


@router.post("/execute", response_model=ExecutionResultSchema)
async def execute_orders(
    req: BatchOrderRequest,
    x_idempotency_key: UUID = Header(..., alias="X-Idempotency-Key"),
    session: AsyncSession = Depends(get_db_session),
    broker: ExecutionProvider = Depends(get_execution_provider),
    notifier: Notifier = Depends(get_notifier),
    hub: AccountHub = Depends(get_account_hub),
    guards: StrategyGuards = Depends(get_strategy_guards),
) -> ExecutionResultSchema:
    if req.idempotency_key is not None and req.idempotency_key != x_idempotency_key:
        raise HTTPException(
            status_code=400,
            detail="Mismatched idempotency key between X-Idempotency-Key header and request body.",
        )

    claimed = False
    try:
        claimed = await guards.claim(req, x_idempotency_key)
        result = await hub.execute(session, req, x_idempotency_key, broker)
        _tell_problems(notifier, result)
        return result
    except DisciplineError as exc:
        notifier.notify("DISCIPLINE", str(exc))
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (KillSwitchEngagedError, TradingModeMismatchError, RiskLimitError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (DhanBrokerError, DhanAuthError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Order conflict / duplicate idempotency key.") from exc
    except SQLAlchemyError as exc:
        if is_bad_input(exc):
            raise HTTPException(status_code=422, detail=BAD_INPUT) from exc
        raise HTTPException(status_code=503, detail="The order database is not available right now.") from exc
    finally:
        if claimed and req.strategy_id is not None:
            await guards.settle(req.strategy_id, x_idempotency_key)


@router.get("/batch/{idempotency_key}", response_model=ExecutionResultSchema)
async def get_order_batch(
    idempotency_key: UUID,
    session: AsyncSession = Depends(get_db_session),
    dhan_broker: DhanExecutionProvider = Depends(get_dhan_broker),
    hub: AccountHub = Depends(get_account_hub),
) -> ExecutionResultSchema:
    """Where every leg sent under one key stands now. 404 means the server never received it."""
    virtual = (
        await session.execute(
            select(VirtualOrderModel).where(VirtualOrderModel.idempotency_key == idempotency_key)
        )
    ).scalar_one_or_none()
    if virtual is not None and "cached_result" in virtual.metadata_json:
        paper = ExecutionResultSchema.model_validate(virtual.metadata_json["cached_result"])
        paper.accounts = await hub.report(idempotency_key, paper)
        return paper
    result = await dhan_broker.batch_status(session, idempotency_key)
    if result is None:
        raise HTTPException(status_code=404, detail="No order was received under this key.")
    result.accounts = await hub.report(idempotency_key, result)
    return result


@router.get("/history", response_model=OrderHistoryResponse)
async def get_order_history(
    since: Annotated[date | None, Query(description="First day, Indian time")] = None,
    until: Annotated[date | None, Query(description="Last day, Indian time")] = None,
    money: Literal["all", "real", "paper", "sandbox", "practice"] = "all",
    strategy: UUID | Literal["intraday", "dhan", "none"] | None = None,
    open_only: Annotated[bool, Query(description="Only strategies and trades that still hold something")] = False,
    limit: int = Query(default=50, ge=1, le=1000),
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
) -> OrderHistoryResponse:
    return await order_history(
        session,
        since=since,
        until=until,
        money=money,
        strategy=str(strategy) if strategy is not None else None,
        open_only=open_only,
        limit=limit,
        account_names={a.id: a.name for a in hub.accounts.values()},
    )


@router.get("", response_model=list[OrderAuditLogSchema])
async def list_orders(
    strategy_id: UUID | None = None,
    source: Literal["all", "virtual", "live"] = "all",
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=10000),
    session: AsyncSession = Depends(get_db_session),
    hub: AccountHub = Depends(get_account_hub),
) -> list[OrderAuditLogSchema]:
    logs: list[OrderAuditLogSchema] = []

    if source in ("all", "virtual"):
        v_stmt = select(VirtualOrderModel).order_by(VirtualOrderModel.created_at.desc())
        if strategy_id is not None:
            v_stmt = v_stmt.where(VirtualOrderModel.strategy_id == strategy_id)
        v_rows = (await session.execute(v_stmt.limit(limit + offset))).scalars().all()
        logs.extend(OrderAuditLogSchema.model_validate(r, from_attributes=True) for r in v_rows)

    if source in ("all", "live"):
        l_stmt = select(LiveOrderModel).order_by(LiveOrderModel.created_at.desc())
        if strategy_id is not None:
            l_stmt = l_stmt.where(LiveOrderModel.strategy_id == strategy_id)
        l_rows = (await session.execute(l_stmt.limit(limit + offset))).scalars().all()
        logs.extend(OrderAuditLogSchema.model_validate(r, from_attributes=True) for r in l_rows)

    logs.sort(key=lambda item: item.created_at, reverse=True)
    for log in logs:
        if log.account_id is not None:
            account = hub.accounts.get(log.account_id)
            log.account_name = account.name if account is not None else "Removed account"
    return logs[offset : offset + limit]
