"""Exits of an Intraday trade when something goes wrong, and exits by price."""

from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta
from typing import Any

import httpx
import pytest

from app.core.calendar import IST
from app.providers import dhan_broker
from app.providers.dhan_broker import CompositeExecutionProvider, DhanExecutionProvider
from app.providers.virtual_broker import VirtualSimulatorBroker
from app.services.accounts import AccountHub
from app.services.intraday import IntradayDesk, IntradayError
from tests.test_accounts import MUM, family  # noqa: F401
from tests.test_intraday import Room, room  # noqa: F401
from tests.test_live_order_safety import CE, EXPIRY, LOT, SEC


def waits(_: dict[str, Any]) -> dict[str, Any]:
    return {"orderStatus": "PENDING", "filledQty": 0}


def fills(book: Any, order_id: str, price: float = 99.0) -> None:
    order = book.orders[order_id]
    order.update(orderStatus="TRADED", filledQty=order["quantity"], averageTradedPrice=price)
    book.move(order["securityId"], order["transactionType"], order["quantity"])


def lose_orders(book: Any) -> None:
    """Dhan answers with an error and never had the order."""

    def lost() -> httpx.Response:
        book.orders[f"O{len(book.posted)}"].update(correlationId="another order", orderStatus="REJECTED")
        return httpx.Response(502)

    book.fill, book.post_failure = waits, lost


# --- Copied accounts ----------------------------------------------------------------------------


async def test_a_copy_that_filled_alone_is_told_and_closed_at_the_time(room: Room) -> None:  # noqa: F811
    mum = await room.add("Mum", MUM)
    room.home.dad.fill = waits
    trade = await room.open(account_ids=[mum.id])
    room.now += timedelta(seconds=70)
    await room.desk.tick()  # the main order is cancelled after a minute
    row = await room.trade(trade)
    assert row.status == "COPIES" and "Mum" in (row.message or "")
    assert any(kind == "RISK" and "Mum" in message for kind, message in room.told)
    room.at(15, 25)
    await room.desk.tick()
    assert room.home.mum.net(CE) == 0 and (await room.trade(trade)).status == "FAILED"


async def test_copies_still_leave_after_the_main_was_closed_in_the_dhan_app(room: Room) -> None:  # noqa: F811
    mum = await room.add("Mum", MUM)
    trade = await room.open(account_ids=[mum.id])
    room.home.dad.positions.clear()
    room.now += timedelta(minutes=1)
    assert (await room.state()).trades[0].status == "COPIES"
    room.at(15, 25)
    await room.desk.tick()
    row = await room.trade(trade)
    assert (row.status, row.exit_reason) == ("CLOSED", "Closed outside this page")
    assert room.home.mum.net(CE) == 0 and len(room.home.dad.posted) == 1


@pytest.mark.parametrize("first", ["waits", "refused"])
async def test_a_copy_whose_exit_does_not_fill_is_tried_again(room: Room, first: str) -> None:  # noqa: F811
    mum = await room.add("Mum", MUM)
    trade = await room.open(account_ids=[mum.id])
    normal = room.home.mum.fill
    room.home.mum.fill = waits if first == "waits" else lambda b: {"orderStatus": "REJECTED", "filledQty": 0}
    room.at(15, 25)
    await room.desk.tick()
    assert (await room.trade(trade)).status == "COPIES" and room.home.dad.net(CE) == 0
    room.home.mum.fill = normal
    room.at(15, 26)
    await room.desk.tick()
    row = await room.trade(trade)
    assert row.status == "CLOSED" and room.home.mum.net(CE) == 0
    assert row.copies[0]["status"] == "DONE"
    working = [o for o in room.home.mum.orders.values() if o["orderStatus"] == "PENDING"]
    assert not working and any("is closed" in message for _, message in room.told)


async def test_copies_leave_although_the_main_login_is_gone(room: Room) -> None:  # noqa: F811
    mum = await room.add("Mum", MUM)
    trade = await room.open(account_ids=[mum.id])
    tokens = room.home.broker._tokens
    login, tokens.access_token = tokens.access_token, None
    room.at(15, 25)
    await room.desk.tick()
    assert (room.home.dad.net(CE), room.home.mum.net(CE)) == (LOT, 0)
    tokens.access_token = login
    room.at(15, 26)
    await room.desk.tick()
    assert room.home.dad.net(CE) == 0 and (await room.trade(trade)).status == "CLOSED"


# --- Orders Dhan did not answer for -------------------------------------------------------------


async def test_an_exit_that_never_reached_dhan_is_sent_again(
    room: Room, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    trade, dad = await room.open(), room.home.dad
    normal = dad.fill
    lose_orders(dad)
    room.at(15, 25)
    await room.desk.tick()
    dad.fill, dad.post_failure = normal, None
    room.at(15, 26)
    await room.desk.tick()
    assert len(dad.posted) == 2  # too early to be sure that it is lost
    monkeypatch.setattr(dhan_broker, "_LOST_AFTER", timedelta(0))
    room.at(15, 27)
    await room.desk.tick()
    assert dad.net(CE) == 0 and len(dad.posted) == 3 and (await room.trade(trade)).status == "CLOSED"


async def test_an_entry_dhan_did_not_confirm_is_never_passed_over(
    room: Room, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    lose_orders(room.home.dad)
    trade = await room.open()
    for minute in (25, 26, 27):
        room.at(15, minute)
        await room.desk.tick()
    assert "Not closed yet" in ((await room.trade(trade)).message or "")
    assert any(kind == "RISK" and "not closed yet" in message for kind, message in room.told)
    monkeypatch.setattr(dhan_broker, "_LOST_AFTER", timedelta(0))
    room.at(15, 28)
    await room.desk.tick()
    row = await room.trade(trade)
    assert (row.status, row.message) == ("FAILED", "Dhan never received this order.")


# --- What is really open ------------------------------------------------------------------------


async def test_a_late_fill_is_not_taken_for_a_closed_trade(room: Room) -> None:  # noqa: F811
    trade, dad = None, room.home.dad
    dad.fill = waits
    trade = await room.open()
    room.now += timedelta(seconds=45)
    dad.orders["O1"].update(orderStatus="TRADED", filledQty=LOT, averageTradedPrice=100)
    await room.state()  # Dhan's list of positions is a moment behind
    assert (await room.trade(trade)).status == "OPEN"


async def test_a_fill_while_looking_is_not_counted_twice(room: Room) -> None:  # noqa: F811
    trade, dad = await room.open(lots=2), room.home.dad
    dad.fill = waits
    room.at(15, 25)
    await room.desk.tick()
    room.now += timedelta(seconds=40)
    refresh, once = room.desk._refresh, []

    async def fills_right_after(*args: Any) -> Any:
        found = await refresh(*args)
        if not once:
            once.append(1)
            dad.orders["O2"].update(orderStatus="PART_TRADED", filledQty=LOT, averageTradedPrice=99)
            dad.move(SEC[CE], "SELL", LOT)
        return found

    room.desk._refresh = fills_right_after  # type: ignore[method-assign]
    await room.state()
    row = await room.trade(trade)
    assert row.status != "CLOSED" and row.outside_quantity == 0


async def test_a_late_exit_fill_is_still_reported(room: Room) -> None:  # noqa: F811
    trade, dad = await room.open(), room.home.dad
    dad.fill = waits
    room.at(15, 25)
    await room.desk.tick()
    fills(dad, "O2")
    await room.state()
    assert (await room.trade(trade)).status == "CLOSED"
    assert sum("is closed" in message for _, message in room.told) == 1


async def test_no_price_is_shown_until_dhan_reports_it(room: Room) -> None:  # noqa: F811
    room.home.dad.fill = lambda b: {
        "orderStatus": "TRADED", "filledQty": b["quantity"], "averageTradedPrice": 0, "price": 0
    }
    assert (await room.open()).entry_price is None
    room.home.dad.orders["O1"]["averageTradedPrice"] = 95.0
    shown = (await room.state()).trades[0]
    assert (shown.entry_price, shown.pnl) == (95.0, 5.0 * LOT)


async def test_an_entry_is_given_a_minute_to_fill(room: Room) -> None:  # noqa: F811
    room.home.dad.fill = waits
    trade = await room.open(auto_exit=False)
    room.now += timedelta(seconds=50)
    await room.desk.tick()
    assert (await room.trade(trade)).status == "WAITING"
    room.now += timedelta(seconds=20)
    await room.desk.tick()
    assert (await room.trade(trade)).status == "FAILED"
    assert room.home.dad.orders["O1"]["orderStatus"] == "CANCELLED"


async def test_an_exit_is_not_promised_past_the_end_of_the_login(room: Room) -> None:  # noqa: F811
    room.home.broker._tokens.expires_at = datetime.combine(room.now.date(), time(14), IST)
    with pytest.raises(IntradayError, match="login ends at 2:00 PM"):
        await room.open()
    assert room.home.dad.posted == []
    await room.open(auto_exit=False)


@pytest.mark.parametrize("offset", [0, 15, 30, 45, 60, 90, 120])
async def test_two_copies_of_the_server_close_it_once(room: Room, offset: int) -> None:  # noqa: F811
    home, trade = room.home, await room.open()

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.01)
        answer = home.exchange(request)
        await asyncio.sleep(0.01)
        return answer

    async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:

        def server() -> IntradayDesk:
            old = home.broker
            broker = DhanExecutionProvider(
                old._tokens, old._scrip, old._market, risk_guard=None, http_client=client,
                poll_timeout_s=0.05, poll_interval_s=0.005,
            )
            hub = AccountHub(
                home.sessions, old._tokens, home.guard, old._scrip, old._market, None, broker,  # type: ignore[arg-type]
                http_client=client,
            )
            hub.settle_s = hub.confirm_s = 0
            both = CompositeExecutionProvider(VirtualSimulatorBroker(old._market), broker, None)
            desk = IntradayDesk(
                home.sessions, hub, both, broker, old._market, old._tokens,
                tell=lambda *_: None, clock=lambda: room.now,
            )
            desk.confirm_s = 0
            return desk

        first, second = server(), server()
        room.at(15, 25)

        async def later() -> None:
            await asyncio.sleep(offset / 1000)
            await second.tick()

        await asyncio.gather(first.tick(), later())
    assert home.dad.net(CE) == 0 and len(home.dad.posted) == 2
    assert (await room.trade(trade)).status == "CLOSED"


# --- Stop loss, target and trailing stop --------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "exits", "calm", "hit", "reason"),
    [
        ("BUY", {"stop_price": 80}, 81, 80, "Stop loss at ₹80.00"),
        ("BUY", {"target_price": 150}, 149, 151, "Target of ₹150.00 reached"),
        ("SELL", {"stop_price": 130}, 129, 131, "Stop loss at ₹130.00"),
        ("SELL", {"target_price": 60}, 61, 60, "Target of ₹60.00 reached"),
    ],
)
@pytest.mark.parametrize("mode", ["DHAN_LIVE", "PAPER_LIVE"])
async def test_closes_at_its_price(
    room: Room, mode: str, side: str, exits: dict[str, float], calm: float, hit: float, reason: str  # noqa: F811
) -> None:
    trade = await room.open(side=side, mode=mode, auto_exit=False, **exits)
    room.price = calm
    await room.desk.tick()
    assert (await room.trade(trade)).status == "OPEN" and room.desk.watching_prices
    room.price = hit
    await room.desk.tick()
    row = await room.trade(trade)
    assert (row.status, row.exit_reason) == ("CLOSED", reason)
    assert room.home.dad.net(CE) == 0 and len(room.home.dad.posted) == (2 if mode == "DHAN_LIVE" else 0)


async def test_the_stop_follows_the_price_but_never_back(room: Room) -> None:  # noqa: F811
    trade = await room.open(auto_exit=False, trail_by=10)
    entry = float((await room.trade(trade)).entry_price or 0)
    await room.desk.tick()
    assert float((await room.trade(trade)).stop_price or 0) == pytest.approx(max(entry, 100) - 10)
    for price, stop in ((130, 120), (125, 120), (140, 130)):
        room.price = price
        await room.desk.tick()
        assert (await room.trade(trade)).stop_price == stop
    room.desk = room.new_desk()  # a restart forgets nothing
    room.price = 129
    await room.desk.tick()
    row = await room.trade(trade)
    assert (row.status, row.exit_reason) == ("CLOSED", "Trailing stop at ₹130.00")


async def test_an_exit_that_began_is_seen_through_when_the_price_turns(room: Room) -> None:  # noqa: F811
    trade, dad = await room.open(auto_exit=False, stop_price=80), room.home.dad
    normal, dad.fill = dad.fill, waits
    room.price = 79
    await room.desk.tick()
    room.price, dad.fill = 95, normal
    room.now += timedelta(seconds=10)
    await room.desk.tick()
    assert dad.net(CE) == 0 and (await room.trade(trade)).exit_reason == "Stop loss at ₹80.00"


async def test_stops_can_be_moved_and_taken_away(room: Room) -> None:  # noqa: F811
    trade = await room.open(auto_exit=False, stop_price=80)
    with pytest.raises(IntradayError, match="must be below the price now"):
        await room.change(trade, stop_price=100)
    moved = await room.change(trade, target_price=150)
    assert (moved.stop_price, moved.target_price, moved.auto_exit) == (80, 150, False)
    assert (await room.change(trade, stop_price=None)).stop_price is None
    room.price = 50
    await room.desk.tick()
    assert room.home.dad.net(CE) == LOT


async def test_a_change_stops_an_exit_that_is_under_way(room: Room) -> None:  # noqa: F811
    trade, dad = await room.open(), room.home.dad
    dad.fill = waits
    room.at(15, 25)
    await room.desk.tick()
    assert dad.orders["O2"]["orderStatus"] == "PENDING"
    await room.change(trade, auto_exit=False)
    assert dad.orders["O2"]["orderStatus"] == "CANCELLED"
    room.at(15, 27)
    await room.desk.tick()
    assert dad.net(CE) == LOT and len(dad.posted) == 2


@pytest.mark.parametrize(
    "wrong", [{"stop_price": 100}, {"target_price": 90}, {"trail_by": 100}, {"side": "SELL", "stop_price": 90}]
)
async def test_a_stop_that_would_close_at_once_is_refused(room: Room, wrong: dict[str, Any]) -> None:  # noqa: F811
    with pytest.raises(IntradayError):
        await room.open(**wrong)
    assert room.home.dad.posted == []


async def test_a_price_that_can_not_be_seen_is_told(room: Room) -> None:  # noqa: F811
    trade = await room.open(auto_exit=False, stop_price=80)
    room.live, room.price = False, 10  # an old price never closes a trade
    await room.desk.tick()
    assert not room.told
    room.now += timedelta(seconds=61)
    await room.desk.tick()
    assert any(kind == "RISK" and "NOT being watched" in message for kind, message in room.told)
    assert (await room.trade(trade)).status == "OPEN"


async def test_an_unfinished_stop_does_not_sell_the_next_morning(room: Room) -> None:  # noqa: F811
    trade, dad = await room.open(auto_exit=False, stop_price=80), room.home.dad
    normal, dad.fill = dad.fill, lambda b: {"orderStatus": "REJECTED", "filledQty": 0}
    room.price = 70
    await room.desk.tick()
    dad.fill = normal
    room.now = datetime.combine(EXPIRY, time(9, 30), IST)
    await room.desk.tick()
    row = await room.trade(trade)
    assert dad.net(CE) == LOT and row.stop_price is None
    assert any("NOT closed" in message for _, message in room.told)


async def test_some_of_the_lots(room: Room) -> None:  # noqa: F811
    mum = await room.add("Mum", MUM)
    trade = await room.open(lots=4, account_ids=[mum.id])
    await room.desk.close(trade.id, "Closed by you", lots=2)
    row = await room.trade(trade)
    assert (row.status, row.closed_quantity) == ("OPEN", 2 * LOT)
    assert (room.home.dad.net(CE), room.home.mum.net(CE)) == (2 * LOT, 2 * LOT)
    room.at(15, 25)
    await room.desk.tick()
    assert (room.home.dad.net(CE), room.home.mum.net(CE)) == (0, 0)


async def test_the_exit_time_may_be_as_late_as_the_option_trades(room: Room) -> None:  # noqa: F811
    """Until 3:45 PM on a normal day, but only until 3:30 PM on the day the option expires."""
    trade = await room.open(auto_exit=True, exit_time="15:44")
    with pytest.raises(IntradayError, match="between 9:20 AM and 3:44 PM"):
        await room.change(trade, exit_time="15:45")
    room.now = datetime.combine(EXPIRY, time(11), IST)
    with pytest.raises(IntradayError, match="between 9:20 AM and 3:29 PM"):
        await room.open(auto_exit=True, exit_time="15:30")
