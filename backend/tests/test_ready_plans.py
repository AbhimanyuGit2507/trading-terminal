"""What is kept ready for the big buttons, and the practice on collected prices. Neither may place an order."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.db.models import IntradayRunModel, PracticeDayModel, QuoteSampleModel
from app.schemas.domain import IntradayPress, LegQuoteSchema
from app.services.practice import KEEP_DAYS, Collector, Sample, pack, practise, try_ways, unpack
from app.services.ready_plans import ReadyPlans, decide_way
from tests.test_accounts import family  # noqa: F401
from tests.test_intraday import Room, room  # noqa: F401
from tests.test_intraday_runs import SIMPLE, Desk
from tests.test_intraday_sets import LIVE, PAPER
from tests.test_live_order_safety import CE, EXPIRY, PE


@pytest.fixture()
async def desk(room: Room) -> Desk:  # noqa: F811
    made = Desk(room)
    await made.plans(("x", SIMPLE))
    return made


def asks(mode: str = PAPER) -> IntradayPress:
    return IntradayPress(
        id=uuid.uuid4(), button="UP", trading_mode=mode, symbol="NIFTY", expiry=EXPIRY, match_premium=False  # type: ignore[arg-type]
    )


def ready(desk: Desk, money: float = 1e9) -> ReadyPlans:
    async def funds() -> float:
        return money

    return ReadyPlans(desk.room.desk, Collector(desk.room.home.sessions), funds, look_every_s=0)


async def test_every_button_has_its_answer(desk: Desk) -> None:
    got = await ready(desk).get(asks())
    assert got.live
    assert [leg.contract_id for leg in got.plans["UP"].legs] == [CE]
    assert [leg.contract_id for leg in got.plans["DOWN"].legs] == [PE]
    assert {leg.contract_id for leg in got.plans["SIDEWAYS"].legs} == {CE, PE}
    up = got.plans["UP"].legs[0]
    assert up.bid is not None and up.ask is not None and up.first_price is not None and up.limit_price is not None
    assert up.bid <= up.first_price <= up.ask and up.first_price < up.limit_price <= up.first_price * 1.021
    assert got.plans["UP"].text.startswith("Ready: buy ")
    assert {CE, PE} <= desk.room.desk.also_stream


async def test_looking_writes_nothing_and_sends_nothing(desk: Desk) -> None:
    plans = ready(desk)
    await plans.get(asks(LIVE))
    async with desk.room.home.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(IntradayRunModel)) == 0
    await desk.push("UP", LIVE)
    sent = len(desk.dad.posted)
    got = (await plans.get(asks(LIVE))).plans
    assert [(x.contract_id, x.side, x.closes) for x in got["DOWN"].legs] == [(CE, "SELL", True), (PE, "BUY", False)]
    assert (got["UP"].possible, got["UP"].text) == (False, "UP is running")
    assert [x.contract_id for x in got["SIDEWAYS"].legs] == [PE]
    assert len(desk.dad.posted) == sent


async def test_it_says_when_the_money_is_not_enough(desk: Desk) -> None:
    plans = ready(desk, money=10)
    await plans.get(asks(LIVE))
    for task in list(plans._tasks):
        await task
    got = (await plans.get(asks(LIVE))).plans["UP"]
    assert got.margin and got.enough is False


async def test_it_goes_on_after_a_restart_and_practises_in_the_evening(desk: Desk) -> None:
    await ready(desk).get(asks())
    first = ready(desk)
    await first.get(asks())
    await first.tick()
    await first.close()
    again = ready(desk)
    for _ in range(40):
        desk.room.now += timedelta(seconds=1)
        desk.room.price += 0.05
        await again.tick()
    desk.room.now = desk.room.now.replace(hour=16, minute=5)
    await again.tick()
    await again.tick()
    got = await again.practice()
    assert got.days == 1 and got.total is not None and got.total.cases >= 4
    async with desk.room.home.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(PracticeDayModel)) == 1


async def test_old_prices_are_thrown_away(desk: Desk) -> None:
    collector = Collector(desk.room.home.sessions)
    now = desk.room.now.replace(hour=16, minute=5)
    async with desk.room.home.sessions() as session:
        for ago in (1, KEEP_DAYS + 1):
            session.add(QuoteSampleModel(day=(now - timedelta(days=ago)).date(), contract_id=CE, start=0, data=pack(steady(40))))
        await session.commit()
    await collector.end_of_day(now)
    async with desk.room.home.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(QuoteSampleModel)) == 1


# --- Practice --------------------------------------------------------------------------------------


def steady(seconds: int, slope: float = 0.0, width: float = 1.0) -> list[Sample]:
    return [(33300 + i, 100 + slope * i, 100 + width + slope * i, 24000.0, 0.5, 0.0) for i in range(seconds)]


def test_packing_keeps_the_prices_and_is_small() -> None:
    samples = [(33300 + i, 100.05 + i % 7 * 0.05, 101.1, 24000.15 + i % 5, -0.512, 0.25) for i in range(300)]
    data = pack(samples)
    assert len(data) < 1500
    for was, now in zip(samples, unpack(data), strict=True):
        assert now == pytest.approx(was)


def test_what_each_way_would_have_cost() -> None:
    still = try_ways(steady(21), "BUY")
    assert still is not None
    assert still["fast"] == still["normal"] == still["wait"] == pytest.approx(0.4975, abs=0.001)
    falling = try_ways(steady(21, slope=-0.2), "BUY")
    rising = try_ways(steady(21, slope=0.2), "BUY")
    assert falling is not None and rising is not None
    assert falling["wait"] < falling["fast"] and rising["wait"] > rising["fast"]
    assert try_ways(steady(5), "BUY") is None


def test_cases_are_grouped_by_gap_and_movement() -> None:
    result = practise([steady(300)])
    assert set(result) == {"middle|calm"} and result["middle|calm"]["cases"] >= 18


def quote(bid: float, ask: float, delta: float = 0.5) -> LegQuoteSchema:
    return LegQuoteSchema.model_construct(contract_id=CE, bid=bid, ask=ask, ltp=(bid + ask) / 2, delta=delta)


def test_the_decision() -> None:
    q = quote(100, 101)
    assert decide_way("BUY", q, 0.0, None, False) == "NORMAL"
    assert decide_way("BUY", q, 5.0, None, False) == "FAST"  # the call goes up, and it is being bought
    assert decide_way("SELL", q, 5.0, None, False) == "WAIT"
    assert decide_way("BUY", q, 0.0, 99.0, False) == "WAIT"  # dearer than it was lately
    assert decide_way("BUY", q, 0.0, None, True) == "WAIT"
