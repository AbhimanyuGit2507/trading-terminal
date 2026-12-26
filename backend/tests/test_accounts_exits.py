"""Exits that must reach every copy: stops, races, restarts, refusals and uneven sizes."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app.schemas.domain import BatchOrderRequest
from app.services.accounts import Account, AccountError
from tests.test_accounts import CE, LOT, MUM, PE, RAVI, SEC, Family, _by_name, family, leg  # noqa: F401


async def _stop_and_unlock(f: Family) -> None:
    async with f.sessions() as session:
        await f.guard.trigger_kill_switch(session, "x")
        await f.hub.stopped()
        await f.guard.unlock_kill_switch(session, "UNLOCK")
        await f.hub.unlock_all(session)


async def _lots(f: Family, account: Account) -> dict[str, int]:
    return {p.contract_id: p.lots for p in (await f.hub.positions(account, live=True)).positions}


# --- Closed outside this app -----------------------------------------------------------------------


async def test_trades_closed_by_a_stop_are_not_counted_later(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    await _stop_and_unlock(family)
    assert await _lots(family, mum) == {}
    await family.send([leg(CE, "SELL", 2)])
    res = await family.send([leg(CE, "BUY", 2)], "SQUARE_OFF_ALL")
    assert _by_name(res) == {"Mum": ("DONE", 2)}
    assert family.dad.net(CE) == family.mum.net(CE) == 0


async def test_the_opposite_trade_after_a_stop_is_seen_and_closed(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    await _stop_and_unlock(family)
    await family.send([leg(CE, "BUY", 2)])
    assert await _lots(family, mum) == {CE: 2}
    async with family.sessions() as session:
        with pytest.raises(AccountError, match="still has real trades"):
            await family.hub.remove(session, mum)
    await family.send([leg(CE, "SELL", 2)], "SQUARE_OFF_ALL")
    assert family.dad.net(CE) == family.mum.net(CE) == 0


@pytest.mark.parametrize("side", ["SELL", "BUY"])
async def test_targets_hit_at_dhan_then_a_new_trade(family: Family, side: str) -> None:  # noqa: F811
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    family.dad.positions.clear()
    family.mum.positions.clear()
    await family.send([leg(CE, side, 2)])
    await family.send([leg(CE, "BUY" if side == "SELL" else "SELL", 2)], "SQUARE_OFF_ALL")
    assert family.dad.net(CE) == family.mum.net(CE) == 0


async def test_her_own_trade_after_a_stop_is_left_alone(family: Family) -> None:  # noqa: F811
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    await _stop_and_unlock(family)
    family.mum.hold(CE, -2 * LOT)
    await family.send([leg(CE, "SELL", 2)], to=[])
    res = await family.send([leg(CE, "BUY", 2)], "SQUARE_OFF_ALL")
    assert res.accounts == [] and family.mum.net(CE) == -2 * LOT


async def test_a_fill_that_dhan_does_not_list_yet_is_not_written_off(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    family.hub.settle_s = 10
    listed, family.mum.positions = family.mum.positions, []
    await family.hub._sync(mum.id, mum.broker)
    family.mum.positions = listed
    assert await _lots(family, mum) == {CE: -2}


async def test_one_wrong_empty_answer_from_dhan_writes_nothing_off(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    positions, calls = mum.broker.fetch_positions, 0

    async def first_empty(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        return [] if calls == 1 else await positions(*args)

    mum.broker.fetch_positions = first_empty  # type: ignore[method-assign]
    await family.hub._sync(mum.id, mum.broker)
    assert calls == 2 and await _lots(family, mum) == {CE: -2}


# --- Several things at once ------------------------------------------------------------------------


async def test_exit_waits_for_the_entry_copy_and_closes_it(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    gate, reached = asyncio.Event(), asyncio.Event()
    check = mum.broker._check_entry

    async def slow(*args: Any) -> None:
        reached.set()
        await gate.wait()
        await check(*args)

    mum.broker._check_entry = slow  # type: ignore[method-assign]
    entry = asyncio.create_task(family.send([leg(CE, "SELL", 2)]))
    await reached.wait()
    leaving = asyncio.create_task(family.send([leg(CE, "BUY", 2)], "SQUARE_OFF_ALL"))
    await asyncio.sleep(0.05)
    gate.set()
    await entry
    assert _by_name(await leaving) == {"Mum": ("DONE", 2)}
    assert family.dad.net(CE) == family.mum.net(CE) == 0


async def test_a_copy_not_sent_before_the_exit_is_dropped(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    async with mum.lock:  # busy with something else
        entry = asyncio.create_task(family.send([leg(CE, "SELL", 2)]))
        while family.dad.net(CE) == 0:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        family.hub._mark_closed([CE])
    res = await entry
    assert res.accounts[0].status == "PROBLEM" and "you closed" in res.accounts[0].message
    assert family.mum.posted == []


async def test_two_exits_at_once_close_it_once(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    family.mum.move(SEC[CE], "SELL", 2 * LOT)  # two more of her own
    await asyncio.gather(
        family.send([leg(CE, "BUY", 2)], "SQUARE_OFF_ALL"), family.hub.close_copied(mum, live=True)
    )
    assert family.mum.net(CE) == -2 * LOT


async def test_two_paper_exits_at_once_do_not_flip_it(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", None)
    family.guard.active_execution_mode = "PAPER_LIVE"
    await family.send([leg(CE, "SELL", 2)], mode="PAPER_LIVE")
    await asyncio.gather(
        family.send([leg(CE, "BUY", 2)], "SQUARE_OFF_ALL", mode="PAPER_LIVE"), family.hub.close_copied(mum, False)
    )
    assert (await family.hub.positions(mum, live=False)).positions == []


async def test_stop_unlock_stop_ends_stopped(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    mum.guard.exit_wait_s, mum.guard.exit_poll_s = 0.2, 0.05
    close, family.mum.on_exit_all = family.mum.on_exit_all, lambda: None
    async with family.sessions() as session:
        await family.guard.trigger_kill_switch(session, "first")
        await family.guard.unlock_kill_switch(session, "UNLOCK")
        await family.hub.unlock_all(session)
        family.mum.on_exit_all = close
        await family.guard.trigger_kill_switch(session, "second")
        assert [a.status for a in await family.hub.stopped()] == ["DONE"]
        assert mum.guard.daily_kill_switch_active and family.mum.net(CE) == 0
        await family.guard.unlock_kill_switch(session, "UNLOCK")
        await family.hub.unlock_all(session)
    assert mum.guard.daily_kill_switch_active is False


# --- Not sure is never "nothing open" --------------------------------------------------------------


async def test_exit_right_after_a_restart_waits_for_the_contract_list(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    scrip = family.hub._scrip
    there, back = dict(scrip.contract_to_dhan), dict(scrip.dhan_to_contract)
    scrip.contract_to_dhan.clear()
    scrip.dhan_to_contract.clear()

    async def never(*_: Any, **__: Any) -> int:
        return 0

    async def slowly(*_: Any, **__: Any) -> int:
        await asyncio.sleep(0.1)
        scrip.contract_to_dhan.update(there)
        scrip.dhan_to_contract.update(back)
        return len(there)

    scrip.ensure_loaded = never  # type: ignore[method-assign]
    async with family.sessions() as session:
        with pytest.raises(AccountError, match="could not be checked"):
            await family.hub.remove(session, mum)
    assert (await family.hub.close_copied(mum, live=True)).status == "PROBLEM"
    scrip.ensure_loaded = slowly  # type: ignore[method-assign]
    res = await family.send([leg(CE, "BUY", 2)], "SQUARE_OFF_ALL")
    assert _by_name(res) == {"Mum": ("DONE", 2)} and family.mum.net(CE) == 0


async def test_an_unconfirmed_copy_is_never_passed_over(family: Family) -> None:  # noqa: F811
    mum = await family.add("Mum", MUM)
    lookup, orders = mum.broker._lookup, mum.broker.fetch_orders

    async def nothing(*_: Any, **__: Any) -> Any:
        return None

    async def none_listed(*_: Any, **__: Any) -> list[Any]:
        return []

    mum.broker._lookup, mum.broker.fetch_orders = nothing, none_listed  # type: ignore[method-assign,assignment]
    family.mum.post_failure = lambda: httpx.Response(502)
    assert (await family.send([leg(CE, "SELL", 2)])).accounts[0].status == "PROBLEM"
    family.mum.post_failure = None
    res = await family.send([leg(CE, "BUY", 2)], "SQUARE_OFF_ALL")
    assert res.accounts[0].status == "PROBLEM" and "not confirmed" in res.accounts[0].message
    mum.broker._lookup, mum.broker.fetch_orders = lookup, orders  # type: ignore[method-assign]
    assert await _lots(family, mum) == {CE: -2}  # now it shows up, and can be closed
    assert (await family.hub.close_copied(mum, live=True)).status == "DONE"
    assert family.mum.net(CE) == 0


async def test_an_exit_cut_short_by_a_restart_is_reported(family: Family) -> None:  # noqa: F811
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    key = uuid.uuid4()
    async with family.sessions() as session:
        done = await family.broker.execute_orders(
            session,
            BatchOrderRequest(trading_mode="DHAN_LIVE", action="SQUARE_OFF_ALL", legs=[leg(CE, "BUY", 2)]),
            key,
        )
    reported = await family.hub.report(key, done)
    assert reported[0].status == "PROBLEM" and "did not reach it" in reported[0].message


async def test_a_copy_left_behind_is_pointed_out(family: Family) -> None:  # noqa: F811
    told: list[str] = []
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 2)])
    family.hub._tell = lambda kind, message, key: told.append(message)
    await family.hub.look_after()
    await family.hub.look_after()
    assert told == [] and family.hub.describe(mum).warning is None
    family.dad.positions.clear()  # his target was hit, hers was not
    await family.hub.look_after()
    await family.hub.look_after()
    assert len(told) == 1 and "Still open here" in (family.hub.describe(mum).warning or "")
    await family.hub.close_copied(mum, live=True)
    await family.hub.look_after()
    assert family.hub.describe(mum).warning is None


# --- Part of a trade -------------------------------------------------------------------------------


async def test_refused_partial_exits_do_not_shrink_the_copies(family: Family) -> None:  # noqa: F811
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 4)])
    fill, family.dad.fill = family.dad.fill, lambda b: {"orderStatus": "REJECTED", "omsErrorDescription": "x"}
    for _ in range(2):
        res = await family.send([leg(CE, "BUY", 2)], "PARTIAL_EXIT")
        assert res.accounts[0].status == "PROBLEM" and "did not go through" in res.accounts[0].message
    assert family.mum.net(CE) == -4 * LOT
    family.dad.fill = fill
    await family.send([leg(CE, "BUY", 2)], "PARTIAL_EXIT")
    assert family.dad.net(CE) == family.mum.net(CE) == -2 * LOT


async def test_an_uneven_part_never_removes_the_hedge_first(family: Family) -> None:  # noqa: F811
    await family.add("Mum", MUM, size="0.5")
    await family.send([leg(PE, "BUY", 2), leg(CE, "SELL", 4)])
    res = await family.send([leg(PE, "SELL", 1), leg(CE, "BUY", 2)], "PARTIAL_EXIT")
    assert (family.mum.net(PE), family.mum.net(CE)) == (LOT, -LOT)
    assert res.accounts[0].status == "DONE" and "whole lots" in res.accounts[0].message
    await family.send([leg(PE, "SELL", 1), leg(CE, "BUY", 2)], "SQUARE_OFF_ALL")
    assert family.mum.positions == family.dad.positions == []


async def test_part_of_a_trade_uses_what_the_main_account_really_holds(family: Family) -> None:  # noqa: F811
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL", 4)])
    family.dad.move(SEC[CE], "BUY", 2 * LOT)  # he closed two in the Dhan app; now he closes the rest here
    await family.send([leg(CE, "BUY", 2)], "SQUARE_OFF_ALL")
    assert family.dad.net(CE) == family.mum.net(CE) == 0


# --- Starting up -----------------------------------------------------------------------------------


async def test_real_trades_wait_until_the_accounts_are_known(family: Family) -> None:  # noqa: F811
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL")])
    sessions = family.hub._sessions

    def down() -> Any:
        raise OperationalError("x", {}, Exception("db down"))

    family.hub.accounts = {}
    family.hub._sessions = down  # type: ignore[assignment]
    await family.hub.load()
    with pytest.raises(AccountError, match="could not be read"):
        await family.send([leg(CE, "SELL")], to=[])
    await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")  # leaving is always possible
    family.hub._sessions = sessions
    await family.hub.load()
    assert [a.name for a in family.hub.accounts.values()] == ["Mum"]
    assert family.dad.net(CE) == 0 and family.mum.net(CE) == -LOT


async def test_everyone_leaves_together(family: Family) -> None:  # noqa: F811
    await family.add("Mum", MUM)
    await family.add("Ravi", RAVI, size="3")
    await family.send([leg(PE, "BUY", 1), leg(CE, "SELL", 1)])
    res = await family.send([leg(PE, "SELL", 1), leg(CE, "BUY", 1)], "SQUARE_OFF_ALL")
    assert _by_name(res) == {"Mum": ("DONE", 2), "Ravi": ("DONE", 6)}
    assert [b["transactionType"] for b in family.ravi.posted[2:]] == ["BUY", "SELL"]  # shorts first
