"""Historical Strategy Backtest endpoint (/api/v1/backtest/*)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import duckdb
from fastapi import APIRouter, HTTPException

from app.core.config import get_settings
from app.schemas.domain import (
    BacktestRunRequest,
    BacktestRunResponse,
    CompareRequest,
    CompareResponse,
    TogetherRequest,
    TogetherResponse,
)
from app.services.backtest_engine import run_parquet_backtest
from app.services.strategy_lab import compare_settings, heavy_work, run_together

router = APIRouter(prefix="/backtest", tags=["backtest"])


async def _run[Q, A](work: Callable[[str, Q], A], req: Q) -> A:
    try:
        async with heavy_work:
            return await asyncio.to_thread(work, str(get_settings().parquet_data_dir), req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (duckdb.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"Historical backtest storage error: {exc}") from exc


@router.post("/run", response_model=BacktestRunResponse)
async def run_backtest(req: BacktestRunRequest) -> BacktestRunResponse:
    return await _run(run_parquet_backtest, req)


@router.post("/compare", response_model=CompareResponse)
async def compare(req: CompareRequest) -> CompareResponse:
    """The same strategy with other settings, chosen on earlier dates and checked on later ones."""
    return await _run(compare_settings, req)


@router.post("/together", response_model=TogetherResponse)
async def together(req: TogetherRequest) -> TogetherResponse:
    """Several strategies side by side, and whether they lose on the same days."""
    return await _run(run_together, req)
