"""The stock screener: every share with options, and the saved filters (/api/v1/screener/*)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_screener, get_stock_data
from app.api.v1.stocks import list_stocks
from app.db.session import get_db_session
from app.schemas.domain import SavedScreenersSchema, ScreenerResponse
from app.services.app_settings import read_setting, write_setting
from app.services.screener import Screener
from app.services.stock_days import StockData

router = APIRouter(prefix="/screener", tags=["screener"])

_KEY = "screeners_v1"


@router.get("", response_model=ScreenerResponse)
async def get_screener_table(
    data: StockData = Depends(get_stock_data), screener: Screener = Depends(get_screener)
) -> ScreenerResponse:
    return await screener.table((await list_stocks(data)).stocks)


@router.get("/saved", response_model=SavedScreenersSchema)
async def get_saved_screeners(session: AsyncSession = Depends(get_db_session)) -> SavedScreenersSchema:
    return SavedScreenersSchema.model_validate(await read_setting(session, _KEY))


@router.put("/saved", response_model=SavedScreenersSchema)
async def save_screeners(
    req: SavedScreenersSchema, session: AsyncSession = Depends(get_db_session)
) -> SavedScreenersSchema:
    await write_setting(session, _KEY, req.model_dump())
    await session.commit()
    return req
