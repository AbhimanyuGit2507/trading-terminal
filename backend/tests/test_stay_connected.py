"""The free server sleeps when there is nothing to watch, and Dhan logins are extended in time."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.calendar import IST
from app.db.models import (
    Base,
    IntradayTradeModel,
    PaperRuleModel,
    PriceAlertModel,
    StrategyRuleModel,
)
from app.services import stay_connected
from app.services.market_schedule import MarketScheduleService
from app.services.stay_connected import (
    needs_the_server,
    renew_logins,
    should_renew,
    should_stay_awake,
)

SCHEDULE = MarketScheduleService()


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=IST)  # the 4th is a Monday


@pytest.mark.parametrize(
    ("when", "watching", "real_money"),
    [
        (at(4, 7, 40), False, False), (at(4, 8, 5), True, True), (at(4, 12), True, True),
        (at(4, 23), False, True), (at(5, 3), False, True), (at(8, 16), True, True),
        (at(8, 17), False, False), (at(9, 12), False, False), (at(10, 23), False, False),
    ],
)
def test_awake_only_while_something_is_watched(when: datetime, watching: bool, real_money: bool) -> None:
    assert should_stay_awake(when, SCHEDULE, real_money=False, to_watch=True) is watching
    assert should_stay_awake(when, SCHEDULE, real_money=True, to_watch=False) is real_money
    assert should_stay_awake(when, SCHEDULE, real_money=False, to_watch=False) is False


async def test_what_keeps_the_server_awake(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(stay_connected, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(stay_connected, "get_market_schedule", lambda: SCHEDULE)
    armed = False

    async def refresh_live_armed(_: Any) -> bool:
        return armed

    guards: Any = [SimpleNamespace(refresh_live_armed=refresh_live_armed)]
    trade = IntradayTradeModel(
        id=uuid4(), contract_id="NIFTY:2027-01-05:24000:CE", side="BUY", lots=1, lot_size=65,
        trading_mode="PAPER_LIVE", product_type="INTRADAY", exit_at=at(4, 15, 20), status="OPEN",
    )
    alert = PriceAlertModel(contract_ids=["NIFTY:SPOT"], direction="ABOVE", level=25000)
    paper = PaperRuleModel(name="Condor", rule_json={}, active=True)
    strategy = StrategyRuleModel(name="Breakout", request_json={}, paper=True)
    noon = at(4, 12)
    assert await needs_the_server(noon, guards) is False
    for row, over in ((trade, {"status": "CLOSED"}), (alert, {"triggered_at": noon}),
                      (paper, {"active": False}), (strategy, {"paper": False})):
        async with sessions() as session:
            session.add(row)
            await session.commit()
            assert await needs_the_server(noon, guards) is True, row
            assert await needs_the_server(at(9, 12), guards) is False  # a Saturday
            for name, value in over.items():
                setattr(row, name, value)
            await session.commit()
        assert await needs_the_server(noon, guards) is False, row
    async with sessions() as session:  # switched off, but its last trade is still open
        await session.execute(update(StrategyRuleModel).values(state_json={"open": [{}]}))
        await session.commit()
    assert await needs_the_server(noon, guards) is True
    assert await needs_the_server(at(4, 23), guards) is False
    armed = True
    assert await needs_the_server(at(4, 23), guards) is True
    await engine.dispose()
    monkeypatch.setattr(stay_connected, "AsyncSessionLocal", lambda: (_ for _ in ()).throw(OSError("down")))
    assert await needs_the_server(noon, guards) is True  # not knowing is no reason to sleep


@pytest.mark.parametrize(
    ("now", "ends", "renew"),
    [
        (at(4, 12), at(4, 13), False),  # never while the market is open
        (at(4, 16), at(5, 8, 30), True),  # it would end in the night
        (at(4, 16), at(5, 15, 30), True),  # it would end before the close
        (at(4, 16, 5), at(5, 16, 2), False),  # it lasts through the next close
        (at(4, 15, 50), at(5, 9), False),  # ten minutes later it is worth more
        (at(5, 7), at(5, 9), True),
        (at(8, 16), at(9, 9), False),  # the evening visit is still to come
        (at(8, 18, 40), at(9, 8, 10), True),  # Friday evening: it would end before Saturday's visit
        (at(9, 8, 10), at(9, 18, 40), True),  # Saturday counts too, so that Monday needs no new one
        (at(10, 17), at(11, 8), True),
        (at(5, 7), at(5, 6), False),  # it has ended, and can not be extended any more
    ],
)
def test_when_a_login_is_extended(now: datetime, ends: datetime, renew: bool) -> None:
    assert should_renew(now, ends, SCHEDULE) is renew


async def test_each_login_is_extended_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stay_connected, "get_market_schedule", lambda: SCHEDULE)

    class Login:
        def __init__(self, slot: str, fails: bool = False) -> None:
            self.slot, self.fails, self.expires_at, self.calls = slot, fails, at(5, 8), 0

        def has_live_credentials(self) -> bool:
            return True

        async def renew_active_token(self, _: Any) -> None:
            self.calls += 1
            if self.fails:
                raise RuntimeError("Dhan is down")
            self.expires_at = now + timedelta(hours=24)

    now, tried, told = at(4, 16, 1), {}, []  # type: ignore[var-annotated]
    main, mum = Login("DHAN", fails=True), Login("acct")
    hub = SimpleNamespace(accounts={"a": SimpleNamespace(name="Mum", tokens=mum)})
    notifier = SimpleNamespace(notify=lambda kind, message, key: told.append(message))
    for _ in range(3):
        await renew_logins(now, tried, main, hub, notifier)  # type: ignore[arg-type]
        now += timedelta(minutes=1)
    assert (main.calls, mum.calls) == (1, 1) and len(told) == 1 and "05 Jan" in told[0]
    now += timedelta(minutes=30)
    await renew_logins(now, tried, main, hub, notifier)  # type: ignore[arg-type]
    assert (main.calls, mum.calls) == (2, 1)
