"""The stock table: live prices with market value and P/E, and nothing made up where a figure is missing."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app import main as app_main
from app.api.deps import get_screener
from app.core.stocks import find_stock
from app.db.base import Base
from app.db.session import get_db_session
from app.schemas.domain import StockRowSchema
from app.services.screener import Screener

ROW = StockRowSchema(
    symbol="RELIANCE", name="Reliance", industry="Oil", lot_size=500, banned=False, iv_rank=None,
    iv_percentile=None, iv_days=0, day=None,
)


def screener(answer: dict[str, Any] | Exception) -> tuple[Screener, list[Any]]:
    asked: list[Any] = []

    async def quotes(wanted: dict[str, list[int]]) -> dict[str, dict[str, Any]]:
        asked.append(wanted)
        if isinstance(answer, Exception):
            raise answer
        stock = find_stock("RELIANCE")
        assert stock is not None
        return {"NSE_EQ": {stock.security_id: answer}}

    return Screener(quotes), asked


QUOTE = {
    "last_price": 1228.8, "net_change": -6.2, "volume": 8846107, "last_trade_time": "24/12/2026 15:59:59",
    "52_week_high": 1611.8, "52_week_low": 1114.85,
}


async def test_figures_of_a_trading_day() -> None:
    made, asked = screener(QUOTE)
    table = await made.table([ROW])
    row = table.rows[0]
    assert (row.price, row.change, row.change_pct, row.volume) == (1228.8, -6.2, -0.5, 8846107)
    assert row.market_cap == pytest.approx(1662878, abs=1) and row.pe == pytest.approx(17.48, abs=0.01)
    assert (row.from_high_pct, row.from_low_pct) == (-23.76, 10.22)
    assert "NIFTY 50" in row.indices and table.traded_on is not None and not table.problem
    await made.table([ROW])
    assert len(asked) == 1  # asked a moment ago


async def test_a_day_without_trading_shows_no_zero_change() -> None:
    made, _ = screener({**QUOTE, "last_trade_time": "", "net_change": 0, "volume": 0})
    table = await made.table([ROW])
    row = table.rows[0]
    assert (row.price, row.change, row.change_pct, row.volume, table.traded_on) == (1228.8, None, None, None, None)


async def test_after_the_close_a_zero_change_is_not_believed() -> None:
    settled = {**QUOTE, "net_change": 0}
    made, _ = screener(settled)
    row = (await made.table([ROW])).rows[0]
    assert (row.price, row.change, row.change_pct, row.volume) == (1228.8, None, None, 8846107)

    made, _ = screener(settled)
    made._closes_before = lambda day: {"RELIANCE": 1235.0} if day == date(2026, 12, 24) else {}
    row = (await made.table([ROW])).rows[0]
    assert (row.change, row.change_pct) == (-6.2, -0.5)


async def test_without_dhan_there_are_no_prices_but_a_reason() -> None:
    made, _ = screener(RuntimeError("Dhan is not connected."))
    table = await made.table([ROW])
    row = table.rows[0]
    assert (row.price, row.market_cap, row.pe) == (None, None, None)
    assert (table.problem, table.priced_at) == ("Dhan is not connected.", None)


async def test_saving_screeners() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def session() -> Any:
        async with sessions() as s:
            yield s

    app = app_main.app
    app.dependency_overrides[get_db_session] = session
    app.dependency_overrides[get_screener] = lambda: screener(QUOTE)[0]
    try:
        with TestClient(app) as http:
            url = "/api/v1/screener"
            assert len(http.get(url).json()["rows"]) > 200
            assert http.get(f"{url}/saved").json() == {"screeners": []}
            mine = {"id": "a", "name": "Big ones", "conditions": [{"field": "market_cap", "min": 100000}], "top": 20}
            assert http.put(f"{url}/saved", json={"screeners": [mine]}).status_code == 200
            assert http.get(f"{url}/saved").json()["screeners"][0]["name"] == "Big ones"
            assert http.put(f"{url}/saved", json={"screeners": [mine, mine]}).status_code == 422
            wrong = {**mine, "conditions": [{"field": "pe", "min": 9, "max": 1}]}
            assert http.put(f"{url}/saved", json={"screeners": [wrong]}).status_code == 422
    finally:
        app.dependency_overrides = {}
        await engine.dispose()
