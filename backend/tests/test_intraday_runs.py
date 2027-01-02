"""UP, DOWN and SIDEWAYS for strategies that run: what is closed, what is opened, and what is left alone."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import pytest

from app.quant.mock_chain import MockChainData
from app.schemas.domain import (
    IntradayButtonsSchema,
    IntradayExitRequest,
    IntradayMarker,
    IntradayMoveLeg,
    IntradayOrdersSchema,
    IntradayPlan,
    IntradayPlanLeg,
    IntradayPress,
    IntradayRunChange,
    IntradayRunKey,
    IntradayRunLeg,
    IntradayRunMove,
    IntradayRunSchema,
    IntradayTradeUpdate,
)
from app.services.automatic import set_automatic_real
from app.services.intraday import IntradayError
from app.services.intraday_runs import choose_strikes
from tests.test_accounts import family  # noqa: F401
from tests.test_intraday import Room, room  # noqa: F401
from tests.test_intraday_levels import STRIKE, Levels
from tests.test_intraday_sets import LIVE, PAPER, refuse, sent
from tests.test_live_order_safety import CE, EXPIRY, LOT, PE


def leg(name: str, side: str, kind: str, **extra: Any) -> IntradayPlanLeg:
    return IntradayPlanLeg(id=name, side=side, kind=kind, **extra)  # type: ignore[arg-type]


SIMPLE = [leg("c", "BUY", "CE", up=True), leg("p", "BUY", "PE", down=True)]


class Desk(Levels):
    """UP buys the call at the money, DOWN the put."""

    async def plans(self, *plans: tuple[str, list[IntradayPlanLeg]], active: str = "x") -> None:
        made = [IntradayPlan(id=i, name=f"Plan {i}", legs=legs) for i, legs in plans]
        async with self.room.home.sessions() as session:
            await self.room.desk.save_buttons(session, IntradayButtonsSchema(active=active, plans=made))

    async def push(self, button: str, mode: str = PAPER, **extra: Any) -> IntradayOrdersSchema:
        req = IntradayPress(
            id=extra.pop("id", uuid.uuid4()), button=button, trading_mode=mode, symbol="NIFTY", expiry=EXPIRY,  # type: ignore[arg-type]
            **{"match_premium": False, **extra},
        )
        self.room.now += timedelta(seconds=1)
        async with self.room.home.sessions() as session:
            return await self.room.desk.runs.press(session, req)

    def key(self, mode: str = PAPER) -> dict[str, Any]:
        return {"trading_mode": mode, "symbol": "NIFTY", "expiry": EXPIRY}

    async def mode(self, mode: str, trading: str = PAPER) -> None:
        async with self.room.home.sessions() as session:
            await self.room.desk.runs.set_mode(session, IntradayRunKey(**self.key(trading)), mode)  # type: ignore[arg-type]

    async def mark(self, kind: str, at: float, trading: str = PAPER, **extra: Any) -> uuid.UUID:
        req = IntradayMarker(id=uuid.uuid4(), kind=kind, level=at, **self.key(trading), **extra)  # type: ignore[arg-type]
        async with self.room.home.sessions() as session:
            await self.room.desk.levels.mark(session, req)
        return req.id

    async def do(self, what: str, of: uuid.UUID) -> Any:
        async with self.room.home.sessions() as session:
            return await getattr(self.room.desk.levels, what)(session, of)

    async def runs(self, closed: bool = False) -> list[IntradayRunSchema]:
        return [r for r in (await self.room.state()).runs if r.closed == closed]

    async def held(self, mode: str = PAPER) -> set[tuple[str, str]]:
        """The leg and the lots of everything that is open."""
        trades = (await self.room.state()).trades
        return {(t.leg_id, t.contract_id) for t in trades if t.open_lots and t.trading_mode == mode}


@pytest.fixture()
async def desk(room: Room) -> Desk:  # noqa: F811
    made = Desk(room)
    await made.plans(("x", SIMPLE))
    return made


C, P = ("c", CE), ("p", PE)


# --- The table of the buttons --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "button", "after"),
    [
        ([], "UP", {C}), ([], "DOWN", {P}), ([], "SIDEWAYS", {C, P}),
        (["UP"], "UP", {C}), (["UP"], "DOWN", {P}), (["UP"], "SIDEWAYS", {C, P}),
        (["DOWN"], "UP", {C}), (["DOWN"], "DOWN", {P}), (["DOWN"], "SIDEWAYS", {C, P}),
        (["SIDEWAYS"], "UP", {C}), (["SIDEWAYS"], "DOWN", {P}), (["SIDEWAYS"], "SIDEWAYS", {C, P}),
    ],
)
async def test_what_each_button_does(desk: Desk, first: list[str], button: str, after: set[Any]) -> None:
    for pressed in first:
        await desk.push(pressed)
    before = {t.id for t in (await desk.room.state()).trades}
    done = await desk.push(button)
    assert await desk.held() == after
    made = {t.id for t in (await desk.room.state()).trades} - before
    running = {"UP": {C}, "DOWN": {P}, "SIDEWAYS": {C, P}}[first[0]] if first else set()
    assert len(made) == len(after - running), "what runs is never bought a second time"
    assert ("already running" in (done.problem or "")) == (after == running)


async def test_real_money_closes_first_and_then_opens(desk: Desk) -> None:
    await desk.push("UP", LIVE)
    await desk.push("DOWN", LIVE)
    assert sent(desk.dad) == [("BUY", "CE"), ("SELL", "CE"), ("BUY", "PE")]
    assert desk.dad.net(PE) == LOT and desk.dad.net(CE) == 0


async def test_a_leg_of_both_sides_stays(desk: Desk) -> None:
    await desk.plans(("x", [leg("c", "SELL", "CE", up=True, down=True), leg("p", "BUY", "PE", down=True)]))
    await desk.push("UP")
    first = (await desk.room.state()).trades[0].id
    await desk.push("DOWN")
    assert await desk.held() == {C, P} and first in {t.id for t in (await desk.room.state()).trades if t.open_lots}


async def test_nothing_new_while_the_old_side_can_not_be_closed(desk: Desk) -> None:
    await desk.push("UP", LIVE)
    refuse(desk.dad, "SELL")
    done = await desk.push("DOWN", LIVE)
    assert "DOWN was not opened" in (done.problem or "") and desk.dad.net(PE) == 0


async def test_not_enough_money_for_the_new_side_still_closes_the_old_one(desk: Desk) -> None:
    await desk.push("UP", LIVE)
    desk.dad.funds = 0
    done = await desk.push("DOWN", LIVE)
    assert desk.dad.net(CE) == 0 == desk.dad.net(PE)
    assert "The other side was closed, but DOWN was not opened" in (done.problem or "")


async def test_the_same_press_twice_trades_once(desk: Desk) -> None:
    same = uuid.uuid4()
    await desk.push("UP", LIVE, id=same)
    await leave_all(desk, LIVE)
    await desk.push("UP", LIVE, id=same)
    assert sent(desk.dad) == [("BUY", "CE"), ("SELL", "CE")]


async def leave_all(desk: Desk, mode: str, run_id: uuid.UUID | None = None) -> IntradayOrdersSchema:
    async with desk.room.home.sessions() as session:
        return await desk.room.desk.exit_all(session, IntradayExitRequest(trading_mode=mode, run_id=run_id))  # type: ignore[arg-type]


async def test_an_option_that_left_by_its_stop_is_not_bought_again(desk: Desk) -> None:
    await desk.plans(("x", [leg("c", "BUY", "CE", up=True), leg("p", "SELL", "PE", up=True)]))
    await desk.mode("AUTOMATIC")
    await desk.push("UP")
    bought = next(t for t in (await desk.room.state()).trades if t.side == "BUY")
    await desk.room.change(bought, stop_price=90.0)
    desk.room.prices[CE] = 80.0
    await desk.settle()
    assert await desk.held() == {P}
    assert "already running" in ((await desk.push("UP")).problem or "")
    assert await desk.held() == {P}


# --- Several strategies ---------------------------------------------------------------------------

SOLD = [leg("sc", "SELL", "CE", up=True, lots=2), leg("sp", "BUY", "PE", down=True)]


async def test_choosing_another_strategy_keeps_the_old_one(desk: Desk) -> None:
    await desk.push("UP")
    await desk.plans(("x", SIMPLE), ("y", SIMPLE), active="y")
    await desk.push("DOWN")  # only the new one acts
    runs = {r.plan_id: r for r in await desk.runs()}
    assert (runs["x"].running, runs["x"].current) == (["UP"], False)
    assert (runs["y"].running, runs["y"].current) == (["DOWN"], True)
    await leave_all(desk, PAPER, runs["x"].id)
    assert await desk.held() == {P}


async def test_the_buttons_move_every_ticked_strategy(desk: Desk) -> None:
    await desk.push("UP", LIVE)
    old = (await desk.runs())[0]
    await desk.plans(("x", SIMPLE), ("y", SIMPLE), active="y")
    assert not (await desk.runs())[0].follows
    async with desk.room.home.sessions() as session:
        await desk.room.desk.runs.change(session, old.id, IntradayRunChange(follows=True))
    await desk.push("DOWN", LIVE)
    assert desk.dad.net(PE) == 2 * LOT and desk.dad.net(CE) == 0
    # Both hold the same option. Closing one leaves the other.
    first = next(r for r in await desk.runs() if r.plan_id == "x")
    await leave_all(desk, LIVE, first.id)
    assert desk.dad.net(PE) == LOT
    await leave_all(desk, LIVE)
    assert desk.dad.net(PE) == 0


async def test_the_opposite_of_what_another_strategy_holds_is_refused(desk: Desk) -> None:
    await desk.push("UP", LIVE)
    await desk.plans(("x", SIMPLE), ("y", [leg("c", "SELL", "CE", up=True)]), active="y")
    with pytest.raises(IntradayError, match="cancel each other out"):
        await desk.push("UP", LIVE)
    assert desk.dad.net(CE) == LOT


async def test_open_legs_become_part_of_the_new_strategy(desk: Desk) -> None:
    await desk.plans(("x", [leg("c", "SELL", "CE", up=True)]))
    await desk.push("UP")
    old, trade = (await desk.runs())[0], (await desk.room.state()).trades[0]
    await desk.plans(("x", SIMPLE), ("y", SOLD), active="y")
    async with desk.room.home.sessions() as session:
        move = desk.room.desk.runs.move
        with pytest.raises(IntradayError, match="does not fit"):
            await move(session, old.id, IntradayRunMove(plan_id="y", legs=[IntradayMoveLeg(trade_id=trade.id, leg_id="sp")]))
    async with desk.room.home.sessions() as session:
        await move(session, old.id, IntradayRunMove(plan_id="y", legs=[IntradayMoveLeg(trade_id=trade.id, leg_id="sc")]))
    runs = await desk.runs()
    assert [(r.plan_id, r.running) for r in runs] == [("y", ["UP"])]
    await desk.push("UP")  # two lots are wanted and one is there
    lots = [t.lots for t in (await desk.room.state()).trades]
    assert lots == [1, 1] and "already running" in ((await desk.push("UP")).problem or "")


async def test_a_finished_strategy_starts_fresh(desk: Desk) -> None:
    await desk.push("UP")
    level = await desk.mark("ENTRY", STRIKE - 50, button="DOWN")
    first = (await desk.runs())[0]
    await leave_all(desk, PAPER, first.id)
    await desk.look()
    assert (await desk.all())[level].status == "OFF"
    await desk.push("UP")
    assert (await desk.runs())[0].id != first.id


# --- Boost and Match premium ----------------------------------------------------------------------


async def test_boost_adds_the_other_half_of_a_future(desk: Desk) -> None:
    await desk.plans(("x", [leg("p", "SELL", "PE", up=True), leg("c", "SELL", "CE", down=True)]))
    await desk.push("UP", boost=True)
    assert {(t.side, t.contract_id) for t in (await desk.room.state()).trades} == {("SELL", PE), ("BUY", CE)}
    await desk.push("DOWN", boost=True)
    now = [t for t in (await desk.room.state()).trades if t.open_lots]
    assert {(t.side, t.contract_id) for t in now} == {("SELL", CE), ("BUY", PE)}
    with pytest.raises(IntradayError, match="UP or DOWN only"):
        await desk.push("SIDEWAYS", boost=True)


async def test_boost_needs_exactly_one_leg(desk: Desk) -> None:
    await desk.plans(("x", [leg("c", "BUY", "CE", up=True), leg("p", "SELL", "PE", up=True)]))
    with pytest.raises(IntradayError, match="exactly one leg"):
        await desk.push("UP", boost=True)


def _run_leg(side: str, kind: str, offset: int = 0) -> tuple[IntradayRunLeg, int]:
    return IntradayRunLeg(id=f"{side}{kind}", side=side, kind=kind, offset=offset), 1  # type: ignore[arg-type]


async def test_match_premium_takes_the_next_dearer_strike(desk: Desk) -> None:
    chain, _ = await desk.room.home.broker._market.get_option_chain("NIFTY", EXPIRY)
    at = min(range(len(chain.rows)), key=lambda i: abs(chain.rows[i].strike - chain.spot))

    def pick(*legs: Any, dearer: float | None = None, of: MockChainData = chain) -> list[str]:
        return [x.contract_id for x in choose_strikes(list(legs), of, basis="spot", dearer_than=dearer)[0]]

    sold, guard = _run_leg("SELL", "CE"), _run_leg("BUY", "CE", 2)
    assert pick(sold) == [chain.rows[at].ce_contract_id]
    dearer = chain.rows[at + 3].ce_ltp + 0.01
    assert pick(sold, dearer=dearer) == [chain.rows[at + 2].ce_contract_id]
    assert pick(sold, guard, dearer=dearer) == [chain.rows[at + 2].ce_contract_id, chain.rows[at + 4].ce_contract_id]
    chosen, notes = choose_strikes([sold], chain, basis="spot", dearer_than=90_000.0)
    assert chosen[0].contract_id == chain.rows[at].ce_contract_id and "at the money" in notes[0]
    with pytest.raises(IntradayError, match="not in the list"):
        pick(_run_leg("SELL", "CE", 60))


# --- The mode --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("mode", "status"), [("MANUAL", "REACHED"), ("ASSISTED", "ASKING"), ("AUTOMATIC", "DONE")])
async def test_an_entry_marker_does_what_the_mode_says(desk: Desk, mode: str, status: str) -> None:
    await desk.mode(mode)
    level = await desk.mark("ENTRY", STRIKE + 20, button="UP")
    await desk.go(STRIKE, STRIKE + 20)
    assert (await desk.all())[level].status == status
    assert await desk.held() == ({C} if mode == "AUTOMATIC" else set())
    if mode == "ASSISTED":
        await desk.do("act", level)
        assert await desk.held() == {C}
        with pytest.raises(IntradayError, match="no longer waiting"):
            await desk.do("act", level)


async def test_real_money_asks_until_the_admin_allows_it(desk: Desk) -> None:
    await desk.mode("AUTOMATIC", LIVE)
    await desk.push("UP", LIVE)
    level = await desk.mark("STOP", STRIKE - 20, LIVE)
    assert (await desk.runs())[0].asks
    await desk.go(STRIKE, STRIKE - 25, STRIKE - 25)
    assert (await desk.all())[level].status == "ASKING" and desk.dad.net(CE) == LOT
    async with desk.room.home.sessions() as session:
        await set_automatic_real(session, True)
    await desk.do("dismiss", level)
    await desk.go(STRIKE, STRIKE - 25, STRIKE - 25, STRIKE - 25)
    assert desk.dad.net(CE) == 0 and sent(desk.dad)[-1] == ("SELL", "CE")
    assert desk.dad.posted[-1]["orderType"] == "MARKET"


async def test_keeping_it_open_waits_until_the_price_was_back(desk: Desk) -> None:
    await desk.push("UP")
    level = await desk.mark("STOP", STRIKE - 20)
    await desk.go(STRIKE, STRIKE - 25)
    await desk.do("dismiss", level)
    told = len(desk.room.told)
    await desk.go(STRIKE - 30, STRIKE - 21)
    assert ((await desk.all())[level].status, len(desk.room.told)) == ("REACHED", told)
    await desk.go(STRIKE, STRIKE - 20)
    assert (await desk.all())[level].status == "ASKING"
    await desk.do("act", level)
    assert await desk.held() == set()


async def test_a_trailing_marker_follows_and_never_goes_back(desk: Desk) -> None:
    await desk.mode("AUTOMATIC")
    await desk.push("UP")
    level = await desk.mark("TRAIL", STRIKE - 20)
    await desk.go(STRIKE, STRIKE + 50, STRIKE + 40)
    assert (await desk.all())[level].level == pytest.approx(STRIKE + 30, abs=2)
    await desk.go(STRIKE + 28, STRIKE + 28, STRIKE + 28)
    assert await desk.held() == set()


@pytest.mark.parametrize(("kind", "at", "price"), [("TARGET", 3.0, 104.0), ("STOP", -2.0, 97.0)])
async def test_levels_in_percent_of_the_margin(desk: Desk, kind: str, at: float, price: float) -> None:
    await desk.mode("AUTOMATIC")
    desk.room.price = 100.0
    await desk.push("UP")
    await desk.look()
    await asyncio.gather(*desk.room.desk.runs._asking.values())
    run = (await desk.runs())[0]
    assert run.margin == pytest.approx(101 * LOT)  # only bought: what it cost
    await desk.mark(kind, at, unit="PCT")
    await desk.settle()
    assert await desk.held() == {C}
    desk.room.price = price + (1 if kind == "TARGET" else 0)
    await desk.settle()
    await desk.settle()
    assert await desk.held() == set()


async def test_a_level_for_the_other_direction_is_switched_off(desk: Desk) -> None:
    await desk.push("UP")
    stop, pct = await desk.mark("STOP", STRIKE - 20), await desk.mark("TARGET", 5.0, unit="PCT")
    with pytest.raises(IntradayError, match="below the price"):
        await desk.mark("STOP", STRIKE + 20)
    await desk.push("DOWN")
    levels = await desk.all()
    assert (levels[stop].status, levels[pct].status) == ("OFF", "WAITING")


@pytest.mark.parametrize(("mode", "state", "open_now"), [("MANUAL", "SEEN", True), ("ASSISTED", "ASKING", True), ("AUTOMATIC", None, False)])
async def test_the_stop_of_one_option_follows_the_mode(desk: Desk, mode: str, state: str | None, open_now: bool) -> None:
    await desk.mode(mode)
    await desk.push("UP")
    trade = (await desk.room.state()).trades[0]
    async with desk.room.home.sessions() as session:
        await desk.room.desk.change(session, trade.id, IntradayTradeUpdate(stop_price=90.0))
    desk.room.price = 85.0
    await desk.settle()
    now = (await desk.room.state()).trades[0]
    assert (now.alert.state if now.alert else None, bool(now.open_lots)) == (state, open_now)
    if open_now:
        desk.room.price = 95.0
        await desk.settle()
        assert (await desk.room.state()).trades[0].alert is None


async def test_slippage_is_shown(desk: Desk) -> None:
    await desk.push("UP")
    trade, run = (await desk.room.state()).trades[0], (await desk.runs())[0]
    assert trade.slippage_pct == run.slippage_pct == 1.0  # bought at 101 while the last price was 100
