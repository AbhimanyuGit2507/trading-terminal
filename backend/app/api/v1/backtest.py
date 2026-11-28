"""Historical Strategy Backtest endpoint (/api/v1/backtest/*)."""

from __future__ import annotations

from fastapi import APIRouter

from app.core.config import get_settings
from app.schemas.domain import BacktestRunRequest, BacktestRunResponse
from app.services.backtest_engine import run_parquet_backtest

router = APIRouter(prefix="/backtest", tags=["backtest"])


@router.post("/run", response_model=BacktestRunResponse)
async def run_backtest(req: BacktestRunRequest) -> BacktestRunResponse:
    settings = get_settings()
    return run_parquet_backtest(settings.parquet_data_dir, req)

