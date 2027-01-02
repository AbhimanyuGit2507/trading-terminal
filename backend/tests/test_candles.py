"""Candles of the live charts: built from real prices only, saved, and the lines drawn on them."""

from __future__ import annotations

import struct
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app import main as app_main
from app.api.deps import get_candles, get_market_provider
from app.core.calendar import IST
from app.db.base import Base
from app.db.models import SecondCandlesModel
from app.db.session import get_db_session
from app.providers import dhan_ws
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.services import candles as candles_module
from app.services.candles import Bar, CandleService, SecondBars, group, spot_symbol
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster

OPEN = datetime(2026, 11, 25, 9, 15, tzinfo=IST)  # a Wednesday

Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    now = [OPEN]

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return now[0]

    monkeypatch.setattr(dhan_ws, "datetime", Clock)
    monkeypatch.setattr(candles_module, "datetime", Clock)
    monkeypatch.setattr(candles_module.time, "time", lambda: now[0].timestamp())
    monkeypatch.setattr(candles_module.time, "monotonic", lambda: now[0].timestamp())
    return now


@pytest.fixture
async def sessions() -> AsyncIterator[Sessions]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


class Dhan:
    """Answers with these 1-minute candles."""

    def __init__(self, bars: list[Bar] | None = None) -> None:
        self.bars = bars
        self.asked: list[tuple[str, date, date]] = []

    async def __call__(self, symbol: str, first: date, last: date) -> list[Bar] | None:
        self.asked.append((symbol, first, last))
        return self.bars


def at(**later: int) -> int:
    return int((OPEN + timedelta(**later)).timestamp())


def test_prices_become_5_second_bars(tmp_path: Path, clock: list[datetime]) -> None:
    provider = DhanLiveMarketProvider(DhanTokenManager(), DhanScripMaster(tmp_path / "s.csv"))

    def price(seconds: int, value: float) -> None:
        clock[0] = OPEN + timedelta(seconds=seconds)
        provider.process_binary_message(struct.pack("<BHBIfI", 2, 16, 0, 13, value, 1))

    price(-60, 23900)
    price(-5, 23900)  # before the open
    assert provider.seconds.bars == {}
    for seconds, value in ((1, 24000), (2, 24010), (4, 23990), (5, 24005), (17, 24001)):
        price(seconds, value)
    assert provider.seconds.bars == {
        "NIFTY": [
            [at(), 24000, 24010, 23990, 23990],
            [at(seconds=5), 24005, 24005, 24005, 24005],
            [at(seconds=15), 24001, 24001, 24001, 24001],  # nothing came from 10 to 15, so there is no bar
        ]
    }


def test_only_indices_and_shares_get_bars() -> None:
    assert spot_symbol("IDX_I:NIFTY:SPOT") == "NIFTY"
    assert spot_symbol("NSE_EQ:M&M:SPOT") == "M&M"
    assert spot_symbol("NSE_FNO:NIFTY:2026-11-26:24350:CE") is None
    assert spot_symbol("NSE_FNO:NIFTY:2026-11-26:FUT") is None


def test_longer_bars_from_shorter_ones() -> None:
    bars = [[at(), 1, 5, 1, 4], [at(seconds=55), 4, 9, 3, 8], [at(minutes=1), 8, 8, 2, 2]]
    assert group(bars, 60) == [[at(), 1, 9, 1, 8], [at(minutes=1), 8, 8, 2, 2]]
    assert group(bars, 300) == [[at(), 1, 9, 1, 2]]


async def test_dhans_minutes_and_the_newest_from_live_prices(sessions: Sessions, clock: list[datetime]) -> None:
    dhan = Dhan([[at(days=-1), 90, 95, 85, 91], [at(), 100, 110, 95, 105], [at(minutes=1), 1, 1, 1, 1]])
    seconds = SecondBars()
    service = CandleService(sessions, seconds, dhan)
    for second, value in ((3, 999), (70, 106), (80, 120), (84, 104)):
        seconds.add("NIFTY", value, OPEN + timedelta(seconds=second))
    clock[0] = OPEN + timedelta(seconds=84)

    live, s5, m1, m5 = await service.read("NIFTY", None)
    assert live and [b[0] for b in s5] == [at(), at(seconds=70), at(seconds=80)]
    # Dhan's own first minute; its second was not over, so that comes from the live prices.
    assert m1 == [[at(days=-1), 90, 95, 85, 91], [at(), 100, 110, 95, 105], [at(minutes=1), 106, 120, 104, 104]]
    assert m5[-1] == [at(), 100, 120, 95, 104]
    assert dhan.asked == [("NIFTY", date(2026, 11, 23), date(2026, 11, 25))]  # the 24th is a holiday

    # The rest only, with the candles that are still changing.
    live, s5, m1, m5 = await service.read("NIFTY", at(seconds=78))
    assert ([b[0] for b in s5], [b[0] for b in m1]) == ([at(seconds=80)], [at(minutes=1)])
    assert m5 == [[at(), 100, 120, 95, 104]]
    assert len(dhan.asked) == 1


async def test_dhan_is_asked_once_a_minute_and_not_after_the_close(
    sessions: Sessions, clock: list[datetime]
) -> None:
    dhan = Dhan([[at(), 100, 110, 95, 105]])
    service = CandleService(sessions, SecondBars(), dhan)
    for clock[0], asked in (
        (OPEN + timedelta(seconds=90), 1),
        (OPEN + timedelta(seconds=140), 1),
        (OPEN + timedelta(seconds=151), 2),
        (OPEN.replace(hour=19), 3),
        (OPEN.replace(hour=21), 3),
    ):
        await service.read("NIFTY", None)
        task = service._minutes["NIFTY"].task
        if task:
            await task
        assert len(dhan.asked) == asked
    assert dhan.asked[-1][2] == date(2026, 11, 25)


async def test_without_prices_there_are_no_candles(sessions: Sessions, clock: list[datetime]) -> None:
    assert await CandleService(sessions, SecondBars(), Dhan()).read("NIFTY", None) == (False, [], [], [])


async def test_bars_are_saved_and_come_back(sessions: Sessions, clock: list[datetime]) -> None:
    async with sessions() as session:
        for days in (-21, -19):
            session.add(SecondCandlesModel(symbol="NIFTY", minute=at(days=days), bars=[[0, 1, 1, 1, 1]]))
        await session.commit()
    seconds = SecondBars()
    service = CandleService(sessions, seconds, Dhan())
    for second in (3, 57, 62):
        seconds.add("NIFTY", 100 + second, OPEN + timedelta(seconds=second))
    clock[0] = OPEN + timedelta(seconds=63)

    async def minutes() -> dict[int, Any]:
        async with sessions() as session:
            return {r.minute: r.bars for r in await session.scalars(select(SecondCandlesModel))}

    await service.save()
    old = {at(days=-19): [[0, 1, 1, 1, 1]]}  # the older one is deleted
    first = {at(): [[0, 103, 103, 103, 103], [55, 157, 157, 157, 157]]}
    assert await minutes() == old | first
    await service.save(everything=True)
    assert (await minutes())[at(minutes=1)] == [[0, 162, 162, 162, 162]]

    # A restart in the middle of that minute keeps what was there before it.
    seconds = SecondBars()
    service = CandleService(sessions, seconds, Dhan())
    seconds.add("NIFTY", 170, OPEN + timedelta(seconds=100))
    clock[0] = OPEN + timedelta(seconds=121)
    await service.save()
    assert (await minutes())[at(minutes=1)] == [[0, 162, 162, 162, 162], [40, 170, 170, 170, 170]]
    assert [b[0] for b in (await service.read("NIFTY", None))[1]] == [
        at(days=-19), at(), at(seconds=55), at(seconds=60), at(seconds=100)
    ]  # fmt: skip


async def test_the_question_to_dhan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    provider = DhanLiveMarketProvider(DhanTokenManager(), DhanScripMaster(tmp_path / "s.csv"))
    bodies: list[dict[str, Any]] = []
    answer: dict[str, Any] = {
        "timestamp": [at(), at(minutes=1)], "open": [1.5, 0], "high": [2, 2], "low": [1, 1], "close": [1.8, 1],
    }  # fmt: skip

    async def post(url: str, headers: dict[str, str], body: dict[str, Any]) -> httpx.Response:
        bodies.append(body)
        return httpx.Response(200, json=answer)

    assert await provider.minute_bars("NIFTY", OPEN.date(), OPEN.date()) is None  # not connected
    monkeypatch.setattr(provider, "_dhan_headers", lambda: {"access-token": "x"})
    monkeypatch.setattr(provider, "_post_dhan", post)
    assert await provider.minute_bars("RELIANCE", date(2026, 11, 23), OPEN.date()) == [[at(), 1.5, 2, 1, 1.8]]
    assert (bodies[0]["exchangeSegment"], bodies[0]["fromDate"], bodies[0]["toDate"]) == (
        "NSE_EQ", "2026-11-23 09:15:00", "2026-11-25 15:45:00",
    )  # fmt: skip
    answer.clear()
    assert await provider.minute_bars("NIFTY", OPEN.date(), OPEN.date()) is None


def test_a_chart_keeps_its_price_coming(tmp_path: Path) -> None:
    provider = DhanLiveMarketProvider(DhanTokenManager(), DhanScripMaster(tmp_path / "s.csv"))
    provider.stream_for_chart("NIFTY")
    provider._update_desired_subscriptions("BANKNIFTY", date(2026, 12, 29), [], [])
    assert {"IDX_I:NIFTY:SPOT", "IDX_I:BANKNIFTY:SPOT"} <= provider._desired_contracts


async def test_the_pages_requests(sessions: Sessions, tmp_path: Path, clock: list[datetime]) -> None:
    async def session() -> Any:
        async with sessions() as s:
            yield s

    provider = DhanLiveMarketProvider(DhanTokenManager(), DhanScripMaster(tmp_path / "s.csv"))
    service = CandleService(sessions, provider.seconds, Dhan([[at(days=-1), 90, 95, 85, 91.5]]))
    app = app_main.app
    app.dependency_overrides[get_db_session] = session
    app.dependency_overrides[get_candles] = lambda: service
    app.dependency_overrides[get_market_provider] = lambda: provider
    try:
        with TestClient(app) as http:
            url = "/api/v1/candles"
            bar = [at(days=-1), 90, 95, 85, 91.5]
            got = http.get(url, params={"symbol": "NIFTY"}).json()
            assert got == {"symbol": "NIFTY", "live": False, "s5": [], "m1": [bar], "m5": [bar]}
            assert http.get(url, params={"symbol": "NIFTY", "since": at()}).json()["m1"] == []
            assert http.get(url, params={"symbol": "NOPE"}).status_code == 404

            lines = f"{url}/lines/M%26M"
            assert http.get(lines).json() == {"lines": [], "locked": False}
            ray = {"id": "a", "kind": "RAY", "t1": at(), "p1": 24000.5, "t2": None, "p2": None}
            trend = {**ray, "id": "b", "kind": "TREND", "t2": at(minutes=5), "p2": 24010}
            mine = {"lines": [ray, trend], "locked": True}
            assert http.put(lines, json=mine).status_code == 200
            assert http.get(lines).json() == mine
            assert http.get(f"{url}/lines/NIFTY").json()["lines"] == []
            for wrong in ([{**ray, "kind": "TREND"}], [{**ray, "p1": 0}], [ray] * 41):
                assert http.put(lines, json={"lines": wrong, "locked": False}).status_code == 422
            assert http.put(f"{url}/lines/NOPE", json=mine).status_code == 404
    finally:
        app.dependency_overrides = {}
