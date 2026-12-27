"""Shares with options: the day's figures from NSE (/api/v1/stocks/*)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_stock_data
from app.core.calendar import IST
from app.core.stocks import ban_list, find_stock, listed_stocks
from app.schemas.domain import (
    StockBuildUp,
    StockDaySchema,
    StockHistoryResponse,
    StockRowSchema,
    StocksResponse,
    StockSyncRequest,
    StockSyncSchema,
)
from app.services.stock_days import StockData, StockDay

router = APIRouter(prefix="/stocks", tags=["stocks"])


_SPLIT_PCT = 25.0  # no stock moves this far in a day; a split or bonus share makes its price jump
_SPLIT_GAP = 5.0


def _changes(day: StockDay) -> tuple[float | None, float | None]:
    """Change of the share and of its future. Around a split NSE compares old prices with new ones."""
    share = round((day.spot / day.prev_close - 1) * 100, 2) if day.prev_close else None
    future = day.future_change_pct
    if future is None:
        return share, None
    if abs(future) > _SPLIT_PCT:
        return None, None
    return share if share is None or abs(share - future) <= _SPLIT_GAP else None, future


def _build_up(day: StockDay) -> StockBuildUp | None:
    """Who is acting: price and open interest of the futures read together."""
    price, oi = _changes(day)[1], day.future_oi_change
    if not price or not oi:
        return None
    if oi > 0:
        return "LONG_BUILDUP" if price > 0 else "SHORT_BUILDUP"
    return "SHORT_COVERING" if price > 0 else "LONG_UNWINDING"


def _day(day: StockDay) -> StockDaySchema:
    oi_change = day.future_oi_change
    oi_before = day.future_oi - (oi_change or 0)
    share_change, future_change = _changes(day)
    return StockDaySchema(
        trade_date=day.trade_date,
        spot=day.spot,
        change_pct=share_change,
        volatility=day.volatility,
        expiry=day.expiry,
        atm_strike=day.atm_strike,
        atm_iv=day.atm_iv,
        straddle=day.straddle,
        future_price=day.future_price,
        future_change_pct=future_change,
        future_oi=day.future_oi,
        future_oi_change_pct=(
            round(oi_change / oi_before * 100, 2)
            if oi_change is not None and oi_before > 0 and future_change is not None
            else None
        ),
        build_up=_build_up(day),
        pcr=round(day.put_oi / day.call_oi, 2) if day.call_oi else None,
        call_oi=day.call_oi,
        put_oi=day.put_oi,
        option_lots=day.option_lots,
        traded_strikes=day.traded_strikes,
        position_limit_pct=day.position_limit_pct,
    )


def _sync(data: StockData) -> StockSyncSchema:
    return StockSyncSchema(
        running=data.status.running,
        done_days=data.status.done_days,
        total_days=data.status.total_days,
        message=data.status.message,
        problem=data.problem,
        nse_refuses=data.nse_refuses,
    )


@router.get("", response_model=StocksResponse)
async def list_stocks(data: StockData = Depends(get_stock_data)) -> StocksResponse:
    days, ranks = await asyncio.to_thread(data.latest)
    ban_day, banned = ban_list()
    today = datetime.now(IST).date()
    rows = []
    for stock in listed_stocks():
        rank, day = ranks.get(stock.symbol), days.get(stock.symbol)
        rows.append(
            StockRowSchema(
                symbol=stock.symbol,
                name=stock.name,
                industry=stock.industry,
                lot_size=stock.lot_for(min((d for d in stock.lots if d >= today), default=today)),
                banned=stock.symbol in banned and ban_day is not None and ban_day >= today,
                iv_rank=rank.rank if rank else None,
                iv_percentile=rank.percentile if rank else None,
                iv_days=rank.days if rank else 0,
                day=_day(day) if day else None,
            )
        )
    return StocksResponse(
        trade_date=max((d.trade_date for d in days.values()), default=None),
        ban_day=ban_day,
        stored_days=max((r.days for r in ranks.values()), default=0),
        sync=_sync(data),
        stocks=rows,
    )


@router.get("/{symbol}/history", response_model=StockHistoryResponse)
async def stock_history(symbol: str, data: StockData = Depends(get_stock_data)) -> StockHistoryResponse:
    stock = find_stock(symbol)
    if stock is None:
        raise HTTPException(status_code=404, detail=f"{symbol} is not a stock with options.")
    days = await asyncio.to_thread(data.history, stock.symbol)
    return StockHistoryResponse(symbol=stock.symbol, name=stock.name, days=[_day(d) for d in days])


@router.post("/sync", response_model=StockSyncSchema)
async def fetch_more_days(req: StockSyncRequest, data: StockData = Depends(get_stock_data)) -> StockSyncSchema:
    """Fetch missing past days from NSE in the background."""
    today = datetime.now(IST).date()
    data.start(today - timedelta(days=req.days), data.newest_published(datetime.now(IST)))
    return _sync(data)
