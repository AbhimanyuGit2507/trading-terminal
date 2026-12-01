"""Historical Strategy Backtest endpoint (/api/v1/backtest/*)."""

from __future__ import annotations

import asyncio

import duckdb
from fastapi import APIRouter, HTTPException

from app.core.config import get_settings
from app.schemas.domain import BacktestRunRequest, BacktestRunResponse
from app.services.backtest_engine import run_parquet_backtest

router = APIRouter(prefix="/backtest", tags=["backtest"])


@router.post("/run", response_model=BacktestRunResponse)
async def run_backtest(req: BacktestRunRequest) -> BacktestRunResponse:
    settings = get_settings()
    try:
        return await asyncio.to_thread(run_parquet_backtest, settings.parquet_data_dir, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (duckdb.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"Historical backtest storage error: {exc}") from exc

