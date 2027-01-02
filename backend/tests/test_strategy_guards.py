"""Stop losses and targets that may close real money, so: only once, never more than is open, never unasked."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.api.deps import (
    get_account_hub,
    get_dhan_broker,
    get_execution_provider,
    get_notifier,
    get_strategy_guards,
)
from app.db.models import StrategyGuardModel, StrategyModel, VirtualOrderModel
from app.db.session import get_db_session
from app.providers.margin_provider import StressMarginProvider
from app.schemas.domain import BatchOrderRequest, OrderLegInstruction
from app.schemas.guards import GuardLevel, GuardUpdate, LegLevels
from app.services.automatic import set_automatic_real
from app.services.guards import GuardError, StrategyGuards
from app.services.strategy_book import Book, keep_exits
from tests.test_accounts import MUM, Family, family  # noqa: F401
from tests.test_intraday import Room, room  # noqa: F401
from tests.test_live_order_safety import CE, EXPIRY, LOT, PE

REAL, PAPER = "DHAN_LIVE", "PAPER_LIVE"


def leg(leg_id: str, contract: str, side: str, lots: int = 1, mode: str | None = REAL, **extra: Any) -> dict[str, Any]:
    return {
        "leg_id": leg_id, "contract_id": contract, "symbol": "NIFTY", "expiry": EXPIRY.isoformat(), "strike": 24400,
        "option_type": contract[-2:], "side": side, "lots": lots, "lot_size": LOT, "entry_price": 100.0,
        "entry_iv": 0.14, "placed_mode": mode, **extra,
    }


class Watch:
    """A saved strategy, the guards, and a clock that the test sets."""

    def __init__(self, room: Room) -> None:  # noqa: F811
        self.room, self.home = room, room.home
        self.told: list[tuple[str, str, str]] = []
        self.home.dad.fill = lambda b: {  # a market order has no price of its own
            "orderStatus": "TRADED", "filledQty": b["quantity"], "averageTradedPrice": b["price"] or 131
        }
        self.guards = self.new_guards()

    def new_guards(self) -> StrategyGuards:
        """Another copy of the server."""
        home = self.home
        guards = StrategyGuards(
            home.sessions, home.hub, home.main, home.broker, home.broker._market, StressMarginProvider(),
            tell=lambda kind, message, key: self._tell(kind, message, key), clock=lambda: self.room.now,
        )
        guards.confirm = timedelta(0)
        return guards

    def _tell(self, kind: str, message: str, key: str) -> None:
        if key not in {k for _, _, k in self.told}:  # as the notifier does
            self.told.append((kind, message, key))

    async def save(self, legs: list[dict[str, Any]], name: str = "Fly", hold: bool = True) -> uuid.UUID:
        row = StrategyModel(name=name, symbol="NIFTY", legs_json=legs)
        async with self.home.sessions() as session:
            session.add(row)
            await session.commit()
        for one in legs:
            if hold and one["placed_mode"] == REAL:
                self.home.dad.move("111" if one["contract_id"] == CE else "222", one["side"], one["lots"] * LOT)
        return row.id

    async def set(self, sid: uuid.UUID, **req: Any) -> None:
        if "mode" in req:
            req.setdefault("confirmed", True)
        await self.guards.change(sid, GuardUpdate(**req))

    async def row(self, sid: uuid.UUID) -> StrategyModel:
        async with self.home.sessions() as session:
            row = await session.get(StrategyModel, sid)
            assert row is not None
            return row

    async def guard(self, sid: uuid.UUID) -> Any:
        async with self.home.sessions() as session:
            state = await self.guards.state(session)
        return next(g for g in state.guards if g.strategy_id == sid)

    async def allow_real(self, on: bool = True) -> None:
        async with self.home.sessions() as session:
            await set_automatic_real(session, on)

    async def tick(self, seconds: float = 1) -> None:
        self.room.now += timedelta(seconds=seconds)
        await self.guards.tick()

    @property
    def posted(self) -> list[dict[str, Any]]:
        return self.home.dad.posted


@pytest.fixture()
async def watch(room: Room) -> Watch:  # noqa: F811
    return Watch(room)


def _levels(stop: float | None = None, target: float | None = None) -> LegLevels:
    return LegLevels(stop=stop, target=target)


# --- The three modes -----------------------------------------------------------------------------


async def test_assisted_asks_once_and_one_click_closes_only_that_option(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL"), leg("p", PE, "BUY")])
    await watch.set(sid, legs={"c": _levels(stop=130)})
    await watch.tick()
    assert (await watch.guard(sid)).alerts == [] and watch.told == []

    watch.room.prices[CE] = 131
    await watch.tick()
    await watch.tick()
    (alert,) = (await watch.guard(sid)).alerts
    assert (alert.state, alert.level, alert.text) == (
        "RINGING", "leg:c:stop", "Stop loss of ₹130.00 reached, price ₹131.00"
    )
    assert len(watch.told) == 1 and "press Exit now" in watch.told[0][1]
    assert watch.posted == []  # asked, not sent

    await watch.guards.exit_now(sid, "leg:c:stop")
    assert [(o["transactionType"], o["orderType"], o["quantity"]) for o in watch.posted] == [("BUY", "LIMIT", LOT)]
    row = await watch.row(sid)
    assert [x["leg_id"] for x in row.legs_json] == ["p"]
    assert row.closed_legs_json[0]["leg_id"] == "c" and row.realized_pnl == Decimal(
        str(row.closed_legs_json[0]["realized_pnl"])
    )
    await watch.tick()
    guard = await watch.guard(sid)
    assert guard.alerts == [] and guard.exits == 1
    with pytest.raises(GuardError, match="Nothing is open"):
        await watch.guards.exit_now(sid, "leg:c:stop")
    assert len(watch.posted) == 1


async def test_manual_only_shows_it(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", mode=PAPER)])
    await watch.set(sid, mode="MANUAL", legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    await watch.tick()
    assert (await watch.guard(sid)).alerts[0].state == "REACHED" and watch.told == []
    watch.room.prices[CE] = 120
    await watch.tick()
    assert (await watch.guard(sid)).alerts == []


async def test_automatic_closes_at_the_market_sold_ones_first_and_only_once(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("p", PE, "BUY", 2), leg("c", CE, "SELL", 2)])
    await watch.set(sid, mode="AUTOMATIC", stop=GuardLevel(value=3000))
    watch.room.prices[CE] = 130  # 30 x 2 lots lost
    await watch.tick()
    for _ in range(4):
        await watch.tick()
    assert [(o["transactionType"], o["orderType"]) for o in watch.posted] == [("BUY", "MARKET"), ("SELL", "MARKET")]
    assert (watch.home.dad.net(CE), watch.home.dad.net(PE)) == (0, 0)
    row = await watch.row(sid)
    assert row.legs_json == [] and len(row.closed_legs_json) == 2
    assert [kind for kind, _, _ in watch.told] == ["ORDERS"] and "Stop loss of ₹3,000 reached" in watch.told[0][1]


async def test_admin_no_asks_instead_of_sending(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL")])
    paper = await watch.save([leg("c", CE, "SELL", mode=PAPER)], name="Paper")
    for one in (sid, paper):
        await watch.set(one, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    assert (await watch.guard(sid)).asks_first is True and (await watch.guard(paper)).asks_first is False
    watch.room.prices[CE] = 131
    await watch.tick()
    await watch.tick()
    assert watch.posted == [] and (await watch.guard(sid)).alerts[0].state == "RINGING"
    assert any("Automatic orders with real money are off" in m for _, m, _ in watch.told)
    assert (await watch.row(paper)).legs_json == []  # paper may always be automatic


async def test_mode_change_needs_a_yes_and_never_closes_at_once(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", mode=PAPER)])
    await watch.set(sid, legs={"c": _levels(stop=130)})
    with pytest.raises(GuardError, match="Confirm"):
        await watch.guards.change(sid, GuardUpdate(mode="AUTOMATIC"))
    watch.room.prices[CE] = 131
    with pytest.raises(GuardError, match="reached right now"):
        await watch.set(sid, mode="AUTOMATIC")
    assert (await watch.guard(sid)).mode == "ASSISTED"


# --- Keep it -------------------------------------------------------------------------------------


async def test_kept_level_is_silent_until_the_price_was_back(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", mode=PAPER)])
    await watch.set(sid, legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    await watch.tick()
    await watch.guards.keep(sid, "leg:c:stop")
    for price in (132, 140):
        watch.room.prices[CE] = price
        await watch.tick()
    assert (await watch.guard(sid)).alerts[0].state == "KEPT" and len(watch.told) == 1
    watch.room.prices[CE] = 125
    await watch.tick()
    assert (await watch.guard(sid)).alerts == []
    watch.room.prices[CE] = 130
    await watch.tick()
    assert (await watch.guard(sid)).alerts[0].state == "RINGING" and len(watch.told) == 2


# --- Whole strategy before single options ---------------------------------------------------------


async def test_the_whole_strategy_counts_first(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL"), leg("p", PE, "SELL")])
    await watch.set(sid, stop=GuardLevel(value=1500), legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131  # both levels at once
    await watch.tick()
    await watch.tick()
    assert [a.level for a in (await watch.guard(sid)).alerts] == ["strategy:stop"]
    await watch.guards.exit_now(sid, "strategy:stop")
    assert (await watch.row(sid)).legs_json == [] and len(watch.posted) == 2


async def test_level_in_per_cent_of_the_margin(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", mode=PAPER)])
    await watch.set(sid, target=GuardLevel(value=1, unit="PCT"))
    guard = await watch.guard(sid)
    assert guard.margin and guard.target.rupees == pytest.approx(guard.margin / 100, abs=0.01)
    watch.room.prices[CE] = 100 - guard.target.rupees / LOT - 1
    await watch.tick()
    assert (await watch.guard(sid)).alerts[0].level == "strategy:target"


async def test_levels_on_the_wrong_side_are_refused(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL"), leg("s", PE, "SELL", stop_loss_price=150, target_price=20)])
    for levels, why in (
        ({"c": _levels(stop=90)}, "above the price"),
        ({"c": _levels(target=110)}, "below the price"),
        ({"c": _levels(stop=130, target=140)}, "below its stop"),
        ({"s": _levels(stop=130)}, "Dhan watches"),
        ({"x": _levels(stop=130)}, "not open"),
    ):
        with pytest.raises(GuardError, match=why):
            await watch.set(sid, legs=levels)
    watch.room.prices[CE] = 120
    with pytest.raises(GuardError, match="larger stop loss"):
        await watch.set(sid, stop=GuardLevel(value=500))
    assert [x.at_dhan for x in (await watch.guard(sid)).legs] == [False, True]


# --- Prices --------------------------------------------------------------------------------------


async def test_old_prices_close_nothing_and_the_user_is_told(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL")])
    await watch.set(sid, mode="AUTOMATIC", stop=GuardLevel(value=1000), legs={"c": _levels(stop=130)})
    watch.room.live, watch.room.prices[CE] = False, 500
    await watch.tick()
    assert watch.told == []
    await watch.tick(61)
    await watch.tick()
    assert watch.posted == [] and len(watch.told) == 1 and "NOT being watched" in watch.told[0][1]
    assert "No live price for 24400 CE" in (await watch.guard(sid)).blind
    watch.room.live = True
    await watch.tick()
    assert len(watch.posted) == 1 and watch.home.dad.net(CE) == 0


async def test_one_wrong_price_closes_nothing(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", mode=PAPER)])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    watch.guards.confirm = timedelta(seconds=1)
    for price in (500, 100, 500, 100):
        watch.room.prices[CE] = price
        await watch.tick()
    assert len((await watch.row(sid)).legs_json) == 1
    watch.room.prices[CE] = 131
    await watch.tick()
    await watch.tick()
    assert (await watch.row(sid)).legs_json == []


async def test_nothing_is_sent_while_the_market_is_closed(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", mode=PAPER)])
    await watch.set(sid, legs={"c": _levels(stop=130)})
    watch.room.at(20, 0)
    watch.room.prices[CE] = 131
    await watch.tick()
    assert (await watch.guard(sid)).alerts == [] and watch.told == []
    assert watch.guards.watching is False


# --- Never twice, never more than is open ---------------------------------------------------------


async def test_closes_no_more_than_dhan_holds(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL", 3)])
    watch.home.dad.move("111", "BUY", 2 * LOT)  # two lots were closed in the Dhan app
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    for _ in range(3):
        await watch.tick()
    assert [o["quantity"] for o in watch.posted] == [LOT] and watch.home.dad.net(CE) == 0
    for _ in range(12):
        await watch.tick(21)
    assert len(watch.posted) == 1 and watch.home.dad.net(CE) == 0
    row = await watch.row(sid)
    assert row.legs_json[0]["lots"] == 2 and row.closed_legs_json[0]["lots_closed"] == 1  # not booked as closed
    alert = (await watch.guard(sid)).alerts[0]
    assert alert.state == "KEPT" and "Dhan does not hold 24400 CE" in alert.message


async def test_an_opposite_position_is_never_made_bigger(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL")], hold=False)
    watch.home.dad.move("111", "BUY", LOT)
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    for _ in range(3):
        await watch.tick(10)
    assert watch.posted == [] and watch.home.dad.net(CE) == LOT


async def test_what_the_intraday_page_holds_is_not_closed(watch: Watch) -> None:
    await watch.allow_real()
    await watch.room.open(CE, "BUY", auto_exit=False)
    sid = await watch.save([leg("c", CE, "BUY")], hold=False)  # closed in the Dhan app
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=90)})
    watch.room.prices[CE] = 80
    for _ in range(3):
        await watch.tick(10)
    assert len(watch.posted) == 1 and watch.home.dad.net(CE) == LOT


async def test_two_copies_of_the_server_close_it_once(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL"), leg("p", PE, "SELL")])
    await watch.set(sid, mode="AUTOMATIC", stop=GuardLevel(value=1500))
    other = watch.new_guards()
    watch.room.prices[CE] = 131
    watch.room.now += timedelta(seconds=1)
    await asyncio.gather(watch.guards.tick(), other.tick())
    for _ in range(3):
        watch.room.now += timedelta(seconds=10)
        await asyncio.gather(watch.guards.tick(), other.tick())
    assert len(watch.posted) == 2 and (watch.home.dad.net(CE), watch.home.dad.net(PE)) == (0, 0)
    assert (await watch.row(sid)).legs_json == []


async def test_double_click_closes_once(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", 2)])
    await watch.set(sid, legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    await watch.tick()
    await asyncio.gather(
        *(watch.guards.exit_now(sid, "leg:c:stop") for _ in range(3)), return_exceptions=True
    )
    assert len(watch.posted) == 1 and watch.home.dad.net(CE) == 0


async def test_waiting_order_is_followed_and_not_sent_again(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL", 2)])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    watch.home.dad.fill = lambda b: {"orderStatus": "PART_TRADED", "filledQty": LOT, "averageTradedPrice": 131}
    watch.room.prices[CE] = 131
    for _ in range(4):
        await watch.tick(5)
    alert = (await watch.guard(sid)).alerts[0]
    assert len(watch.posted) == 1 and alert.message == f"Waiting at Dhan: {LOT} of {2 * LOT} closed."
    assert (await watch.row(sid)).legs_json[0]["pending_action"] == "EXIT"
    watch.home.dad.orders["O1"].update(orderStatus="TRADED", filledQty=2 * LOT, averageTradedPrice=132)
    watch.home.dad.positions.clear()
    await watch.tick(5)
    row = await watch.row(sid)
    assert row.legs_json == [] and row.closed_legs_json[0]["exit_price"] == 132 and len(watch.posted) == 1


async def test_refused_exit_is_tried_again_with_pauses(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL")])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    good = watch.home.dad.fill
    watch.home.dad.fill = lambda b: {"orderStatus": "REJECTED", "omsErrorDescription": "price band"}
    watch.room.prices[CE] = 131
    await watch.tick()
    await watch.tick()
    await watch.tick()
    assert len(watch.posted) == 1  # waits five seconds
    assert "price band" in (await watch.guard(sid)).alerts[0].message
    await watch.tick(5)
    assert len(watch.posted) == 2 and any("is not closed yet" in m for _, m, _ in watch.told)
    watch.home.dad.fill = good
    await watch.tick(11)
    assert len(watch.posted) == 3 and watch.home.dad.net(CE) == 0 and (await watch.row(sid)).legs_json == []


async def test_refused_one_click_exit_asks_again(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL")])
    await watch.set(sid, legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    await watch.tick()
    watch.home.dad.fill = lambda b: {"orderStatus": "REJECTED", "omsErrorDescription": "no margin"}
    with pytest.raises(GuardError, match="no margin"):
        await watch.guards.exit_now(sid, "leg:c:stop")
    alert = (await watch.guard(sid)).alerts[0]
    assert alert.state == "RINGING" and "no margin" in alert.message
    await watch.tick(30)
    assert len(watch.posted) == 1  # only the user sends it again


async def test_lost_answer_is_looked_up(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL")])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})

    def lost() -> httpx.Response:
        raise httpx.ReadTimeout("no answer")

    watch.home.dad.post_failure = lost
    watch.room.prices[CE] = 131
    for _ in range(4):
        await watch.tick(5)
    assert len(watch.posted) == 1 and (await watch.row(sid)).legs_json == []


# --- A restart in the middle ----------------------------------------------------------------------


async def _crash_before_sending(watch: Watch, sid: uuid.UUID) -> None:
    async def stop(*args: Any, **kwargs: Any) -> Any:
        raise asyncio.CancelledError

    original = watch.home.hub.execute
    watch.home.hub.execute = stop  # type: ignore[method-assign]
    await asyncio.gather(*await watch.guards.look_round(), return_exceptions=True)
    watch.home.hub.execute = original  # type: ignore[method-assign]
    assert (await watch.row(sid)).legs_json[0]["pending_action"] == "EXIT"
    watch.guards = watch.new_guards()


async def test_restart_before_the_order_was_sent(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL")])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    await _crash_before_sending(watch, sid)
    await watch.tick(5)
    assert watch.posted == []  # it might still be on its way
    watch.room.prices[CE] = 120
    await watch.tick(95)
    await watch.tick(5)
    row = await watch.row(sid)
    assert watch.posted == [] and row.legs_json[0]["pending_action"] is None  # the price is fine again
    watch.room.prices[CE] = 131
    await watch.tick(5)
    assert len(watch.posted) == 1 and watch.home.dad.net(CE) == 0


async def test_restart_after_the_order_was_sent(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL")])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131

    async def stop(*args: Any, **kwargs: Any) -> Any:
        raise asyncio.CancelledError

    watch.guards._settle = stop  # type: ignore[method-assign]
    await asyncio.gather(*await watch.guards.look_round(), return_exceptions=True)
    assert len(watch.posted) == 1 and len((await watch.row(sid)).legs_json) == 1
    watch.guards = watch.new_guards()
    await watch.tick(10)
    await watch.tick(30)
    await watch.tick(30)
    assert len(watch.posted) == 1 and (await watch.row(sid)).legs_json == []


async def test_unfinished_exit_of_yesterday_asks_first(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL")])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    async with watch.home.sessions() as session:
        guard = await session.get(StrategyGuardModel, sid)
        before = (watch.room.now - timedelta(days=1)).isoformat()
        guard.alerts_json = {"leg:c:stop": {"state": "EXITING", "at": before, "text": "Stop loss reached"}}
        await session.commit()
    await watch.tick()
    await watch.tick()
    assert watch.posted == [] and (await watch.guard(sid)).alerts[0].state == "RINGING"


# --- Screens ---------------------------------------------------------------------------------------


def _order(sid: uuid.UUID, contract: str, side: str, lots: int, leg_id: str, mode: str = REAL) -> BatchOrderRequest:
    return BatchOrderRequest(
        strategy_id=sid, trading_mode=mode, action="SQUARE_OFF_ALL",  # type: ignore[arg-type]
        legs=[OrderLegInstruction(leg_id=leg_id, contract_id=contract, side=side, lots=lots, lot_size=LOT)],  # type: ignore[arg-type]
    )


async def test_a_screen_can_not_close_what_the_app_closed(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", mode=PAPER)])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    await watch.tick()
    with pytest.raises(GuardError, match="closed already"):
        await watch.guards.claim(_order(sid, CE, "BUY", 1, "c", PAPER), uuid.uuid4())


async def test_the_app_leaves_alone_what_a_screen_is_closing(watch: Watch) -> None:
    await watch.allow_real()
    sid = await watch.save([leg("c", CE, "SELL")])
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    key = uuid.uuid4()
    order = _order(sid, CE, "BUY", 1, "c")
    assert await watch.guards.claim(order, key) is True
    watch.room.prices[CE] = 131
    await watch.tick()
    assert watch.posted == []
    async with watch.home.sessions() as session:
        await watch.home.hub.execute(session, order, key, watch.home.main)
    await watch.guards.settle(sid, key)
    row = await watch.row(sid)
    assert row.legs_json == [] and row.closed_legs_json[0]["exit_key"] == str(key)
    await watch.tick()
    assert len(watch.posted) == 1


async def test_other_accounts_close_with_it(watch: Watch) -> None:
    await watch.allow_real()
    await watch.room.add("Mum", MUM)
    from tests.test_live_order_safety import leg as order_leg

    await watch.home.send([order_leg(CE, "SELL")])
    sid = await watch.save([leg("c", CE, "SELL")], hold=False)
    await watch.set(sid, mode="AUTOMATIC", legs={"c": _levels(stop=130)})
    watch.room.prices[CE] = 131
    await watch.tick()
    assert (watch.home.dad.net(CE), watch.home.mum.net(CE)) == (0, 0)


def _book(*legs: dict[str, Any]) -> Book:
    return Book.of(StrategyModel(legs_json=list(legs), closed_legs_json=[], realized_pnl=Decimal(0)))


def _closed(key: uuid.UUID, lots: int, pnl: float) -> Any:
    from app.schemas.domain import ClosedLegRecordSchema

    return ClosedLegRecordSchema(
        leg_id="c", contract_id=CE, symbol="NIFTY", expiry=EXPIRY, strike=24400, option_type="CE", side="SELL",
        lots_closed=lots, lot_size=LOT, entry_price=100, exit_price=130, realized_pnl=pnl,
        closed_at=datetime.now(UTC), exit_key=key,
    )


def test_a_stale_save_does_not_undo_an_exit() -> None:
    key, running = uuid.uuid4(), uuid.uuid4()
    saved = _book(leg("c", CE, "SELL", 1), leg("p", PE, "BUY", 1, pending_action="EXIT", pending_key=str(running)))
    saved.closed, saved.realized = [_closed(key, 2, -500.0)], -500.0
    new = _book(leg("c", CE, "SELL", 3), leg("p", PE, "BUY", 1))
    keep_exits(saved, new, [running])
    assert [(x.leg_id, x.lots, x.pending_key) for x in new.legs] == [("c", 1, None), ("p", 1, running)]
    assert new.realized == -500.0 and len(new.closed) == 1
    keep_exits(saved, new, [running])  # a screen that knows about it changes nothing
    assert new.legs[0].lots == 1 and new.realized == -500.0


async def test_endpoints(watch: Watch) -> None:
    sid = await watch.save([leg("c", CE, "SELL", mode=PAPER), leg("p", PE, "BUY", mode=PAPER)])
    empty = await watch.save([], name="Plan")
    home = watch.home

    async def sessions() -> Any:
        async with home.sessions() as session:
            yield session

    class Quiet:
        def notify(self, *args: Any, **kwargs: Any) -> None: ...

    app = app_main.app
    app.dependency_overrides |= {
        get_db_session: sessions, get_strategy_guards: lambda: watch.guards, get_account_hub: lambda: home.hub,
        get_execution_provider: lambda: home.main, get_dhan_broker: lambda: home.broker, get_notifier: Quiet,
    }
    api = "/api/v1"
    try:
        client = TestClient(app)
        state = client.get(f"{api}/guards").json()
        assert state["automatic_real"] is False and [g["strategy_id"] for g in state["guards"]] == [str(sid)]
        assert client.put(f"{api}/guards/automatic-real", json={"on": True}).json() == {"on": True}
        assert client.get(f"{api}/guards").json()["automatic_real"] is True
        assert client.put(f"{api}/guards/{empty}", json={"stop": {"value": 1}}).status_code == 400
        refused = client.put(f"{api}/guards/{sid}", json={"mode": "AUTOMATIC"})
        assert (refused.status_code, refused.json()["detail"]) == (400, "Confirm the change of the mode first.")
        body = {"mode": "AUTOMATIC", "confirmed": True, "legs": {"c": {"stop": 130}}, "target": {"value": 9000}}
        guard = client.put(f"{api}/guards/{sid}", json=body).json()["guards"][0]
        assert (guard["mode"], guard["target"]["rupees"], guard["legs"][0]["stop"]) == ("AUTOMATIC", 9000, 130)

        stale = client.get(f"{api}/strategies/{sid}").json()
        watch.room.prices[CE] = 131
        await watch.tick()
        # The screen still shows both legs: saving them does not bring the closed one back.
        fields = ("legs", "closed_legs", "realized_pnl", "metadata")
        saved = client.put(f"{api}/strategies/{sid}", json={k: stale[k] for k in fields}).json()
        assert [x["leg_id"] for x in saved["legs"]] == ["p"] and len(saved["closed_legs"]) == 1
        # And closing it from there is refused.
        again = _order(sid, CE, "BUY", 1, "c", PAPER).model_dump(mode="json")
        sent = client.post(f"{api}/orders/execute", json=again, headers={"X-Idempotency-Key": str(uuid.uuid4())})
        assert sent.status_code == 400 and "closed already" in sent.json()["detail"]
        # The other option can be closed from the screen, and the saved strategy follows by itself.
        key = str(uuid.uuid4())
        good = _order(sid, PE, "SELL", 1, "p", PAPER).model_dump(mode="json")
        for _ in range(2):
            assert client.post(f"{api}/orders/execute", json=good, headers={"X-Idempotency-Key": key}).status_code == 200
        assert client.get(f"{api}/strategies/{sid}").json()["legs"] == []
    finally:
        app.dependency_overrides.clear()
    async with home.sessions() as session:
        from sqlalchemy import func, select

        assert await session.scalar(select(func.count()).select_from(VirtualOrderModel)) == 2
