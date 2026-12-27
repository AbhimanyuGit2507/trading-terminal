"""UP, DOWN, SIDEWAYS and EXIT ALL: bought options first, all or nothing on margin, and the rules."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import time
from typing import Any

import httpx
import pytest

from app.core.calendar import IST
from app.db.models import IntradayTradeModel
from app.providers.dhan_margin import DhanMarginProvider
from app.providers.margin_provider import StressMarginProvider
from app.schemas.domain import (
    IntradayButtonsSchema,
    IntradayExitRequest,
    IntradayOrdersSchema,
    IntradayRule,
    IntradayRulesSchema,
    IntradaySetCreate,
    IntradaySetLeg,
)
from app.services.app_settings import write_setting
from app.services.intraday import IntradayError
from app.services.risk_guard import RiskLimitError
from tests.test_accounts import MUM, Book, family  # noqa: F401
from tests.test_intraday import Room, room  # noqa: F401
from tests.test_live_order_safety import CE, LOT, PE, SEC

HEDGED = [("sold", CE, "SELL"), ("bought", PE, "BUY")]  # the sold one first, to see that it is sent last
LIVE, PAPER = "DHAN_LIVE", "PAPER_LIVE"


async def press(room: Room, legs: Any = HEDGED, mode: str = LIVE, lots: int = 1, **extra: Any) -> IntradayOrdersSchema:  # noqa: F811
    req = IntradaySetCreate(
        id=extra.pop("id", uuid.uuid4()), name="SIDEWAYS", trading_mode=mode,  # type: ignore[arg-type]
        legs=[IntradaySetLeg(id=i, contract_id=c, side=s, lots=lots) for i, c, s in legs], **extra,
    )
    async with room.home.sessions() as session:
        return await room.desk.open_set(session, req)


async def leave(room: Room, mode: str = LIVE, set_id: uuid.UUID | None = None) -> IntradayOrdersSchema:  # noqa: F811
    async with room.home.sessions() as session:
        return await room.desk.exit_all(session, IntradayExitRequest(trading_mode=mode, set_id=set_id))  # type: ignore[arg-type]


async def set_rules(room: Room, *rules: dict[str, Any], real: bool = False) -> None:  # noqa: F811
    made = [IntradayRule(id=str(n), **r) for n, r in enumerate(rules)]
    async with room.home.sessions() as session:
        await room.desk.save_rules(session, IntradayRulesSchema(rules=made, real=real))


async def set_undo(room: Room) -> None:  # noqa: F811
    async with room.home.sessions() as session:
        await room.desk.save_buttons(session, IntradayButtonsSchema(undo=True))


def sent(book: Book) -> list[tuple[str, str]]:
    names = {SEC[CE]: "CE", SEC[PE]: "PE"}
    return [(b["transactionType"], names[b["securityId"]]) for b in book.posted]


def refuse(book: Book, side: str) -> None:
    fills = book.fill
    book.fill = lambda b: (
        {"orderStatus": "REJECTED", "filledQty": 0, "omsErrorDescription": "RMS: margin exceeds"}
        if b["transactionType"] == side else fills(b)
    )


def by_side(done: IntradayOrdersSchema) -> dict[str, str]:
    return {t.side: t.status for t in done.trades}


# --- One press -----------------------------------------------------------------------------------


async def test_buys_first_and_every_leg_is_its_own_trade(room: Room) -> None:  # noqa: F811
    done = await press(room, lots=2)
    assert sent(room.home.dad) == [("BUY", "PE"), ("SELL", "CE")]
    assert done.problem is None and by_side(done) == {"BUY": "OPEN", "SELL": "OPEN"}
    assert {t.contract_id: t.open_lots for t in done.trades} == {CE: 2, PE: 2}
    assert (room.home.dad.net(PE), room.home.dad.net(CE)) == (2 * LOT, -2 * LOT)


async def test_the_same_press_twice_sends_once(room: Room) -> None:  # noqa: F811
    key = uuid.uuid4()
    first, again = await press(room, id=key), await press(room, id=key)
    assert len(room.home.dad.posted) == 2
    assert {t.id for t in first.trades} == {t.id for t in again.trades}


async def test_not_enough_money_for_the_sold_leg_buys_nothing(room: Room) -> None:  # noqa: F811
    room.home.dad.funds = 100 * LOT + 5_000  # enough for the bought option alone
    with pytest.raises(RiskLimitError, match=r"Insufficient margin.*Nothing was sent"):
        await press(room)
    assert room.home.dad.posted == []
    assert {t.status for t in (await room.state()).trades} == {"FAILED"}
    assert (await press(room, [("b", PE, "BUY")])).problem is None  # the bought one alone does fit


async def test_dhan_refuses_the_sold_leg_after_the_bought_one_filled(room: Room) -> None:  # noqa: F811
    refuse(room.home.dad, "SELL")
    done = await press(room)
    assert by_side(done) == {"BUY": "OPEN", "SELL": "FAILED"}
    assert "Only the bought options are open" in (done.problem or "") and "margin exceeds" in (done.problem or "")
    await room.desk.tick()
    assert sent(room.home.dad) == [("BUY", "PE"), ("SELL", "CE")]  # never undone without being asked


async def test_the_bought_leg_is_taken_back_when_the_user_wants_that(room: Room) -> None:  # noqa: F811
    await set_undo(room)
    book = room.home.dad
    works = book.fill
    refuse(book, "SELL")
    done = await press(room)
    assert "being sold again" in (done.problem or "")
    book.fill = works
    await room.desk.tick()
    assert sent(book) == [("BUY", "PE"), ("SELL", "CE"), ("SELL", "PE")]
    assert book.positions == []
    assert {t.status for t in (await room.state()).trades} == {"CLOSED", "FAILED"}


async def test_a_bought_leg_that_does_not_fill_stops_the_sold_one(room: Room) -> None:  # noqa: F811
    room.home.dad.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    done = await press(room)
    assert sent(room.home.dad) == [("BUY", "PE")]
    assert by_side(done) == {"BUY": "FAILED", "SELL": "FAILED"}
    assert done.problem and "could not be bought" in done.problem


async def test_what_can_not_be_told_apart_is_refused(room: Room) -> None:  # noqa: F811
    with pytest.raises(IntradayError, match="same strike"):
        await press(room, [("a", CE, "BUY"), ("b", CE, "SELL")])
    await press(room, [("a", CE, "BUY")])
    with pytest.raises(IntradayError, match="already have an open trade"):
        await press(room)
    room.live = False
    with pytest.raises(IntradayError, match="no live price"):
        await press(room, [("b", PE, "BUY")])
    assert len(room.home.dad.posted) == 1


async def test_other_accounts_take_the_whole_set_and_leave_with_it(room: Room) -> None:  # noqa: F811
    mum = await room.add("Mum", MUM, size="2")
    done = await press(room, account_ids=[mum.id])
    assert sent(room.home.mum) == [("BUY", "PE"), ("SELL", "CE")]
    assert (room.home.mum.net(PE), room.home.mum.net(CE)) == (2 * LOT, -2 * LOT)
    assert [a.status for t in done.trades for a in t.accounts] == ["DONE", "DONE"]
    out = await leave(room)
    assert out.problem is None
    assert room.home.dad.positions == [] and room.home.mum.positions == []


# --- EXIT ALL ------------------------------------------------------------------------------------


async def test_exit_all_buys_back_the_sold_one_first(room: Room) -> None:  # noqa: F811
    await press(room)
    out = await leave(room)
    assert sent(room.home.dad)[2:] == [("BUY", "CE"), ("SELL", "PE")]
    assert out.problem is None and by_side(out) == {"BUY": "CLOSED", "SELL": "CLOSED"}
    assert (await leave(room)).trades == []


async def test_the_protection_stays_while_the_sold_one_is_open(room: Room) -> None:  # noqa: F811
    await press(room)
    works = room.home.dad.fill
    refuse(room.home.dad, "BUY")
    out = await leave(room)
    assert room.home.dad.net(PE) == LOT and "protects a sold option" in (out.problem or "")
    room.home.dad.fill = works
    assert (await leave(room)).problem is None
    assert room.home.dad.positions == []


async def test_paper_and_real_are_left_apart(room: Room) -> None:  # noqa: F811
    await press(room)
    paper = await press(room, mode=PAPER)
    assert paper.problem is None and by_side(paper) == {"BUY": "OPEN", "SELL": "OPEN"}
    await leave(room, PAPER)
    assert len(room.home.dad.posted) == 2
    assert room.home.dad.net(CE) == -LOT


# --- Rules ---------------------------------------------------------------------------------------


async def test_rules_close_paper_trades_at_once_and_real_ones_only_when_switched_on(room: Room) -> None:  # noqa: F811
    real, paper = await press(room), await press(room, mode=PAPER)
    assert {t.auto_exit for t in real.trades} == {False} and {t.auto_exit for t in paper.trades} == {True}
    room.at(15, 26)
    await room.desk.tick()
    await room.desk.tick()  # the bought one waited for the sold one
    left = {(t.trading_mode, t.status) for t in (await room.state()).trades}
    assert left == {(LIVE, "OPEN"), (PAPER, "CLOSED")}
    assert len(room.home.dad.posted) == 2


async def test_real_trades_leave_at_the_rules_time_sold_first(room: Room) -> None:  # noqa: F811
    await set_rules(room, {"kind": "CLOSE_AT", "time": "15:10"}, {"kind": "CLOSE_AT", "time": "14:50", "days": "EXPIRY"}, real=True)
    done = await press(room)
    assert {t.exit_at.astimezone(IST).time() for t in done.trades} == {time(15, 10)}
    room.at(15, 11)
    await room.desk.tick()
    await room.desk.tick()
    assert sent(room.home.dad)[2:] == [("BUY", "CE"), ("SELL", "PE")]
    assert room.home.dad.positions == []


@pytest.mark.parametrize(
    ("rule", "ce", "pe", "closes"),
    [
        ({"kind": "SET_LOSS", "value": 1000}, 100 + 900 / LOT, 100, False),
        ({"kind": "SET_LOSS", "value": 1000}, 100 + 1100 / LOT, 100, True),
        ({"kind": "SET_PROFIT", "value": 1000}, 100 - 600 / LOT, 100 + 600 / LOT, True),  # both legs together
        ({"kind": "SET_LOSS", "value": 10, "unit": "PCT"}, 125, 100, True),  # nothing net: 10% of everything, 20 a share
        ({"kind": "SET_LOSS", "value": 10, "unit": "PCT"}, 115, 100, False),
        ({"kind": "DAY_PROFIT", "value": 1000}, 100 - 1100 / LOT, 100, True),
        ({"kind": "DAY_LOSS", "value": 1000, "on": False}, 200, 100, False),
    ],
)
async def test_loss_and_profit_rules(room: Room, rule: dict[str, Any], ce: float, pe: float, closes: bool) -> None:  # noqa: F811
    await set_rules(room, rule, real=True)
    room.home.dad.fill = lambda b: {"orderStatus": "TRADED", "filledQty": b["quantity"], "averageTradedPrice": 100.0}
    await press(room)
    room.prices = {CE: ce, PE: pe}
    for _ in range(3):
        await room.desk.tick()
    assert (room.home.dad.positions == []) is closes
    if closes:
        assert sent(room.home.dad)[2:] == [("BUY", "CE"), ("SELL", "PE")]
        assert all("reached" in (t.exit_reason or "") for t in (await room.state()).trades)


async def test_amount_rules_leave_real_trades_alone_until_switched_on(room: Room) -> None:  # noqa: F811
    await set_rules(room, {"kind": "SET_LOSS", "value": 100})
    await press(room)
    room.prices = {CE: 300}
    await room.desk.tick()
    await room.desk.tick()
    assert len(room.home.dad.posted) == 2


async def test_after_the_day_limit_no_new_trades(room: Room) -> None:  # noqa: F811
    await set_rules(room, {"kind": "DAY_LOSS", "value": 1000})
    await press(room, [("a", CE, "BUY")], PAPER)
    room.prices = {CE: 50}
    await room.desk.tick()
    await room.desk.tick()
    with pytest.raises(IntradayError, match="limit of ₹1,000 was reached today"):
        await press(room, [("a", PE, "BUY")], PAPER)
    await set_rules(room, {"kind": "DAY_LOSS", "value": 1000, "on": False})
    assert (await press(room, [("a", PE, "BUY")], PAPER)).problem is None


async def test_last_entry_and_number_of_trades(room: Room) -> None:  # noqa: F811
    await set_rules(room, {"kind": "MAX_TRADES", "value": 1}, {"kind": "LAST_ENTRY", "time": "14:00"})
    await press(room, mode=PAPER)  # two options, but one trade
    await leave(room, PAPER)
    with pytest.raises(IntradayError, match="1 trades a day"):
        await press(room, mode=PAPER)
    await press(room)  # these hold for real money too, counted apart
    room.at(14, 0)
    with pytest.raises(IntradayError, match="no new trades after 2:00 PM"):
        await press(room, mode=PAPER)


async def test_a_missing_price_is_told_and_closes_nothing(room: Room) -> None:  # noqa: F811
    await set_rules(room, {"kind": "SET_LOSS", "value": 10}, real=True)
    await press(room)
    room.live, room.prices = False, {CE: 500}
    await room.desk.tick()
    room.at(11, 5)
    await room.desk.tick()
    assert any("NOT being watched" in m for _, m in room.told)
    assert len(room.home.dad.posted) == 2


async def test_the_old_settings_become_rules(room: Room) -> None:  # noqa: F811
    async with room.home.sessions() as session:
        await write_setting(session, "intraday_v1", {"exit_time": "15:05", "expiry_exit_time": "13:30", "stop_pct": 30})
        await session.commit()
        rules = (await room.desk.rules(session)).rules
    assert [(r.kind, r.time, r.value) for r in rules] == [
        ("CLOSE_AT", "15:05", None), ("CLOSE_AT", "13:30", None), ("SET_LOSS", None, 30),
    ]


async def test_an_order_cut_off_before_the_sold_leg_is_not_forgotten(room: Room) -> None:  # noqa: F811
    """Another copy of the server may still be sending the rest, so it is given up only later."""
    refuse(room.home.dad, "SELL")
    done = await press(room)
    sold = next(t for t in done.trades if t.side == "SELL")
    async with room.home.sessions() as session:
        row = await session.get(IntradayTradeModel, sold.id)
        assert row is not None and row.closed_at is not None and row.message


# --- Dhan's margin for the whole basket ------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "total", "source"),
    [
        (lambda: httpx.Response(200, json={"totalMargin": 41_000.0, "spanMargin": 30_000.0, "exposure": 11_000.0}), 41_000, "dhan_span_api"),
        (lambda: httpx.Response(404, json={}), None, None),
    ],
)
async def test_basket_margin(room: Room, answer: Callable[[], httpx.Response], total: float | None, source: str | None) -> None:  # noqa: F811
    asked: list[str] = []

    def dhan(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path.endswith("/multi"):
            return answer()
        return httpx.Response(200, json={"totalMargin": 90_000.0, "spanMargin": 80_000.0, "exposureMargin": 10_000.0})

    home = room.home
    async with httpx.AsyncClient(transport=httpx.MockTransport(dhan)) as client:
        margin = DhanMarginProvider(home.broker._tokens, home.broker._scrip, StressMarginProvider(), http_client=client)
        home.guard._margin = margin  # type: ignore[assignment]
        home.dad.funds = 60_000
        if total is None:  # both legs in full, 1,80,000: our own estimate of the relief does not count
            with pytest.raises(RiskLimitError, match="Insufficient margin"):
                await press(room)
            assert len(asked) == 3 and home.dad.posted == []
        else:
            assert (await press(room)).problem is None
            assert asked == ["/v2/margincalculator/multi"]
            assert next(iter(margin._cache.values()))[1].margin_source == source
