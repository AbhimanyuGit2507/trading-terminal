"""Index levels: they may open and close real trades by themselves, so only where asked, only once, never blindly."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from app.db.models import IntradayLevelModel
from app.quant.mock_chain import MockChainData
from app.schemas.domain import (
    IntradayButtonsSchema,
    IntradayLevelCreate,
    IntradayLevelSchema,
    IntradayPlan,
    IntradayPlanLeg,
    IntradaySetCreate,
    IntradaySetLeg,
)
from app.services.intraday import IntradayError
from app.services.intraday_levels import choose_legs, moved
from tests.test_accounts import MUM, family  # noqa: F401
from tests.test_intraday import Room, room  # noqa: F401
from tests.test_intraday_sets import LIVE, PAPER, leave, refuse, sent, set_rules
from tests.test_live_order_safety import CE, EXPIRY, LOT, PE

STRIKE = float(CE.split(":")[3])


class Levels:
    """The room with an index that the test moves. UP buys the CE at the money, DOWN the PE."""

    def __init__(self, room: Room) -> None:  # noqa: F811
        self.room, self.spot = room, STRIKE
        self.known: float | None = STRIKE
        market = room.home.broker._market

        async def live_spot(symbol: str, now: datetime, within: timedelta = timedelta(0)) -> float | None:
            return self.known

        async def live_option_chain(symbol: str, expiry: date) -> MockChainData | None:
            chain, _ = await market.get_option_chain(symbol, expiry)
            return replace(chain, spot=self.known or 0.0, futures_price=0.0)

        market.live_spot = live_spot  # type: ignore[method-assign]
        market.live_option_chain = live_option_chain  # type: ignore[attr-defined]

    @property
    def dad(self) -> Any:
        return self.room.home.dad

    async def plan(self, side: str = "BUY") -> None:
        legs = [
            IntradayPlanLeg(id="c", side="BUY", kind="CE", offset=0, lots=1, up=True),
            IntradayPlanLeg(id="p", side=side, kind="PE", offset=0, lots=1, down=True),  # type: ignore[arg-type]
        ]
        async with self.room.home.sessions() as session:
            await self.room.desk.save_buttons(
                session, IntradayButtonsSchema(active="x", plans=[IntradayPlan(id="x", name="Mine", legs=legs)], boost=3)
            )

    async def put(self, button: str, kind: str, level: float, *, trades: bool = True, mode: str = LIVE, **extra: Any) -> uuid.UUID:
        if kind == "ENTRY":
            extra = {"expiry": EXPIRY, "confirmed": True, **extra}
        extra.setdefault("symbol", "NIFTY")
        req = IntradayLevelCreate(
            id=extra.pop("id", uuid.uuid4()), button=button, kind=kind, level=level, trades=trades,  # type: ignore[arg-type]
            trading_mode=mode, **extra,  # type: ignore[arg-type]
        )
        async with self.room.home.sessions() as session:
            await self.room.desk.levels.save(session, req)
        return req.id

    async def go(self, *prices: float | None, seconds: int = 1) -> None:
        """The index moves through these prices, one look at each."""
        for price in prices:
            self.known = price
            self.room.now += timedelta(seconds=seconds)
            await self.look()

    async def look(self) -> None:
        tasks = await self.room.desk.look_round()
        await asyncio.gather(*self.room.desk.levels._sending.values())
        await asyncio.gather(*tasks)

    async def settle(self) -> None:
        await self.look()
        await self.look()

    async def all(self) -> dict[uuid.UUID, IntradayLevelSchema]:
        return {level.id: level for level in (await self.room.state()).levels}

    async def press(self, button: str = "UP", mode: str = LIVE) -> Any:
        req = IntradaySetCreate(
            id=uuid.uuid4(), name=button, trading_mode=mode,  # type: ignore[arg-type]
            legs=[IntradaySetLeg(id="1", contract_id=CE if button == "UP" else PE, side="BUY", lots=1)],
        )
        async with self.room.home.sessions() as session:
            return await self.room.desk.open_set(session, req)


@pytest.fixture()
async def levels(room: Room) -> Levels:  # noqa: F811
    made = Levels(room)
    await made.plan()
    return made


# --- Entering ------------------------------------------------------------------------------------


async def test_opens_the_trade_when_the_level_is_crossed_and_only_once(levels: Levels) -> None:
    key = await levels.put("UP", "ENTRY", STRIKE + 20)
    await levels.go(STRIKE, STRIKE + 19.9)
    assert levels.dad.posted == []
    await levels.go(STRIKE + 21, STRIKE, STRIKE + 25, STRIKE)
    assert sent(levels.dad) == [("BUY", "CE")]
    level = (await levels.all())[key]
    assert level.status == "DONE" and f"rose to {STRIKE + 20:,.0f}" in (level.message or "")
    trade = (await levels.room.state()).trades[0]
    assert (trade.set_name, trade.status) == ("UP", "OPEN")
    assert any("UP was traded" in message for _, message in levels.room.told)


async def test_near_a_level_its_options_are_streamed_and_the_order_waits_for_them(levels: Levels) -> None:
    market = levels.room.home.broker._market
    asked: list[set[str]] = []
    market.keep_streaming = asked.append  # type: ignore[method-assign]
    market.is_streamed = lambda ids: set(ids) <= asked[-1]  # type: ignore[method-assign]
    await levels.put("UP", "ENTRY", STRIKE * 1.02)
    await levels.go(STRIKE)
    await asyncio.gather(*levels.room.desk.levels._preparing.values())
    await levels.look()
    assert CE not in asked[-1]  # too far away
    await levels.put("UP", "ENTRY", STRIKE + 20)
    await levels.go(STRIKE)
    await asyncio.gather(*levels.room.desk.levels._preparing.values())
    await levels.look()
    assert CE in asked[-1] and levels.dad.posted == []
    await levels.go(STRIKE + 20)
    assert sent(levels.dad) == [("BUY", "CE")]


async def test_a_level_below_the_price_is_reached_from_above(levels: Levels) -> None:
    await levels.put("DOWN", "ENTRY", STRIKE - 20)
    await levels.go(STRIKE + 100, STRIKE - 19)
    assert levels.dad.posted == []
    await levels.go(STRIKE - 20)
    assert sent(levels.dad) == [("BUY", "PE")]


async def test_an_alert_never_trades(levels: Levels) -> None:
    key = await levels.put("UP", "ENTRY", STRIKE + 20, trades=False, confirmed=False)
    await levels.go(STRIKE, STRIKE + 21, STRIKE, STRIKE + 30)
    assert levels.dad.posted == [] and (await levels.all())[key].status == "REACHED"
    assert [k for k, m in levels.room.told if "Nothing was traded" in m] == ["PRICE"]


async def test_real_money_needs_the_users_word_for_this_level(levels: Levels) -> None:
    with pytest.raises(IntradayError, match="Confirm first"):
        await levels.put("UP", "ENTRY", STRIKE + 20, confirmed=False)
    assert await levels.all() == {}
    await levels.put("UP", "ENTRY", STRIKE + 20, confirmed=False, mode=PAPER)


async def test_a_paper_level_opens_paper_only(levels: Levels) -> None:
    await levels.put("UP", "ENTRY", STRIKE + 20, mode=PAPER, boost=True)
    await levels.go(STRIKE, STRIKE + 20)
    trade = (await levels.room.state()).trades[0]
    assert (trade.trading_mode, trade.status, trade.lots) == (PAPER, "OPEN", 3)
    assert levels.dad.posted == []


async def test_the_other_accounts_get_it_too(levels: Levels) -> None:
    mum = await levels.room.add("Mum", MUM)
    await levels.put("UP", "ENTRY", STRIKE + 20, account_ids=[str(mum.id)])
    await levels.put("UP", "STOP", STRIKE - 20)
    await levels.go(STRIKE, STRIKE + 20)
    book = levels.room.home.mum
    assert (levels.dad.net(CE), book.net(CE)) == (LOT, LOT)
    await levels.go(STRIKE - 20)
    await levels.settle()
    assert (levels.dad.net(CE), book.net(CE)) == (0, 0)


async def test_a_real_level_does_nothing_real_while_the_app_is_on_paper(levels: Levels) -> None:
    """After a restart the app is on Paper until the user switches it back."""
    key = await levels.put("UP", "ENTRY", STRIKE + 20)
    levels.room.home.guard.active_execution_mode = "PAPER_LIVE"
    await levels.go(STRIKE, STRIKE + 20, STRIKE, STRIKE + 20)
    level = (await levels.all())[key]
    assert levels.dad.posted == [] and level.status == "FAILED" and "mode" in (level.message or "")


async def test_a_market_that_opens_beyond_the_level_is_not_chased(levels: Levels) -> None:
    levels.room.at(9, 0)
    key = await levels.put("UP", "ENTRY", STRIKE + 5_000)
    levels.room.at(9, 15)
    await levels.go(STRIKE + 5_050)
    level = (await levels.all())[key]
    assert levels.dad.posted == [] and level.status == "FAILED" and "already past" in (level.message or "")


async def test_a_level_passed_while_the_app_was_blind_or_off_is_not_traded(levels: Levels) -> None:
    first = await levels.put("UP", "ENTRY", STRIKE + 20)
    await levels.go(STRIKE)
    await levels.go(None, None, None, seconds=40)
    assert any("NOT being watched" in message for _, message in levels.room.told)
    await levels.go(STRIKE + 30)
    levels.known = STRIKE
    second = await levels.put("DOWN", "ENTRY", STRIKE - 20)
    levels.room.desk = levels.room.new_desk()  # a restart, with the price past the level afterwards
    await levels.go(STRIKE - 30)
    now = await levels.all()
    assert {now[first].status, now[second].status} == {"FAILED"} and levels.dad.posted == []


async def test_nothing_happens_outside_market_hours_or_on_another_day(levels: Levels) -> None:
    levels.room.at(15, 50)
    key = await levels.put("UP", "ENTRY", STRIKE + 5_000)
    saved = (await levels.all())[key]
    assert saved.day > levels.room.now.date()
    await levels.go(STRIKE + 6_000)
    assert (await levels.all())[key].status == "WAITING"
    levels.room.now = datetime.combine(saved.day, levels.room.now.time(), levels.room.now.tzinfo)
    await levels.look()
    assert (await levels.all())[key].status == "OFF" and levels.dad.posted == []


async def test_a_refused_order_is_told_and_not_tried_again(levels: Levels) -> None:
    refuse(levels.dad, "BUY")
    key = await levels.put("UP", "ENTRY", STRIKE + 20)
    await levels.go(STRIKE, STRIKE + 20, STRIKE, STRIKE + 21)
    assert len(levels.dad.posted) == 1
    assert "margin exceeds" in ((await levels.all())[key].message or "")


async def test_the_rules_hold_for_levels_too(levels: Levels) -> None:
    await set_rules(levels.room, {"kind": "MAX_TRADES", "value": 1})
    await levels.press("DOWN")
    key = await levels.put("UP", "ENTRY", STRIKE + 20)
    await levels.go(STRIKE, STRIKE + 20)
    level = (await levels.all())[key]
    assert level.status == "FAILED" and "1 trades a day" in (level.message or "") and len(levels.dad.posted) == 1


async def test_exit_all_and_the_kill_switch_call_entries_off(levels: Levels) -> None:
    first = await levels.put("UP", "ENTRY", STRIKE + 20)
    alert = await levels.put("DOWN", "ENTRY", STRIKE - 20, trades=False)
    await leave(levels.room)
    now = await levels.all()
    assert (now[first].status, now[alert].status) == ("OFF", "WAITING")
    second = await levels.put("UP", "ENTRY", STRIKE + 20)
    levels.room.now += timedelta(seconds=1)
    levels.room.desk.trading_stopped()
    await levels.go(STRIKE, STRIKE + 20)
    assert (await levels.all())[second].status == "OFF" and levels.dad.posted == []


async def test_a_crash_while_sending_never_sends_twice(levels: Levels) -> None:
    key = await levels.put("UP", "ENTRY", STRIKE + 20)
    async with levels.room.home.sessions() as session:
        row = await session.get(IntradayLevelModel, key)
        assert row is not None
        row.status, row.acted_at = "BUSY", levels.room.now.astimezone(UTC)
        await session.commit()
    await levels.go(STRIKE, STRIKE + 20)
    assert (await levels.all())[key].status == "BUSY"
    await levels.go(STRIKE + 20, seconds=200)
    level = (await levels.all())[key]
    assert (level.status, levels.dad.posted) == ("FAILED", []) and "Nothing was sent" in (level.message or "")


async def test_two_servers_open_one_trade(levels: Levels) -> None:
    await levels.put("UP", "ENTRY", STRIKE + 20)
    other = levels.room.new_desk()
    await levels.go(STRIKE)
    await other.look_round()
    levels.known = STRIKE + 20
    await asyncio.gather(levels.room.desk.look_round(), other.look_round())
    await asyncio.gather(*levels.room.desk.levels._sending.values(), *other.levels._sending.values())
    assert len(levels.dad.posted) == 1


# --- Trailing ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("above", "prices", "ends"),
    [
        (True, [100, 91, 90, 95, 79], 120 - 20),  # falls 21: two steps of 10
        (True, [100, 119], 120),
        (False, [100, 105, 131, 110], 80 + 30),
        (False, [100, 70], 80),
    ],
)
def test_a_trailed_level_follows_in_steps_and_never_goes_back(above: bool, prices: list[float], ends: float) -> None:
    level, mark = (120.0 if above else 80.0), None
    for price in prices:
        level, mark = moved(above, level, 10, mark, price)  # type: ignore[arg-type]
    assert level == ends


async def test_a_trailed_entry_follows_the_index(levels: Levels) -> None:
    key = await levels.put("UP", "ENTRY", STRIKE + 20, trail=10)
    await levels.go(STRIKE - 10, STRIKE - 31)
    level = (await levels.all())[key]
    assert (level.first_level, level.level) == (STRIKE + 20, STRIKE - 10)
    await levels.go(STRIKE - 9)
    assert sent(levels.dad) == [("BUY", "CE")]


async def test_a_trailed_stop_locks_in_the_move(levels: Levels) -> None:
    await levels.press()
    await levels.put("UP", "STOP", STRIKE - 50, trail=25)
    await levels.go(STRIKE, STRIKE + 100, STRIKE + 51)
    assert len(levels.dad.posted) == 1
    await levels.go(STRIKE + 50)
    await levels.settle()
    assert sent(levels.dad) == [("BUY", "CE"), ("SELL", "CE")]


async def test_a_trailed_target_lets_the_profit_run(levels: Levels) -> None:
    await levels.press()
    key = await levels.put("UP", "TARGET", STRIKE + 100, trail=30)
    await levels.go(STRIKE, STRIKE + 100, STRIKE + 160, STRIKE + 131)
    assert len(levels.dad.posted) == 1 and (await levels.all())[key].passed
    await levels.go(STRIKE + 130)
    await levels.settle()
    assert levels.dad.net(CE) == 0
    level = (await levels.all())[key]
    assert level.status == "DONE" and "came back 30 points" in (level.message or "")


# --- Leaving -------------------------------------------------------------------------------------


async def test_an_exit_closes_only_its_own_buttons_trades(levels: Levels) -> None:
    await levels.press("UP")
    await levels.press("DOWN")
    key = await levels.put("DOWN", "STOP", STRIKE + 50)
    await levels.go(STRIKE + 49)
    assert len(levels.dad.posted) == 2
    await levels.go(STRIKE + 51)
    await levels.settle()
    assert (levels.dad.net(CE), levels.dad.net(PE)) == (LOT, 0)
    assert (await levels.all())[key].status == "DONE"
    assert any("NIFTY rose to" in message and "is closed" in message for _, message in levels.room.told)


async def test_a_real_exit_works_also_after_a_restart_on_paper(levels: Levels) -> None:
    await levels.press()
    await levels.put("UP", "STOP", STRIKE - 50)
    levels.room.home.guard.active_execution_mode = "PAPER_LIVE"
    levels.room.desk = levels.room.new_desk()
    await levels.go(STRIKE - 60)
    await levels.settle()
    assert levels.dad.net(CE) == 0


async def test_exits_that_only_tell(levels: Levels) -> None:
    await levels.press()
    key = await levels.put("UP", "TARGET", STRIKE + 50, trades=False)
    await levels.go(STRIKE + 51, STRIKE, STRIKE + 51)
    await levels.settle()
    assert levels.dad.net(CE) == LOT and (await levels.all())[key].status == "REACHED"
    assert sum("Nothing was closed" in message for _, message in levels.room.told) == 1


async def test_a_paper_exit_leaves_the_real_trade_alone(levels: Levels) -> None:
    await levels.press(mode=LIVE)
    await levels.press(mode=PAPER)
    await levels.put("UP", "STOP", STRIKE - 50, mode=PAPER)
    await levels.go(STRIKE - 60)
    await levels.settle()
    assert {t.trading_mode: t.status for t in (await levels.room.state()).trades} == {LIVE: "OPEN", PAPER: "CLOSED"}


async def test_all_leaves_at_an_index_level_and_calls_the_entries_off(levels: Levels) -> None:
    await levels.press("UP")
    await levels.press("DOWN")
    entry = await levels.put("SIDEWAYS", "ENTRY", STRIKE + 500)
    await levels.put("ALL", "STOP", STRIKE + 50, above=True)
    low = await levels.put("ALL", "STOP", STRIKE - 50, above=False)
    await levels.go(STRIKE - 51)
    await levels.settle()
    assert levels.dad.positions == []
    now = await levels.all()
    assert (now[entry].status, now[low].status) == ("OFF", "DONE")


@pytest.mark.parametrize(("kind", "price"), [("TARGET", 100 + 2_600 / LOT), ("STOP", 100 - 2_600 / LOT)])
async def test_overall_target_and_stop_in_rupees(levels: Levels, kind: str, price: float) -> None:
    await levels.press("UP")
    await levels.press("DOWN")
    await levels.put("ALL", kind, 2_000, symbol=None)
    await levels.go(STRIKE)
    levels.room.prices[CE] = (100 + price) / 2
    await levels.go(STRIKE)
    assert len(levels.dad.posted) == 2
    levels.room.prices[CE] = price
    await levels.go(STRIKE)
    await levels.settle()
    assert levels.dad.positions == []
    assert any(f"Overall {'target' if kind == 'TARGET' else 'stop loss'}" in message for _, message in levels.room.told)


async def test_the_overall_stop_follows_the_profit(levels: Levels) -> None:
    await levels.press("UP")
    key = await levels.put("ALL", "STOP", 1_000, symbol=None, trail=500)
    await levels.go(STRIKE)
    levels.room.price = 100 + 2_010 / LOT
    await levels.go(STRIKE)
    level = (await levels.all())[key]
    assert (level.first_level, level.level) == (-1_000, 1_000)
    levels.room.price = 100 + 990 / LOT
    await levels.go(STRIKE)
    await levels.settle()
    assert levels.dad.net(CE) == 0


async def test_an_unknown_price_closes_nothing_and_is_told(levels: Levels) -> None:
    await levels.press("UP")
    await levels.put("ALL", "STOP", 100, symbol=None)
    levels.room.live = False
    await levels.go(STRIKE, STRIKE, STRIKE, seconds=40)
    assert len(levels.dad.posted) == 1
    assert any("NOT being watched" in message for _, message in levels.room.told)


async def test_a_used_exit_does_not_wait_for_the_next_trade(levels: Levels) -> None:
    await levels.press()
    key = await levels.put("UP", "STOP", STRIKE - 50)
    await levels.go(STRIKE)
    await leave(levels.room)
    await levels.go(STRIKE)
    assert (await levels.all())[key].status == "OFF"


async def test_an_exit_set_before_the_trade_waits_for_it(levels: Levels) -> None:
    key = await levels.put("UP", "STOP", STRIKE - 50)
    await levels.go(STRIKE - 60)
    assert (await levels.all())[key].status == "WAITING"
    with pytest.raises(IntradayError, match="is set to close below"):
        await levels.press()  # it would be closed at once
    assert levels.dad.posted == []
    levels.known = STRIKE
    await levels.press()
    await levels.go(STRIKE, STRIKE - 50)
    await levels.settle()
    assert levels.dad.net(CE) == 0


async def test_an_exit_on_the_wrong_side_of_an_open_trade_is_refused(levels: Levels) -> None:
    await levels.press()
    with pytest.raises(IntradayError, match="already above"):
        await levels.put("UP", "TARGET", STRIKE - 10)


# --- Setting them --------------------------------------------------------------------------------


async def test_a_new_level_takes_the_place_of_the_old_one(levels: Levels) -> None:
    old = await levels.put("UP", "ENTRY", STRIKE + 20)
    new = await levels.put("UP", "ENTRY", STRIKE + 40)
    both = [await levels.put("SIDEWAYS", "STOP", STRIKE + 90, above=True), await levels.put("SIDEWAYS", "STOP", STRIKE - 90, above=False)]
    assert set(await levels.all()) == {new, *both} and old != new
    async with levels.room.home.sessions() as session:
        await levels.room.desk.levels.remove(session, new)
    await levels.go(STRIKE, STRIKE + 45)
    assert levels.dad.posted == []


async def test_what_can_not_work_is_refused(levels: Levels) -> None:
    with pytest.raises(IntradayError, match="right now"):
        await levels.put("UP", "ENTRY", STRIKE)
    with pytest.raises(IntradayError, match="expiry is over"):
        await levels.put("UP", "ENTRY", STRIKE + 20, expiry=EXPIRY - timedelta(days=30))
    with pytest.raises(ValidationError):
        await levels.put("ALL", "ENTRY", STRIKE + 20)
    with pytest.raises(ValidationError):
        await levels.put("SIDEWAYS", "STOP", STRIKE + 20)
    async with levels.room.home.sessions() as session:
        await levels.room.desk.save_buttons(session, IntradayButtonsSchema())
    with pytest.raises(IntradayError, match="Configure"):
        await levels.put("UP", "ENTRY", STRIKE + 20)


async def test_the_server_picks_the_strikes_like_the_page(levels: Levels) -> None:
    chain, _ = await levels.room.home.broker._market.get_option_chain("NIFTY", EXPIRY)
    at = min(range(len(chain.rows)), key=lambda i: abs(chain.rows[i].strike - chain.spot))
    leg = IntradayPlanLeg(id="1", side="SELL", kind="CE", offset=2, lots=1, up=True)

    def pick(*legs: IntradayPlanLeg, match: bool = False, basis: str = "spot", of: MockChainData = chain) -> list[str]:
        return [x.contract_id for x in choose_legs(list(legs), of, boost=1, match_premium=match, basis=basis)]

    assert pick(leg) == [chain.rows[at + 2].ce_contract_id]
    moved_on = replace(chain, futures_price=chain.rows[at + 1].strike)
    assert pick(leg, basis="fut", of=moved_on) == [chain.rows[at + 3].ce_contract_id]
    assert pick(leg, basis="fut", of=replace(chain, futures_price=0.0)) == pick(leg)
    priced = leg.model_copy(update={"premium": chain.rows[at + 4].ce_ltp})
    assert pick(priced, match=True) == [chain.rows[at + 4].ce_contract_id]
    twin = priced.model_copy(update={"id": "2"})
    assert len(set(pick(priced, twin, match=True))) == 2
    with pytest.raises(IntradayError, match="No CE costs"):
        pick(leg.model_copy(update={"premium": 90_000.0}), match=True)
    with pytest.raises(IntradayError, match="not in the list"):
        pick(leg.model_copy(update={"offset": 60}))
