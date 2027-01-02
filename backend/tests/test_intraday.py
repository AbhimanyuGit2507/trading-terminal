"""The timed exit may touch real money, so: only the chosen trade, only once, and never silently late."""

from __future__ import annotations

import struct
import uuid
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.api.deps import get_intraday_desk, get_ready_plans
from app.core.calendar import IST, is_trading_day
from app.db.models import IntradayTradeModel
from app.db.session import get_db_session
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.schemas.domain import (
    IntradayRule,
    IntradayRulesSchema,
    IntradayTradeCreate,
    IntradayTradeSchema,
    IntradayTradeUpdate,
)
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.intraday import IntradayDesk, IntradayError
from app.services.practice import Collector
from app.services.ready_plans import ReadyPlans
from tests.test_accounts import DAD, MUM, Family, family  # noqa: F401
from tests.test_live_order_safety import CE, EXPIRY, LOT, PE


def _day_before_expiry() -> datetime:
    day = EXPIRY - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return datetime.combine(day, time(11, 0), IST)


class Room:
    """The desk with a clock that the test sets."""

    def __init__(self, home: Family) -> None:
        self.home, self.now = home, _day_before_expiry()
        self.told: list[tuple[str, str]] = []
        self.live, self.price = True, 100.0
        self.prices: dict[str, float] = {}  # of single contracts, where they differ
        market = home.broker._market
        original = market.get_contract_quotes

        async def quotes(contract_ids: list[str], as_of: datetime | None = None) -> Any:
            found = await original(contract_ids, as_of=as_of)
            now = {c: self.prices.get(c, self.price) for c in found}
            return {
                c: q.model_copy(update={"is_live": self.live, "ltp": now[c], "bid": now[c] - 1, "ask": now[c] + 1})
                for c, q in found.items()
            }

        market.get_contract_quotes = quotes  # type: ignore[method-assign]
        self.desk = self.new_desk()

    async def add(self, name: str, client_id: str, **extra: Any) -> Any:
        """Another account, with a login that lasts past the test's own clock."""
        account = await self.home.add(name, client_id, **extra)
        account.tokens.expires_at = self.now + timedelta(days=5)
        return account

    def new_desk(self) -> IntradayDesk:
        home = self.home
        desk = IntradayDesk(
            home.sessions, home.hub, home.main, home.broker, home.broker._market, home.broker._tokens,
            tell=lambda kind, message, _key: self.told.append((kind, message)), clock=lambda: self.now,
        )
        desk.confirm_s = 0
        desk.smart = False  # see test_smart_order
        return desk

    def at(self, hour: int, minute: int, day: datetime | None = None) -> None:
        self.now = datetime.combine((day or self.now).date(), time(hour, minute), IST)

    async def open(self, contract: str = CE, side: str = "BUY", lots: int = 1, mode: str = "DHAN_LIVE",
                   **extra: Any) -> IntradayTradeSchema:
        extra.setdefault("auto_exit", True)
        req = IntradayTradeCreate(
            id=extra.pop("id", uuid.uuid4()), contract_id=contract, side=side, lots=lots,  # type: ignore[arg-type]
            trading_mode=mode, **extra,  # type: ignore[arg-type]
        )
        async with self.home.sessions() as session:
            return await self.desk.open(session, req)

    async def trade(self, trade: IntradayTradeSchema) -> IntradayTradeModel:
        async with self.home.sessions() as session:
            row = await session.get(IntradayTradeModel, trade.id)
            assert row is not None
            return row

    async def change(self, trade: IntradayTradeSchema, **req: Any) -> IntradayTradeSchema:
        async with self.home.sessions() as session:
            return await self.desk.change(session, trade.id, IntradayTradeUpdate(**req))

    async def state(self) -> Any:
        async with self.home.sessions() as session:
            return await self.desk.state(session)


@pytest.fixture()
async def room(family: Family) -> Room:  # noqa: F811
    return Room(family)


# --- The time ------------------------------------------------------------------------------------


async def test_default_times_and_the_users_own(room: Room) -> None:
    normal = await room.open()
    assert normal.exit_at.astimezone(IST).time() == time(15, 25)
    room.now = datetime.combine(EXPIRY, time(11, 0), IST)
    assert (await room.open(PE)).exit_at.astimezone(IST).time() == time(14, 25)
    async with room.home.sessions() as session:
        def times(normal: str, expiry: str) -> IntradayRulesSchema:
            return IntradayRulesSchema(rules=[
                IntradayRule(id="a", kind="CLOSE_AT", time=normal, days="NORMAL"),
                IntradayRule(id="b", kind="CLOSE_AT", time=expiry, days="EXPIRY"),
            ])

        await room.desk.save_rules(session, times("15:10", "13:00"))
        with pytest.raises(IntradayError, match="between"):
            await room.desk.save_rules(session, times("15:50", "13:00"))
    paper = await room.open(PE, mode="PAPER_LIVE")
    assert paper.exit_at.astimezone(IST).time() == time(13, 0)
    assert (await room.trade(normal)).exit_at.replace(tzinfo=None) == normal.exit_at.replace(tzinfo=None)


async def test_mis_leaves_before_dhans_own_exit(room: Room) -> None:
    trade = await room.open(product_type="INTRADAY")
    assert trade.exit_at.astimezone(IST).time() == time(15, 20)
    with pytest.raises(IntradayError, match="Dhan closes MIS"):
        await room.change(trade, auto_exit=True, exit_time="15:25")


async def test_a_time_that_has_passed_is_refused_before_anything_is_sent(room: Room) -> None:
    room.at(15, 26)
    with pytest.raises(IntradayError, match="has passed"):
        await room.open()
    assert room.home.dad.posted == []


# --- Closing -------------------------------------------------------------------------------------


@pytest.mark.parametrize("side", ["BUY", "SELL"])
async def test_closes_the_real_trade_once_at_its_time(room: Room, side: str) -> None:
    trade = await room.open(side=side, lots=2)
    assert (trade.status, trade.open_lots) == ("OPEN", 2)
    room.at(15, 24)
    await room.desk.tick()
    assert abs(room.home.dad.net(CE)) == 2 * LOT
    room.at(15, 25)
    await room.desk.tick()
    await room.desk.tick()
    done = await room.trade(trade)
    assert room.home.dad.net(CE) == 0 and len(room.home.dad.posted) == 2
    assert (done.status, done.exit_reason) == ("CLOSED", "Timed exit at 3:25 PM")
    assert any("is closed" in message for _, message in room.told)


async def test_nothing_happens_where_it_was_not_switched_on(room: Room) -> None:
    trade = await room.open(auto_exit=False)
    room.at(15, 28)
    await room.desk.tick()
    assert room.home.dad.net(CE) == LOT and (await room.trade(trade)).status == "OPEN"


async def test_switching_it_off_and_on_again(room: Room) -> None:
    trade = await room.open()
    await room.change(trade, auto_exit=False)
    room.at(15, 25)
    await room.desk.tick()
    assert room.home.dad.net(CE) == LOT
    await room.change(trade, auto_exit=True, exit_time="15:27")
    await room.desk.tick()
    assert room.home.dad.net(CE) == LOT
    room.at(15, 27)
    await room.desk.tick()
    assert room.home.dad.net(CE) == 0


async def test_other_positions_are_left_alone(room: Room) -> None:
    room.home.dad.hold(PE, -3 * LOT)
    await room.open()
    room.at(15, 25)
    await room.desk.tick()
    assert (room.home.dad.net(CE), room.home.dad.net(PE)) == (0, -3 * LOT)


async def test_a_contract_that_is_already_held_is_refused(room: Room) -> None:
    room.home.dad.hold(PE, LOT)
    with pytest.raises(IntradayError, match="already holds"):
        await room.open(PE)
    await room.open()
    with pytest.raises(IntradayError, match="already have an open trade"):
        await room.open()
    assert len(room.home.dad.posted) == 1


async def test_more_bought_elsewhere_is_not_sold(room: Room) -> None:
    await room.open()
    room.home.dad.move("111", "BUY", 2 * LOT)
    room.at(15, 25)
    await room.desk.tick()
    assert room.home.dad.net(CE) == 2 * LOT


async def test_already_closed_in_the_dhan_app_sends_nothing(room: Room) -> None:
    trade = await room.open()
    room.home.dad.positions.clear()
    room.at(15, 25)
    await room.desk.tick()
    done = await room.trade(trade)
    assert len(room.home.dad.posted) == 1
    assert (done.status, done.exit_reason) == ("CLOSED", "Closed outside this page")
    assert (await room.state()).trades[0].pnl is None  # closed at a price nobody told us


async def test_kill_switch_and_timed_exit_do_not_both_close(room: Room) -> None:
    trade = await room.open()
    async with room.home.sessions() as session:
        assert (await room.home.guard.trigger_kill_switch(session, "test")).flat
    room.at(15, 25)
    await room.desk.tick()
    assert len(room.home.dad.posted) == 1 and (await room.trade(trade)).status == "CLOSED"


async def test_an_exit_that_does_not_fill_is_replaced_not_doubled(room: Room) -> None:
    trade = await room.open()
    fill = room.home.dad.fill
    room.home.dad.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    room.at(15, 25)
    await room.desk.tick()
    assert (await room.trade(trade)).status == "CLOSING"
    room.home.dad.fill = fill
    room.at(15, 26)
    await room.desk.tick()
    assert [o["orderStatus"] for o in room.home.dad.orders.values()] == ["TRADED", "CANCELLED", "TRADED"]
    assert room.home.dad.net(CE) == 0 and (await room.trade(trade)).status == "CLOSED"


async def test_a_partly_filled_exit_closes_only_the_rest(room: Room) -> None:
    await room.open(lots=3)
    fill = room.home.dad.fill
    room.home.dad.fill = lambda b: {
        "orderStatus": "PART_TRADED", "filledQty": LOT, "averageTradedPrice": b["price"]
    }
    room.at(15, 25)
    await room.desk.tick()
    room.home.dad.fill = fill
    room.at(15, 26)
    await room.desk.tick()
    assert room.home.dad.posted[-1]["quantity"] == 2 * LOT and room.home.dad.net(CE) == 0


async def test_an_unknown_exit_is_never_sent_again(room: Room) -> None:
    trade = await room.open()
    room.home.dad.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0, "correlationId": "not found"}
    room.home.dad.post_failure = lambda: httpx.Response(502)
    for minute in (25, 26, 27, 28):
        room.at(15, minute)
        await room.desk.tick()
    assert len(room.home.dad.posted) == 2
    assert any("not closed yet" in message and "Dhan app" in message for _, message in room.told)
    assert "Not closed yet" in ((await room.trade(trade)).message or "")


async def test_a_waiting_entry_is_cancelled_at_exit_time(room: Room) -> None:
    room.home.dad.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    trade = await room.open()
    assert trade.status == "WAITING"
    room.at(15, 25)
    await room.desk.tick()
    assert room.home.dad.orders["O1"]["orderStatus"] == "CANCELLED" and len(room.home.dad.posted) == 1
    assert (await room.trade(trade)).status == "FAILED"


async def test_copied_accounts_leave_too(room: Room) -> None:
    mum = await room.add("Mum", MUM, size="2")
    trade = await room.open(account_ids=[mum.id])
    assert trade.accounts[0].status == "DONE" and room.home.mum.net(CE) == 2 * LOT
    room.at(15, 25)
    await room.desk.tick()
    assert (room.home.dad.net(CE), room.home.mum.net(CE)) == (0, 0)


# --- When the server or the login was away -------------------------------------------------------


async def test_a_restart_just_before_the_time_still_closes(room: Room) -> None:
    await room.open()
    room.desk = room.new_desk()
    room.at(15, 28)  # and three minutes late
    await room.desk.tick()
    assert room.home.dad.net(CE) == 0


async def test_a_missed_day_is_reported_and_left_to_the_user(room: Room) -> None:
    trade = await room.open()
    room.now = datetime.combine(EXPIRY, time(9, 30), IST)
    await room.desk.tick()
    row = await room.trade(trade)
    assert room.home.dad.net(CE) == LOT
    assert (row.status, row.auto_exit) == ("OPEN", False)
    assert any(kind == "RISK" and "NOT closed" in message for kind, message in room.told)
    await room.desk.close(trade.id, "Closed by you")
    assert room.home.dad.net(CE) == 0


async def test_expired_trade_is_ended_without_an_order(room: Room) -> None:
    trade = await room.open(auto_exit=False)
    room.now = datetime.combine(EXPIRY, time(15, 31), IST)
    await room.desk.tick()
    row = await room.trade(trade)
    assert (row.status, row.exit_reason, len(room.home.dad.posted)) == ("CLOSED", "Held to expiry", 1)


async def test_a_lost_login_is_told_before_the_time_and_closing_resumes(room: Room) -> None:
    await room.open()
    tokens = room.home.broker._tokens
    token, tokens.access_token = tokens.access_token, None
    room.at(15, 16)
    await room.desk.tick()
    assert any("Dhan is not connected" in message for _, message in room.told)
    room.at(15, 25)
    await room.desk.tick()
    tokens.access_token = token
    room.at(15, 26)
    await room.desk.tick()
    assert room.home.dad.net(CE) == 0


# --- Opening -------------------------------------------------------------------------------------


async def test_the_same_request_twice_opens_one_trade(room: Room) -> None:
    key = uuid.uuid4()
    await room.open(id=key)
    again = await room.open(id=key)
    assert again.status == "OPEN" and len(room.home.dad.posted) == 1


async def test_a_refused_entry_leaves_nothing_to_close(room: Room) -> None:
    room.home.guard.active_execution_mode = "PAPER_LIVE"
    with pytest.raises(RuntimeError, match="the app is on Paper"):
        await room.open()
    room.home.guard.active_execution_mode = "DHAN_LIVE"
    room.home.dad.fill = lambda b: {"orderStatus": "REJECTED", "omsErrorDescription": "no margin"}
    trade = await room.open()
    assert (trade.status, trade.message) == ("FAILED", "no margin")
    room.at(15, 25)
    await room.desk.tick()
    assert len(room.home.dad.posted) == 1


async def test_no_trade_without_a_live_price_or_an_open_market(room: Room) -> None:
    room.live = False
    with pytest.raises(IntradayError, match="no live price"):
        await room.open(mode="PAPER_LIVE")
    room.live = True
    room.at(9, 0)
    with pytest.raises(IntradayError, match="market is closed"):
        await room.open()


async def test_paper_trade_touches_no_real_account(room: Room) -> None:
    trade = await room.open(mode="PAPER_LIVE", lots=2)
    assert trade.entry_price == 101.0
    assert (await room.state()).trades[0].pnl == -1.0 * 2 * LOT
    room.at(15, 25)
    await room.desk.tick()
    shown = (await room.state()).trades[0]
    assert (shown.status, shown.exit_price, shown.pnl) == ("CLOSED", 99.0, -2.0 * 2 * LOT)
    assert room.home.dad.calls == []
    assert room.told[-1][0] == "PAPER"


async def _no_funds() -> None:
    return None


def test_api(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    app = app_main.app

    async def session() -> Any:
        async with room.home.sessions() as s:
            yield s

    app.dependency_overrides[get_db_session] = session
    app.dependency_overrides[get_intraday_desk] = lambda: room.desk
    app.dependency_overrides[get_ready_plans] = lambda: ReadyPlans(room.desk, Collector(room.home.sessions), _no_funds)

    from tests.test_intraday_levels import Levels

    Levels(room)  # live prices of the index
    try:
        with TestClient(app) as http:
            base = "/api/v1/intraday"
            rules = http.get(base).json()["rules"]
            assert [(r["time"], r["days"]) for r in rules["rules"]] == [("15:25", "NORMAL"), ("14:25", "EXPIRY")]
            assert rules["real"] is False
            rule = {"id": "a", "kind": "CLOSE_AT", "time": "15:00"}
            assert http.put(f"{base}/rules", json={"rules": [{**rule, "time": "25:99"}]}).status_code == 422
            assert http.put(f"{base}/rules", json={"rules": [{**rule, "time": None}]}).status_code == 422
            assert http.put(f"{base}/rules", json={"rules": [{**rule, "time": "08:00"}]}).status_code == 400
            assert http.put(f"{base}/stocks", json={"symbols": ["RELIANCE", "NOPE"]}).status_code == 400
            assert http.put(f"{base}/stocks", json={"symbols": ["RELIANCE", "RELIANCE"]}).json()["symbols"] == ["RELIANCE"]
            plan = {"id": "p", "name": "Mine", "legs": [{"id": "1", "side": "SELL", "kind": "PE", "offset": -2, "up": True}]}
            assert http.put(f"{base}/buttons", json={"active": "x", "plans": [plan]}).status_code == 400
            assert http.put(f"{base}/buttons", json={"active": "p", "plans": [plan]}).status_code == 200
            assert http.get(base).json()["buttons"]["plans"][0]["legs"][0]["offset"] == -2
            body = {
                "id": str(uuid.uuid4()), "contract_id": CE, "side": "BUY", "lots": 1,
                "trading_mode": "PAPER_LIVE", "auto_exit": True,
            }
            made = http.post(f"{base}/trades", json=body)
            assert made.status_code == 200, made.text
            url = f"{base}/trades/{body['id']}"
            assert http.patch(url, json={"auto_exit": True, "exit_time": "15:00"}).json()["auto_exit"] is True
            assert http.post(f"{url}/close").json()["status"] == "CLOSED"
            press = {
                "id": str(uuid.uuid4()), "button": "UP", "trading_mode": "PAPER_LIVE", "symbol": "NIFTY",
                "expiry": EXPIRY.isoformat(), "boost": True,
            }
            made = http.post(f"{base}/press", json=press)
            assert [t["status"] for t in made.json()["trades"]] == ["OPEN", "OPEN"], made.text
            key = {k: press[k] for k in ("trading_mode", "symbol", "expiry")}
            assert http.put(f"{base}/mode", json={**key, "mode": "AUTOMATIC"}).json()["runs"][0]["mode"] == "AUTOMATIC"
            marker = {**key, "id": str(uuid.uuid4()), "kind": "STOP", "unit": "PCT", "level": -5}
            assert http.post(f"{base}/markers", json=marker).json()["levels"][0]["status"] == "WAITING"
            assert http.post(f"{base}/markers", json={**marker, "kind": "ENTRY"}).status_code == 422
            assert http.post(f"{base}/levels/{marker['id']}/act").status_code == 400
            assert http.get(f"{base}/practice").status_code == 200
            left = http.post(f"{base}/exit-all", json={"trading_mode": "PAPER_LIVE"}).json()
            assert (left["problem"], [t["status"] for t in left["trades"]]) == (None, ["CLOSED", "CLOSED"])
            assert http.patch(url, json={"auto_exit": False}).status_code == 400
            assert http.patch(f"{base}/trades/{uuid.uuid4()}", json={"auto_exit": False}).status_code == 404
            assert http.post(f"{base}/trades", json={**body, "id": str(uuid.uuid4()), "lots": 999}).status_code == 403
    finally:
        app.dependency_overrides = {}


# --- The one-minute candle -----------------------------------------------------------------------


def test_minute_candle_counts_from_its_own_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.providers import dhan_ws

    clock = [datetime(2026, 11, 25, 10, 0, 30, tzinfo=IST)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return clock[0]

    monkeypatch.setattr(dhan_ws, "datetime", Clock)
    master = DhanScripMaster(tmp_path / "s.csv")
    provider = DhanLiveMarketProvider(token_manager=DhanTokenManager(), scrip_master=master)
    spot = "IDX_I:NIFTY:SPOT"

    def price(value: float) -> None:
        provider.process_binary_message(struct.pack("<BHBIfI", 2, 16, 0, 13, value, 1))

    price(24000)
    assert provider.current_candles([spot])[spot].whole is False  # joined half way
    clock[0] += timedelta(seconds=30)
    assert provider.current_candles([spot]) == {}  # nothing traded in the new minute yet
    for value in (24010, 24018, 24003, 24012):
        price(value)
    candle = provider.current_candles([spot])[spot]
    assert (candle.whole, candle.open, candle.high, candle.low, candle.last) == (True, 24010, 24018, 24003, 24012)
