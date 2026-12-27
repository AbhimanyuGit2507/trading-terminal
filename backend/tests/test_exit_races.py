"""Exits that must come in time, once, and only for the trade they were set on."""

from __future__ import annotations

import asyncio
import itertools
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import main
from app.providers import dhan_broker
from app.providers.dhan_broker import DhanBrokerError
from app.schemas.domain import IntradayTradeUpdate
from app.services.intraday import IntradayError
from app.services.risk_guard import NOT_LOADED
from tests.test_accounts import MUM, RAVI, Family, family, leg  # noqa: F401
from tests.test_intraday import Room, room  # noqa: F401
from tests.test_intraday_exits import fills, waits
from tests.test_live_order_safety import CE, LOT, PE


def _sells(at: float):
    return lambda b: {"orderStatus": "TRADED", "filledQty": b["quantity"], "averageTradedPrice": at}


async def test_a_late_fill_is_watched_at_once(room: Room) -> None:  # noqa: F811
    room.home.dad.fill = waits
    trade = await room.open(auto_exit=False, stop_price=80)
    assert trade.status == "WAITING"
    fills(room.home.dad, "O1", 100.0)
    room.home.dad.fill = _sells(50.0)
    room.price = 50.0
    room.now += timedelta(seconds=3)
    await room.desk.tick()
    assert room.home.dad.net(CE) == 0
    assert (await room.trade(trade)).status == "CLOSED"


async def test_a_slow_copy_holds_up_neither_the_stop_nor_close_now(room: Room) -> None:  # noqa: F811
    mum = await room.add("Mum", MUM)
    gate, check = asyncio.Event(), mum.broker._check_entry

    async def slow(*args: object) -> None:
        await gate.wait()
        await check(*args)  # type: ignore[arg-type]

    mum.broker._check_entry = slow  # type: ignore[method-assign]
    trade_id = uuid.uuid4()
    opening = asyncio.create_task(
        room.open(id=trade_id, auto_exit=False, stop_price=80, account_ids=[mum.id])
    )
    while room.home.dad.net(CE) == 0:
        await asyncio.sleep(0.01)
    room.price = 50.0
    watching: list[asyncio.Task[None]] = []
    for _ in range(100):
        if room.home.dad.net(CE) == 0:
            break
        watching += await room.desk.look_round()
        room.now += timedelta(seconds=1)
        await asyncio.sleep(0.05)
    assert room.home.dad.net(CE) == 0  # closed while Mum's order still hangs
    gate.set()
    await asyncio.gather(opening, *watching)
    for _ in range(3):
        room.now += timedelta(seconds=30)
        await room.desk.tick()
    assert (room.home.dad.net(CE), room.home.mum.net(CE)) == (0, 0)
    row = await room.trade(SimpleNamespace(id=trade_id))
    assert (row.status, row.exits > 0) == ("CLOSED", True)


async def test_one_slow_exit_does_not_stop_the_watching_of_others(room: Room) -> None:  # noqa: F811
    await room.open(auto_exit=False, stop_price=80)
    await room.open(PE, auto_exit=False, stop_price=80)
    gate, execute = asyncio.Event(), room.home.hub.execute

    async def slow(session, req, *rest):
        if req.legs[0].contract_id == CE:
            await gate.wait()
        return await execute(session, req, *rest)

    room.home.hub.execute = slow  # type: ignore[method-assign]
    room.price = 79.0
    first = await room.desk.look_round()
    for _ in range(200):
        if room.home.dad.net(PE) == 0:
            break
        await asyncio.sleep(0.01)
    assert (room.home.dad.net(PE), room.home.dad.net(CE)) == (0, LOT)
    assert await room.desk.look_round() == []  # the slow one is not begun a second time
    gate.set()
    await asyncio.gather(*first)
    assert room.home.dad.net(CE) == 0


@pytest.mark.parametrize("dhan_answers", [True, False])
async def test_an_exit_leaves_the_builders_copies_alone(room: Room, dhan_answers: bool) -> None:  # noqa: F811
    mum, ravi = await room.add("Mum", MUM), await room.add("Ravi", RAVI)
    trade = await room.open(account_ids=[mum.id])
    await room.home.send([leg(CE, "BUY", 1)], to=[mum, ravi])
    fetch, tries = room.home.broker.fetch_positions, []

    async def positions(env):
        tries.append(env)
        if not dhan_answers and len(tries) == 1:
            raise DhanBrokerError("Dhan is rate limiting requests.")
        return await fetch(env)

    room.home.broker.fetch_positions = positions  # type: ignore[method-assign]
    room.at(15, 25)
    for minute in (25, 26, 27):
        room.at(15, minute)
        await room.desk.tick()
    assert [b.net(CE) for b in (room.home.dad, room.home.mum, room.home.ravi)] == [LOT, LOT, LOT]
    assert (await room.trade(trade)).status == "CLOSED"


async def test_half_is_closed_once_when_asked_twice(room: Room) -> None:  # noqa: F811
    trade = await room.open(auto_exit=False, lots=4)
    await room.desk.close(trade.id, "Closed by you", lots=2, out_of=4)
    with pytest.raises(IntradayError, match="2 lot"):
        await room.desk.close(trade.id, "Closed by you", lots=2, out_of=4)
    assert room.home.dad.net(CE) == 2 * LOT


async def test_a_stop_that_was_just_removed_closes_nothing(room: Room) -> None:  # noqa: F811
    trade = await room.open(auto_exit=False, stop_price=80)
    market = room.home.broker._market
    quotes, changing = market.get_contract_quotes, []

    async def meanwhile(ids, as_of=None):
        found = await quotes(ids, as_of=as_of)
        if not changing:
            changing.append(asyncio.create_task(room.change(trade, stop_price=None)))
            await asyncio.sleep(0.05)
        return found

    room.price = 79.0
    market.get_contract_quotes = meanwhile
    await room.desk.tick()
    await changing[0]
    await room.desk.tick()
    assert room.home.dad.net(CE) == LOT


async def test_no_new_stop_without_a_price_but_an_old_one_can_go(room: Room) -> None:  # noqa: F811
    trade = await room.open(auto_exit=False, stop_price=80)
    room.live, room.price = False, 85.0
    with pytest.raises(IntradayError, match="no live price"):
        await room.change(trade, trail_by=10)
    changed = await room.change(trade, stop_price=None)
    assert changed.stop_price is None


async def _start_later(monkeypatch: pytest.MonkeyPatch, home: Family, *results: bool) -> None:
    """The database comes back; the last of the saved things only with the last try."""
    guard, tries, real = home.guard, list(results), asyncio.sleep

    async def load() -> bool:
        if not guard.loaded:
            async with home.sessions() as session:
                await guard.load_or_init(session)
        return tries.pop(0)

    async def nothing() -> None:
        return None

    monkeypatch.setattr(main, "get_risk_guard", lambda: guard)
    monkeypatch.setattr(main, "_load_state", load)
    monkeypatch.setattr(main, "get_token_manager", lambda: SimpleNamespace(announce=nothing))
    with monkeypatch.context() as patch:
        patch.setattr(main.asyncio, "sleep", lambda _: real(0))
        await asyncio.wait_for(main._load_state_later(), 5)
    assert not tries


async def test_unread_settings_do_not_stop_the_watching_of_other_accounts(
    family: Family, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mum = await family.add("Mum", MUM)
    guard = family.guard
    guard.daily_kill_switch_active, guard.kill_switch_reason, guard.loaded = True, NOT_LOADED, False
    await family.hub.load()
    assert not family.hub.accounts[mum.id].guard.daily_kill_switch_active
    await _start_later(monkeypatch, family, False, True)
    assert not guard.daily_kill_switch_active


async def test_a_kill_switch_pressed_before_the_settings_were_read_still_counts(
    family: Family, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    guard = family.guard
    async with family.sessions() as session:
        await guard.load_or_init(session)
    guard.loaded = False
    guard.daily_kill_switch_active, guard.kill_switch_reason = True, "Manual Emergency Exit"
    guard.kill_switch_engaged_at, guard.exit_incomplete = main.datetime.now(main.IST), True
    await _start_later(monkeypatch, family, False, True)
    assert (guard.daily_kill_switch_active, guard.exit_incomplete) == (True, True)
    async with family.sessions() as session:
        guard.loaded = False
        guard.daily_kill_switch_active = guard.exit_incomplete = False
        guard.kill_switch_engaged_at = None
        await guard.load_or_init(session)  # as after another restart
    assert (guard.daily_kill_switch_active, guard.exit_incomplete) == (True, True)


async def test_an_exit_does_not_stand_behind_another_contracts_slow_order(room: Room) -> None:  # noqa: F811
    home = room.home
    await home.send([leg(CE, "BUY", 2)], to=[])
    home.dad.fill = lambda b: waits(b) if b["securityId"] != home.dad.orders["O1"]["securityId"] else _sells(90.0)(b)
    home.broker._poll_timeout_s = 1.0
    entry = asyncio.create_task(home.send([leg(PE, "BUY")], to=[]))
    while len(home.dad.posted) < 2:
        await asyncio.sleep(0.005)
    # Two exits of the same two lots at once: one closes them, the other is refused. Neither waits.
    exits = [home.send([leg(CE, "SELL", 2)], "SQUARE_OFF_ALL", to=[]) for _ in range(2)]
    results = await asyncio.gather(*exits, return_exceptions=True)
    assert not entry.done()
    assert home.dad.net(CE) == 0
    assert sorted(type(r).__name__ for r in results) == ["DhanBrokerError", "ExecutionResultSchema"]
    assert (await entry).fills[0].status == "PENDING"
    assert home.broker._busy == {}


async def test_two_orders_never_leave_in_the_same_moment(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(dhan_broker, "_MIN_ORDER_GAP_S", 0.05)
    left: list[float] = []

    async def go() -> None:
        await room.home.broker._pace()
        left.append(time.monotonic())

    await asyncio.gather(*(go() for _ in range(4)))
    assert all(b - a > 0.03 for a, b in itertools.pairwise(left))


async def test_a_new_stop_is_watched_from_its_first_second(room: Room) -> None:  # noqa: F811
    pause = asyncio.create_task(room.desk.pause())  # five seconds, with nothing to watch
    await asyncio.sleep(0.01)
    trade = await room.open(auto_exit=False)
    await asyncio.wait_for(pause, 0.5)
    pause = asyncio.create_task(room.desk.pause())
    await asyncio.sleep(0.01)
    async with room.home.sessions() as session:
        await room.desk.change(session, trade.id, IntradayTradeUpdate(stop_price=80))
    await asyncio.wait_for(pause, 0.5)


async def test_what_the_kill_switch_closed_shows_as_closed_at_once(room: Room) -> None:  # noqa: F811
    trade = await room.open(auto_exit=False)
    room.now += timedelta(seconds=40)
    await room.state()
    room.home.dad.positions.clear()
    room.now += timedelta(seconds=5)
    assert (await room.state()).trades[0].status == "OPEN"
    room.desk.kill_switch_done()
    assert (await room.state()).trades[0].status == "CLOSED"
    assert (await room.trade(trade)).exit_reason == "Closed by the kill switch"
