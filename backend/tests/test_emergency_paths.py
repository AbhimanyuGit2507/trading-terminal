"""What happens when things go wrong together: races, outages and restarts around real orders."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, Self

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app import main
from app.providers.dhan_broker import DhanBrokerError
from app.services.risk_guard import RiskGuardService, _ExitSummary
from tests.test_live_order_safety import CE, LOT, PE, SEC, Desk, desk, leg  # noqa: F401

_sleep = asyncio.sleep


class DeadSession:
    """A database that never answers."""

    async def _fail(self, *_: Any, **__: Any) -> Any:
        raise OperationalError("x", {}, Exception("db down"))

    execute = get = commit = rollback = _fail

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> bool:
        return False


def _working(side: str = "SELL") -> dict[str, Any]:
    return {
        "orderId": "W", "orderStatus": "PENDING", "transactionType": side,
        "securityId": SEC[CE], "quantity": LOT, "filledQty": 0, "productType": "MARGIN",
    }


def _wire(d: Desk, handler: Callable[..., Any]) -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    d.broker._http_client = d.guard._http_client = client


async def _loop_fires(d: Desk, monkeypatch: pytest.MonkeyPatch, session: Any = None) -> bool:
    """Run the real loss-limit loop with a huge loss; True once it presses the kill switch."""
    for p in d.dhan.positions:
        p["unrealizedProfit"] = -9e6

    class Session:
        async def __aenter__(self) -> Any:
            return d.session

        async def __aexit__(self, *_: object) -> bool:
            return False

    fake = SimpleNamespace(sleep=lambda _s: _sleep(0.001), CancelledError=asyncio.CancelledError)
    monkeypatch.setattr(main, "asyncio", fake)
    monkeypatch.setattr(main, "is_market_hours_ist", lambda: True)
    monkeypatch.setattr(main, "get_risk_guard", lambda: d.guard)
    monkeypatch.setattr(main, "get_dhan_broker", lambda: d.broker)
    monkeypatch.setattr(main, "get_token_manager", lambda: d.broker._tokens)
    monkeypatch.setattr(main, "AsyncSessionLocal", session or Session)
    task = asyncio.create_task(main._mtm_circuit_breaker_loop())
    try:
        for _ in range(60):
            await _sleep(0.01)
            if d.guard.daily_kill_switch_active:
                return True
        return False
    finally:
        # Let it and the note it may be writing end: they share the test's one database session.
        task.cancel()
        others = asyncio.all_tasks() - {asyncio.current_task()}
        await asyncio.wait(others, timeout=1)


# --- Kill switch ---------------------------------------------------------------------------------


async def test_kill_is_not_flat_while_an_entry_is_still_on_its_way(desk: Desk) -> None:  # noqa: F811
    gate, sent = asyncio.Event(), asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/orders"):
            sent.set()
            await gate.wait()
            desk.dhan.hold(CE, -LOT)
        return desk.dhan(request)

    _wire(desk, handler)
    entry = asyncio.create_task(desk.send([leg(CE, "SELL")]))
    await sent.wait()
    res = await desk.guard.trigger_kill_switch(DeadSession(), "kill")  # type: ignore[arg-type]
    assert res.flat is False and desk.guard.exit_incomplete is True
    gate.set()
    await entry
    retry = await desk.guard.retry_incomplete_exit(DeadSession())  # type: ignore[arg-type]
    assert retry is not None and retry.flat is True
    assert desk.dhan.positions == []


async def test_kill_stops_a_rate_limited_retry(desk: Desk) -> None:  # noqa: F811
    def limited() -> httpx.Response:
        desk.guard.daily_kill_switch_active = True
        return httpx.Response(429, json={})

    desk.dhan.post_failure = limited
    res = await desk.send([leg(CE, "SELL")])
    assert len(desk.dhan.posted) == 1
    assert "kill switch" in res.fills[0].oms_error


async def test_uncancelled_order_means_not_flat(desk: Desk) -> None:  # noqa: F811
    desk.dhan.orders["W"] = _working()
    _wire(desk, lambda r: httpx.Response(500, json={}) if r.method == "DELETE" else desk.dhan(r))
    res = await desk.guard.trigger_kill_switch(desk.session, "kill")
    assert res.flat is False and desk.guard.exit_incomplete is True
    assert any("could not be cancelled" in e for e in res.errors)


async def test_late_fill_after_kill_is_closed_too(desk: Desk) -> None:  # noqa: F811
    assert (await desk.guard.trigger_kill_switch(desk.session, "kill")).flat is True
    desk.guard.note_open_after_kill(True)
    assert desk.guard.exit_incomplete is True


async def test_untouched_account_is_not_called_flat(desk: Desk) -> None:  # noqa: F811
    desk.guard.active_execution_mode = "PAPER_LIVE"
    desk.dhan.hold(CE, LOT)
    res = await desk.guard.trigger_kill_switch(desk.session, "kill")
    assert (res.flat, res.environments, desk.guard.exit_incomplete) == (False, [], False)


async def test_manual_exit_waits_for_a_running_emergency_exit(desk: Desk) -> None:  # noqa: F811
    desk.dhan.hold(CE, -LOT)
    async with desk.guard._kill_lock:
        with pytest.raises(Exception, match="nothing was sent"):
            await desk.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    assert desk.dhan.posted == []


async def test_unfinished_exit_survives_a_restart(desk: Desk) -> None:  # noqa: F811
    desk.dhan.hold(CE, -LOT)
    desk.dhan.on_exit_all = lambda: None
    desk.dhan.fill = lambda b: {"orderStatus": "REJECTED", "filledQty": 0}
    assert (await desk.guard.trigger_kill_switch(desk.session, "kill")).flat is False
    old = desk.guard
    fresh = RiskGuardService(old._tokens, old._market, old._margin)
    await fresh.load_or_init(desk.session)
    assert fresh.daily_kill_switch_active and fresh.exit_incomplete


# --- Loss limit ----------------------------------------------------------------------------------


async def test_unlock_during_an_exit_keeps_the_loss_limit(
    desk: Desk, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    desk.dhan.hold(CE, -LOT)
    desk.dhan.on_exit_all = lambda: None
    desk.dhan.fill = lambda b: {"orderStatus": "REJECTED", "filledQty": 0}
    exiting = asyncio.create_task(desk.guard.trigger_kill_switch(DeadSession(), "kill"))  # type: ignore[arg-type]
    await _sleep(0.03)
    await desk.guard.unlock_kill_switch(desk.session, "UNLOCK")
    await exiting
    assert desk.guard.exit_incomplete is False
    assert await _loop_fires(desk, monkeypatch)


async def test_loss_limit_works_without_the_database(
    desk: Desk, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    desk.dhan.hold(CE, -LOT)
    desk.guard.live_armed = True
    desk.guard.active_execution_mode = "PAPER_LIVE"
    assert await _loop_fires(desk, monkeypatch, DeadSession)
    state = await desk.guard.get_state(DeadSession())  # type: ignore[arg-type]
    assert "database" in (state.breaker_error or "")


# --- Baskets and exits ---------------------------------------------------------------------------


async def test_token_dying_mid_basket_still_reports_the_sent_leg(desk: Desk) -> None:  # noqa: F811
    normal = desk.dhan.fill

    def fill(body: dict[str, Any]) -> dict[str, Any]:
        desk.broker._tokens.token_expired = True
        return normal(body)

    desk.dhan.fill = fill
    res = await desk.send([leg(CE, "SELL"), leg(PE, "SELL")])
    assert len(desk.dhan.posted) == 1
    assert res.complete is False
    assert [f.contract_id for f in res.fills] == [CE, PE]
    assert (res.fills[1].status, res.fills[1].filled_qty) == ("REJECTED", 0)


@pytest.mark.parametrize("who", ["user", "kill"])
async def test_exit_filling_between_reads_is_not_sent_twice(desk: Desk, who: str) -> None:  # noqa: F811
    desk.dhan.hold(CE, -LOT)
    desk.dhan.orders["W"] = _working("BUY")
    reads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v2")
        answer = desk.dhan(request)
        if request.method == "GET" and path in ("/orders", "/positions"):
            reads.append(path)
            if len(reads) == 1:  # the pending exit fills right after the first read
                desk.dhan.orders["W"].update(orderStatus="TRADED", filledQty=LOT)
                desk.dhan.positions.clear()
        return answer

    _wire(desk, handler)
    if who == "user":
        with pytest.raises(DhanBrokerError):
            await desk.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    else:
        await desk.guard._exit_uncovered("https://api.dhan.co/v2", _ExitSummary())
    assert desk.dhan.posted == []


def _protected(d: Desk) -> list[dict[str, Any]]:
    d.dhan.supers = [
        {
            "orderId": "S1", "orderStatus": "TRADED", "securityId": SEC[PE],
            "legDetails": [
                {"legName": "TARGET_LEG", "orderStatus": "PENDING"},
                {"legName": "STOP_LOSS_LEG", "orderStatus": "PENDING"},
            ],
        }
    ]
    return d.dhan.supers[0]["legDetails"]


async def test_stop_stays_until_its_own_exit_is_sent(desk: Desk) -> None:  # noqa: F811
    desk.dhan.hold(CE, -LOT)
    desk.dhan.hold(PE, LOT)
    legs = _protected(desk)
    desk.dhan.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    await desk.send([leg(CE, "BUY"), leg(PE, "SELL")], "SQUARE_OFF_ALL")
    assert [x["orderStatus"] for x in legs] == ["PENDING", "PENDING"]


async def test_failed_exit_says_the_stop_is_gone(desk: Desk) -> None:  # noqa: F811
    desk.dhan.hold(PE, LOT)
    legs = _protected(desk)
    desk.dhan.fill = lambda b: {"orderStatus": "REJECTED", "filledQty": 0}
    res = await desk.send([leg(PE, "SELL")], "SQUARE_OFF_ALL")
    assert legs[1]["orderStatus"] == "CANCELLED"
    assert "NO stop loss" in res.message


async def test_a_start_without_the_database_is_made_up_for(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The saved loss limit and Dhan login must not stay unread until somebody notices."""
    await desk.guard.load_or_init(desk.session)
    desk.guard.daily_max_loss_inr = 7000.0
    await desk.guard._sync_row(desk.session)
    fresh = RiskGuardService(desk.guard._tokens, desk.guard._market, desk.guard._margin)
    fresh.daily_kill_switch_active, fresh.kill_switch_reason = True, main.NOT_LOADED
    tries: list[int] = []

    async def load() -> bool:
        tries.append(1)
        if len(tries) < 3:
            return False
        await fresh.load_or_init(desk.session)
        return True

    monkeypatch.setattr(main, "get_risk_guard", lambda: fresh)
    monkeypatch.setattr(main, "_load_state", load)
    monkeypatch.setattr(main.asyncio, "sleep", lambda _: _sleep(0))
    await main._load_state_later()
    assert (fresh.daily_max_loss_inr, fresh.daily_kill_switch_active, len(tries)) == (7000.0, False, 3)
