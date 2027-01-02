"""A smart order starts in the middle and goes to the other side in steps. New trades give up; exits get done."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.providers import dhan_broker
from app.schemas.domain import LegQuoteSchema
from app.services import smart_order
from app.services.smart_order import is_wide, price_at, step_at, worst
from tests.test_accounts import family  # noqa: F401
from tests.test_intraday import Room, room  # noqa: F401
from tests.test_intraday_runs import SIMPLE, Desk, leave_all
from tests.test_intraday_sets import LIVE, PAPER
from tests.test_live_order_safety import CE, LOT, PE


class Market:
    """Orders wait at Dhan until their price reaches the other side, and can be changed."""

    def __init__(self, desk: Desk) -> None:
        self.desk, self.book = desk, desk.dad
        self.changes: list[dict[str, Any]] = []
        self.refuse_changes = False
        self.stuck = False
        self.ignores_market = False
        self.book.fill = lambda body: {"orderStatus": "PENDING", "filledQty": 0, "averageTradedPrice": 0}
        original = type(self.book).__call__

        def call(book: Any, request: httpx.Request) -> httpx.Response:
            if request.method == "PUT":
                body = json.loads(request.content)
                self.changes.append(body)
                if self.refuse_changes:
                    return httpx.Response(400, json={"errorMessage": "too many changes"})
                order = book.orders[body["orderId"]]
                if order["orderStatus"] != "PENDING":
                    return httpx.Response(400, json={"errorMessage": "already done"})
                order.update(orderType=body["orderType"], price=body["price"])
                self.match()
                return httpx.Response(200, json={"orderId": body["orderId"], "orderStatus": "PENDING"})
            answer = original(book, request)
            self.match()
            return answer

        self.desk.room.home.exchange.books[next(k for k, v in desk.room.home.exchange.books.items() if v is self.book)] = (
            _Calls(self.book, call)  # type: ignore[assignment]
        )

    def match(self) -> None:
        prices, usual = self.desk.room.prices, self.desk.room.price
        for order in self.book.orders.values():
            if order["orderStatus"] != "PENDING" or self.stuck or (self.ignores_market and order["orderType"] == "MARKET"):
                continue
            contract = CE if order["securityId"] == dhan_id(CE) else PE
            last, buys = prices.get(contract, usual), order["transactionType"] == "BUY"
            far = last + 1 if buys else last - 1
            if order["orderType"] == "MARKET" or (float(order["price"]) >= far if buys else float(order["price"]) <= far):
                order.update(orderStatus="TRADED", filledQty=order["quantity"], averageTradedPrice=far)
                self.book.move(order["securityId"], order["transactionType"], order["quantity"])


class _Calls:
    def __init__(self, book: Any, call: Callable[[Any, httpx.Request], httpx.Response]) -> None:
        self._book, self._call = book, call

    def __call__(self, request: httpx.Request) -> httpx.Response:
        return self._call(self._book, request)


def dhan_id(contract: str) -> str:
    from tests.test_live_order_safety import SEC

    return SEC[contract]


@pytest.fixture()
async def desk(room: Room, monkeypatch: pytest.MonkeyPatch) -> Desk:  # noqa: F811
    monkeypatch.setattr(smart_order, "STEP_S", 0.1)
    made = Desk(room)
    await made.plans(("x", SIMPLE))
    room.desk.smart = True
    room.desk.patience_s = 0.6
    room.home.main._virtual.look_every_s = 0.02
    return made


def prices(market: Market) -> list[float]:
    return [float(market.book.posted[0]["price"]), *(float(c["price"]) for c in market.changes)]


async def test_it_goes_to_the_other_side_in_steps(desk: Desk) -> None:
    market = Market(desk)
    done = await desk.push("UP", LIVE)
    assert done.problem is None and desk.dad.net(CE) == LOT
    assert prices(market) == [100.0, 100.5, 101.0]
    assert len(desk.dad.posted) == 1, "the price of one order is changed, no second order is sent"
    trade = done.trades[0]
    assert (trade.entry_price, trade.slippage_pct, trade.working) == (101.0, 1.0, None)


async def test_a_new_trade_gives_up_when_the_price_runs_away(desk: Desk) -> None:
    market = Market(desk)

    async def run_away() -> None:
        while not desk.dad.posted:
            await asyncio.sleep(0.005)
        desk.room.price = 110.0

    done, _ = await asyncio.gather(desk.push("UP", LIVE), run_away())
    assert desk.dad.net(CE) == 0 and max(prices(market)) <= 102.0
    assert [o["orderStatus"] for o in desk.dad.orders.values()] == ["CANCELLED"]
    assert "within 2%" in (done.problem or "")


async def test_an_exit_ends_as_a_market_order(desk: Desk) -> None:
    await desk.push("UP", LIVE)
    market = Market(desk)

    async def fall() -> None:
        for _ in range(60):
            await asyncio.sleep(0.02)
            desk.room.price -= 2
            if desk.dad.net(CE) == 0:
                return

    await asyncio.gather(leave_all(desk, LIVE), fall())
    assert desk.dad.net(CE) == 0
    assert market.changes[-1]["orderType"] == "MARKET" and len(market.changes) <= dhan_broker._MOST_CHANGES + 1


async def test_a_market_order_that_does_not_fill_becomes_a_limit_past_the_other_side(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dhan_broker, "_MARKET_FILLS_WITHIN_S", 0.05)
    await desk.push("UP", LIVE)
    market = Market(desk)
    market.ignores_market = True

    async def fall() -> None:
        while not any(c["orderType"] == "MARKET" for c in market.changes):
            await asyncio.sleep(0.005)
            desk.room.price -= 0.5

    await asyncio.gather(leave_all(desk, LIVE), fall())
    assert [c["orderType"] for c in market.changes[-2:]] == ["MARKET", "LIMIT"]
    assert desk.dad.net(CE) == 0


async def test_a_refused_change_still_gets_the_exit_done_or_says_so(desk: Desk) -> None:
    await desk.push("UP", LIVE)
    market = Market(desk)
    market.refuse_changes = market.stuck = True
    left = await leave_all(desk, LIVE)
    assert desk.dad.net(CE) == LOT and left.problem
    market.refuse_changes = market.stuck = False
    await leave_all(desk, LIVE)
    assert desk.dad.net(CE) == 0


@pytest.mark.parametrize(("do", "held"), [("FILL", LOT), ("CANCEL", 0)])
async def test_fill_now_and_cancel(desk: Desk, do: str, held: int) -> None:
    market = Market(desk)
    desk.room.desk.patience_s = 5.0
    market.stuck = True
    press = asyncio.create_task(desk.push("UP", LIVE))
    seen = None
    for _ in range(100):
        await asyncio.sleep(0.02)
        trades = (await desk.room.state()).trades
        if trades and trades[0].working:
            seen = trades[0]
            break
    assert seen is not None and seen.working is not None and seen.working.steps == 3
    market.stuck = False
    desk.room.price = 103.0  # beyond the limit, so it does not fill by itself
    async with desk.room.home.sessions() as session:
        await desk.room.desk.hurry(session, seen.id, do)  # type: ignore[arg-type]
    done = await asyncio.wait_for(press, 3)
    assert desk.dad.net(CE) == held
    assert ("Cancelled by you" in (done.problem or "")) == (do == "CANCEL")


async def test_bought_ones_first_and_nothing_sold_without_them(desk: Desk) -> None:
    from tests.test_intraday_runs import leg

    await desk.plans(("x", [leg("s", "SELL", "CE", up=True), leg("b", "BUY", "PE", up=True)]))
    market = Market(desk)
    market.stuck = True
    done = await desk.push("UP", LIVE)
    assert done.problem and [p["transactionType"] for p in desk.dad.posted] == ["BUY"]
    assert desk.dad.net(CE) == desk.dad.net(PE) == 0


async def test_paper_follows_the_same_steps(desk: Desk) -> None:
    done = await desk.push("UP", PAPER)
    assert (done.trades[0].entry_price, done.trades[0].slippage_pct) == (101.0, 1.0)

    async def run_away() -> None:
        while desk.room.desk._broker.board.of(PE, False) is None:
            await asyncio.sleep(0.005)
        desk.room.prices[PE] = 110.0

    with pytest.raises(ValueError, match="moved more than 2%"):
        await asyncio.gather(desk.push("SIDEWAYS", PAPER), run_away())
    assert len(await desk.held()) == 1


def test_the_rules() -> None:
    quote = LegQuoteSchema.model_construct(contract_id=CE, bid=100.0, ask=104.0, ltp=101.0, delta=0.5)
    assert [price_at(s, "BUY", quote) for s in (1, 2, 3)] == [102.0, 103.0, 104.0]
    assert [price_at(s, "SELL", quote) for s in (1, 2, 3)] == [102.0, 101.0, 100.0]
    assert [step_at(t, 20) for t in (0, 2.9, 3, 6, 19)] == [1, 1, 2, 3, 3]
    assert [step_at(t, 3) for t in (0, 1, 2)] == [1, 2, 3]
    assert is_wide(quote, 0.05) and not is_wide(quote.model_copy(update={"ask": 100.2}), 0.05)
    assert (worst("BUY", 100, 2), worst("SELL", 100, 2)) == (102.0, 98.0)
    alone = quote.model_copy(update={"bid": 0.0})
    assert price_at(1, "SELL", alone) == 101.0
