"""Live charts of an index or a share: candles and the user's lines (/api/v1/candles/*)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_candles, get_market_provider
from app.core.calendar import get_instrument_spec
from app.db.session import get_db_session
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.schemas.candles import CandlesResponse, ChartLinesSchema
from app.schemas.domain import Symbol
from app.services.app_settings import read_setting, write_setting
from app.services.candles import CandleService

router = APIRouter(prefix="/candles", tags=["candles"])


def _key(symbol: str) -> str:
    get_instrument_spec(symbol)  # refuses what is not an index or a stock with options
    return f"chart_lines:{symbol}"


@router.get("", response_model=CandlesResponse)
async def get_live_candles(
    symbol: Symbol,
    since: int | None = Query(default=None, ge=0, lt=100_000_000_000),
    candles: CandleService = Depends(get_candles),
    provider: DhanLiveMarketProvider = Depends(get_market_provider),
) -> CandlesResponse:
    """Today's candles and those of the day before. With `since`, from the candle that holds it on."""
    get_instrument_spec(symbol)
    provider.stream_for_chart(symbol)
    live, s5, m1, m5 = await candles.read(symbol, since)
    return CandlesResponse.model_validate({"symbol": symbol, "live": live, "s5": s5, "m1": m1, "m5": m5})


@router.get("/lines/{symbol}", response_model=ChartLinesSchema)
async def get_chart_lines(symbol: Symbol, session: AsyncSession = Depends(get_db_session)) -> ChartLinesSchema:
    return ChartLinesSchema.model_validate(await read_setting(session, _key(symbol)))


@router.put("/lines/{symbol}", response_model=ChartLinesSchema)
async def save_chart_lines(
    symbol: Symbol, req: ChartLinesSchema, session: AsyncSession = Depends(get_db_session)
) -> ChartLinesSchema:
    await write_setting(session, _key(symbol), req.model_dump())
    await session.commit()
    return req
