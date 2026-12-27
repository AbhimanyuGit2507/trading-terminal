"""Real-money safety: no double orders, no false fills, no exit that opens a trade."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.calendar import IST, get_expiries, get_instrument_spec
from app.core.contracts import build_option_contract_id
from app.core.money import indian
from app.db.base import Base
from app.db.models import LiveOrderModel, RiskConfigModel
from app.providers.dhan_broker import DhanBrokerError, DhanExecutionProvider
from app.providers.margin_provider import StressMarginProvider
from app.providers.mock_static import MockStaticProvider
from app.schemas.domain import BatchOrderRequest, LegQuoteSchema, OrderLegInstruction
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.risk_guard import RiskGuardService

EXPIRY = get_expiries("NIFTY", datetime.now(IST))[0].expiry_date
LOT = get_instrument_spec("NIFTY", EXPIRY).lot_size
CE = build_option_contract_id("NSE_FNO", "NIFTY", EXPIRY, 24400, "CE")
PE = build_option_contract_id("NSE_FNO", "NIFTY", EXPIRY, 24400, "PE")
SEC = {CE: "111", PE: "222"}


class FakeDhan:
    """Small stand-in for Dhan's order API that keeps an order book and positions."""

    def __init__(self) -> None:
        self.orders: dict[str, dict[str, Any]] = {}
        self.supers: list[dict[str, Any]] = []
        self.positions: list[dict[str, Any]] = []
        self.funds = 10_000_000
        self.calls: list[tuple[str, str]] = []
        self.posted: list[dict[str, Any]] = []
        self.fill: Callable[[dict[str, Any]], dict[str, Any]] = lambda body: {
            "orderStatus": "TRADED",
            "filledQty": body["quantity"],
            "averageTradedPrice": body["price"],
        }
        self.post_failure: Callable[[], httpx.Response] | None = None
        self.on_exit_all: Callable[[], None] = self.positions.clear

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v2")
        method = request.method
        self.calls.append((method, path))
        if path == "/fundlimit":
            return httpx.Response(200, json={"availabelBalance": self.funds})
        if path == "/positions":
            if method == "DELETE":
                self.on_exit_all()
                return httpx.Response(202)
            return httpx.Response(200, json=self.positions)
        if path == "/super/orders" and method == "GET":
            return httpx.Response(200, json=self.supers)
        if path.startswith("/super/orders/") and method == "DELETE":
            _, _, _, oid, leg = path.split("/")
            for item in self.supers:
                if item["orderId"] == oid:
                    for detail in item["legDetails"]:
                        if detail["legName"] == leg:
                            detail["orderStatus"] = "CANCELLED"
            return httpx.Response(202)
        if path == "/orders" and method == "GET":
            return httpx.Response(200, json=list(self.orders.values()))
        if path == "/orders" and method == "POST":
            body = json.loads(request.content)
            self.posted.append(body)
            oid = f"O{len(self.posted)}"
            self.orders[oid] = {**body, "orderId": oid, **self.fill(body)}
            if self.post_failure is not None:
                return self.post_failure()
            return httpx.Response(200, json={"orderId": oid, "orderStatus": "TRANSIT"})
        if path.startswith("/orders/external/"):
            corr = path.rsplit("/", 1)[-1]
            hit = next((o for o in self.orders.values() if o.get("correlationId") == corr), None)
            return httpx.Response(200, json=hit) if hit else httpx.Response(404, json={})
        if path.startswith("/orders/"):
            order = self.orders.get(path.rsplit("/", 1)[-1])
            if order is None:
                return httpx.Response(404, json={})
            if method == "DELETE":
                order["orderStatus"] = "CANCELLED"
            return httpx.Response(200, json=order)
        return httpx.Response(404, json={})

    def hold(self, contract: str, net: int, product: str = "MARGIN") -> None:
        self.positions.append(
            {
                "tradingSymbol": "NIFTY-TEST",
                "securityId": SEC[contract],
                "exchangeSegment": "NSE_FNO",
                "productType": product,
                "netQty": net,
            }
        )


class Desk:
    def __init__(self, dhan: FakeDhan, broker: DhanExecutionProvider, guard: RiskGuardService,
                 session: AsyncSession) -> None:
        self.dhan, self.broker, self.guard, self.session = dhan, broker, guard, session

    async def send(self, legs: list[OrderLegInstruction], action: str = "OPEN_LEGS",
                   key: uuid.UUID | None = None) -> Any:
        req = BatchOrderRequest(trading_mode="DHAN_LIVE", action=action, legs=legs)  # type: ignore[arg-type]
        return await self.broker.execute_orders(self.session, req, key or uuid.uuid4())


@pytest.fixture()
async def desk(tmp_path: Path) -> AsyncIterator[Desk]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    dhan = FakeDhan()
    tokens = DhanTokenManager()
    tokens.client_id, tokens.access_token = "1000000001", "test-token"
    scrip = DhanScripMaster(tmp_path / "scrip.csv")
    for cid, sec in SEC.items():
        scrip.contract_to_dhan[cid] = ("NSE_FNO", sec)
        scrip.dhan_to_contract[("NSE_FNO", sec)] = cid
    scrip.loaded_at = datetime.now(IST)
    market = MockStaticProvider(deterministic=True)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(dhan)) as client,
        async_sessionmaker(engine, expire_on_commit=False)() as session,
    ):
        guard = RiskGuardService(tokens, market, StressMarginProvider(), http_client=client)
        await guard.load_or_init(session)
        guard.active_execution_mode = "DHAN_LIVE"
        guard.exit_wait_s = guard.exit_poll_s = 0.02
        broker = DhanExecutionProvider(
            tokens, scrip, market, risk_guard=guard, http_client=client,
            poll_timeout_s=0.05, poll_interval_s=0.005,
        )
        yield Desk(dhan, broker, guard, session)
    await engine.dispose()


def leg(cid: str, side: str, lots: int = 1, **kw: Any) -> OrderLegInstruction:
    kw.setdefault("limit_price", Decimal("100.00"))
    return OrderLegInstruction(contract_id=cid, side=side, lots=lots, **kw)  # type: ignore[arg-type]


async def test_timeout_is_looked_up_and_never_resent(desk: Desk) -> None:
    def lost_answer() -> httpx.Response:
        raise httpx.ReadTimeout("no answer")

    desk.dhan.post_failure = lost_answer
    key = uuid.uuid4()
    res = await desk.send([leg(CE, "BUY")], key=key)
    assert res.fills[0].status == "TRADED"  # Dhan did receive it, found by correlation ID
    assert res.fills[0].filled_qty == LOT
    again = await desk.send([leg(CE, "BUY")], key=key)
    assert again.deduplicated is True
    assert len(desk.dhan.posted) == 1


async def test_unconfirmed_order_is_unknown_and_retry_does_not_send(desk: Desk) -> None:
    def server_error() -> httpx.Response:
        desk.dhan.orders.clear()  # Dhan has no record of it (yet)
        return httpx.Response(502)

    desk.dhan.post_failure = server_error
    key = uuid.uuid4()
    res = await desk.send([leg(CE, "BUY")], key=key)
    assert res.complete is False
    assert res.fills[0].status == "UNKNOWN"
    again = await desk.send([leg(CE, "BUY")], key=key)
    assert again.fills[0].status == "UNKNOWN"
    assert len(desk.dhan.posted) == 1


async def test_order_is_saved_before_it_is_sent(desk: Desk) -> None:
    seen: list[str] = []
    original = desk.broker._submit

    async def spy(*args: Any) -> Any:
        rows = (await desk.session.execute(select(LiveOrderModel))).scalars().all()
        seen.extend(r.status for r in rows)
        return await original(*args)

    desk.broker._submit = spy  # type: ignore[method-assign]
    await desk.send([leg(CE, "BUY")])
    assert seen == ["SUBMITTING"]


async def test_working_order_is_reported_pending_not_filled(desk: Desk) -> None:
    desk.dhan.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    res = await desk.send([leg(CE, "SELL")])
    assert res.fills[0].status == "PENDING"
    assert res.fills[0].filled_qty == 0
    assert res.complete is False
    # Later it fills; the background reconcile picks that up.
    desk.dhan.orders["O1"].update(orderStatus="TRADED", filledQty=LOT, averageTradedPrice=101.5)
    await desk.broker.reconcile_orders(desk.session, "LIVE")
    row = (await desk.session.execute(select(LiveOrderModel))).scalar_one()
    assert (row.status, row.filled_qty, row.fill_price) == ("TRADED", LOT, Decimal("101.50"))


async def test_unfilled_hedge_is_cancelled_and_sell_not_sent(desk: Desk) -> None:
    desk.dhan.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    res = await desk.send([leg(PE, "SELL"), leg(CE, "BUY")])
    assert [b["transactionType"] for b in desk.dhan.posted] == ["BUY"]
    assert ("DELETE", "/orders/O1") in desk.dhan.calls
    assert res.fills[0].status == "CANCELLED"
    assert "so nothing was sold. The price moved away." in res.message


async def test_exit_uses_the_real_position(desk: Desk) -> None:
    with pytest.raises(DhanBrokerError, match="no open position"):
        await desk.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    desk.dhan.hold(CE, -2 * LOT, product="INTRADAY")
    with pytest.raises(DhanBrokerError, match="Cannot exit"):
        await desk.send([leg(CE, "BUY", lots=3)], "PARTIAL_EXIT")
    with pytest.raises(DhanBrokerError, match="no open position"):
        await desk.send([leg(CE, "SELL")], "PARTIAL_EXIT")  # would add to the short
    assert desk.dhan.posted == []
    res = await desk.send(
        [leg(CE, "BUY", lots=2, entry_price=Decimal(150))], "SQUARE_OFF_ALL"
    )
    assert desk.dhan.posted[0]["productType"] == "INTRADAY"
    assert res.realized_pnl_delta == Decimal(50 * 2 * LOT)


async def test_second_exit_counts_the_one_still_pending(desk: Desk) -> None:
    desk.dhan.hold(CE, -LOT)
    desk.dhan.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    await desk.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    with pytest.raises(DhanBrokerError, match="already in pending exit"):
        await desk.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")


async def test_limits_and_kill_switch_do_not_block_a_real_exit(desk: Desk) -> None:
    desk.dhan.hold(CE, -LOT)
    desk.guard.max_daily_trades = 0
    desk.guard.daily_kill_switch_active = True
    res = await desk.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    assert res.complete is True


async def test_no_live_price_refuses_entries_and_exits_at_market(desk: Desk) -> None:
    with pytest.raises(DhanBrokerError, match="No live Dhan price"):
        await desk.send([leg(CE, "BUY", limit_price=None)])
    desk.dhan.hold(CE, LOT)
    desk.dhan.fill = lambda b: {
        "orderStatus": "TRADED", "filledQty": b["quantity"], "averageTradedPrice": 88.0
    }
    await desk.send([leg(CE, "SELL", limit_price=None)], "SQUARE_OFF_ALL")
    assert desk.dhan.posted[0]["orderType"] == "MARKET"


async def test_super_order_needs_both_sides_the_right_way_round(desk: Desk) -> None:
    with pytest.raises(DhanBrokerError, match="both a target and a stop"):
        await desk.send([leg(CE, "SELL", target_price=Decimal(50))])
    with pytest.raises(DhanBrokerError, match="wrong side"):
        await desk.send(
            [leg(CE, "SELL", target_price=Decimal(150), stop_loss_price=Decimal(50))]
        )
    assert desk.dhan.posted == []


async def test_exit_removes_leftover_super_order_legs(desk: Desk) -> None:
    desk.dhan.hold(CE, -LOT)
    desk.dhan.supers = [
        {
            "orderId": "S1", "orderStatus": "TRADED", "securityId": SEC[CE],
            "legDetails": [
                {"legName": "TARGET_LEG", "orderStatus": "PENDING"},
                {"legName": "STOP_LOSS_LEG", "orderStatus": "PENDING"},
            ],
        }
    ]
    await desk.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    post = desk.dhan.calls.index(("POST", "/orders"))
    assert desk.dhan.calls.index(("DELETE", "/super/orders/S1/TARGET_LEG")) < post
    assert desk.dhan.calls.index(("DELETE", "/super/orders/S1/STOP_LOSS_LEG")) < post


async def test_kill_switch_waits_and_does_not_double_the_exit(desk: Desk) -> None:
    desk.dhan.hold(CE, -LOT)

    def slow_exit() -> None:
        desk.dhan.orders["X"] = {
            "orderId": "X", "orderStatus": "PENDING", "transactionType": "BUY",
            "securityId": SEC[CE], "quantity": LOT, "filledQty": 0,
        }

    desk.dhan.on_exit_all = slow_exit
    res = await desk.guard.trigger_kill_switch(desk.session, "test")
    assert desk.dhan.posted == []  # the pending exit already covers the whole position
    assert res.flat is False
    assert res.remaining_positions
    assert desk.guard.exit_incomplete is True
    # The breaker loop keeps trying until Dhan says flat. An order that is closing it is left alone,
    # because it may be the user's own, sent from the Dhan app.
    desk.dhan.on_exit_all = desk.dhan.positions.clear
    retry = await desk.guard.retry_incomplete_exit(desk.session)
    assert retry is not None and retry.flat is False
    assert desk.dhan.orders["X"]["orderStatus"] == "PENDING" and desk.dhan.posted == []
    # But not for ever: at a price nobody pays, it would keep the position open.
    desk.guard._left_alone = {url: since - 61 for url, since in desk.guard._left_alone.items()}
    retry = await desk.guard.retry_incomplete_exit(desk.session)
    assert retry is not None and retry.flat is True
    assert desk.dhan.orders["X"]["orderStatus"] == "CANCELLED"
    assert desk.guard.exit_incomplete is False


async def test_a_restart_in_the_middle_of_an_emergency_exit_carries_on(desk: Desk) -> None:
    desk.dhan.hold(CE, LOT)
    seen: list[tuple[bool, bool]] = []

    def exit_all() -> None:
        desk.dhan.positions.clear()

    real = desk.guard._flatten

    async def flatten(*args: Any, **kwargs: Any) -> None:
        await asyncio.sleep(0.05)
        async with async_sessionmaker(desk.session.bind)() as other:
            row = await other.get(RiskConfigModel, "global")
            assert row is not None
            seen.append((row.daily_kill_switch_active, row.exit_incomplete))
        await real(*args, **kwargs)

    desk.dhan.on_exit_all = exit_all
    desk.guard._flatten = flatten  # type: ignore[method-assign]
    assert (await desk.guard.trigger_kill_switch(desk.session, "test")).flat is True
    assert seen == [(True, True)]
    row = await desk.session.get(RiskConfigModel, "global")
    assert row is not None and row.exit_incomplete is False


async def test_an_expired_contract_does_not_keep_the_emergency_exit_going(desk: Desk) -> None:
    desk.dhan.hold(CE, LOT)
    desk.dhan.positions[0]["drvExpiryDate"] = (datetime.now(IST).date() - timedelta(days=1)).isoformat()
    assert (await desk.guard.trigger_kill_switch(desk.session, "test")).flat is True


async def test_a_hanging_database_does_not_hold_up_the_emergency_exit(desk: Desk) -> None:
    desk.dhan.hold(CE, LOT)
    desk.dhan.on_exit_all = desk.dhan.positions.clear
    desk.guard.db_wait_s = 0.05

    async def hangs(*_: Any, **__: Any) -> Any:
        await asyncio.sleep(30)

    desk.session.execute = hangs  # type: ignore[method-assign,assignment]
    desk.session.get = hangs  # type: ignore[method-assign,assignment]
    async with asyncio.timeout(5):
        res = await desk.guard.trigger_kill_switch(desk.session, "test")
    assert res.flat is True and desk.dhan.positions == []


async def test_limits_that_were_never_read_are_not_written_over(desk: Desk) -> None:
    await desk.guard.load_or_init(desk.session)
    row = await desk.session.get(RiskConfigModel, "global")
    assert row is not None
    row.daily_max_loss_inr = 4321
    await desk.session.commit()
    fresh = RiskGuardService(desk.guard._tokens, desk.guard._market, desk.guard._margin)
    fresh.daily_kill_switch_active = True  # as after a start without a database
    state = await fresh.unlock_kill_switch(desk.session, "UNLOCK")
    assert (state.daily_max_loss_inr, state.daily_kill_switch_active) == (4321, False)


async def test_kill_switch_acts_on_live_from_paper_mode_after_restart(desk: Desk) -> None:
    await desk.send([leg(CE, "SELL")])
    desk.dhan.hold(CE, -LOT)
    desk.guard.active_execution_mode = "PAPER_LIVE"
    desk.guard.live_armed = False
    res = await desk.guard.trigger_kill_switch(desk.session, "test")
    assert res.environments == ["LIVE"]
    assert res.flat is True
    assert desk.dhan.positions == []


async def test_kill_switch_leaves_an_untouched_account_alone(desk: Desk) -> None:
    desk.guard.active_execution_mode = "PAPER_LIVE"
    desk.dhan.hold(CE, LOT)  # the owner's own trade, placed in Dhan's app
    res = await desk.guard.trigger_kill_switch(desk.session, "test")
    assert desk.dhan.calls == []
    assert res.environments == []
    assert "not touched" in res.errors[0]


async def test_kill_switch_works_without_a_database(desk: Desk) -> None:
    from sqlalchemy.exc import OperationalError

    desk.dhan.hold(CE, LOT)

    class DeadSession:
        async def _fail(self, *_: Any, **__: Any) -> Any:
            raise OperationalError("select", {}, Exception("db down"))

        execute = get = commit = rollback = _fail

    res = await desk.guard.trigger_kill_switch(DeadSession(), "test")  # type: ignore[arg-type]
    assert res.flat is True
    assert desk.dhan.positions == []
    assert any("could not be saved" in e for e in res.errors)


async def test_disconnect_blocks_new_live_orders_but_not_exits(desk: Desk) -> None:
    desk.broker._tokens.force_mock_override = True
    with pytest.raises(Exception, match="disconnected"):
        await desk.send([leg(CE, "BUY")])
    desk.dhan.hold(CE, LOT)
    assert (await desk.send([leg(CE, "SELL")], "SQUARE_OFF_ALL")).complete is True


async def test_kill_pressed_mid_basket_stops_the_rest(desk: Desk) -> None:
    original = desk.dhan.fill

    def press_kill(body: dict[str, Any]) -> dict[str, Any]:
        desk.guard.daily_kill_switch_active = True
        return original(body)

    desk.dhan.fill = press_kill
    res = await desk.send([leg(CE, "SELL"), leg(PE, "SELL")])
    assert len(desk.dhan.posted) == 1
    assert "not sent" in res.message


async def test_open_lot_cap_counts_positions_from_earlier_days(desk: Desk) -> None:
    desk.guard.max_open_lots = 5
    desk.dhan.hold(PE, -5 * LOT)
    with pytest.raises(Exception, match="limit of 5 open lots"):
        await desk.send([leg(CE, "SELL")])


def test_one_stale_passcode_does_not_lock_the_owner_out() -> None:
    from app.core.security import AuthRateLimiter

    limiter = AuthRateLimiter(max_failures=5)
    for _ in range(30):
        limiter.record_failure("ip", "old-passcode")
    assert limiter.is_blocked("ip") is False
    for guess in "abcd":
        limiter.record_failure("ip", guess)
    assert limiter.is_blocked("ip") is True


def test_request_urls_with_pin_are_not_logged() -> None:
    import logging

    from app.core.logging_config import configure_logging

    configure_logging()
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)


async def test_batch_status_follows_every_leg_without_sending_again(desk: Desk) -> None:
    desk.dhan.fill = lambda body: {"orderStatus": "PENDING", "filledQty": 0}
    key = uuid.uuid4()
    first = await desk.send(
        [
            OrderLegInstruction(contract_id=CE, side="BUY", lots=1, limit_price=Decimal("101.5")),
            OrderLegInstruction(contract_id=PE, side="BUY", lots=2, limit_price=Decimal("101.5")),
        ],
        key=key,
    )
    assert not first.complete
    sent = len(desk.dhan.posted)
    for order in desk.dhan.orders.values():
        order.update(orderStatus="TRADED", filledQty=order["quantity"], averageTradedPrice=101.5)

    now = await desk.broker.batch_status(desk.session, key)
    assert now is not None and now.complete
    assert {f.contract_id: f.filled_qty for f in now.fills} == {CE: LOT, PE: 2 * LOT}
    assert len(desk.dhan.posted) == sent
    assert await desk.broker.batch_status(desk.session, uuid.uuid4()) is None


@pytest.mark.parametrize("trouble", ["error", "hangs"])
async def test_an_exit_goes_out_without_prices(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    from app.providers import dhan_broker

    await desk.send([leg(CE, "SELL")])
    desk.dhan.hold(CE, -LOT)

    async def no_quotes(*_: Any, **__: Any) -> Any:
        if trouble == "hangs":
            await asyncio.sleep(30)
        raise TypeError("'NoneType' object is not iterable")  # Dhan answered {"data": null}

    monkeypatch.setattr(dhan_broker, "_EXIT_PRICE_WAIT_S", 0.05)
    monkeypatch.setattr(desk.broker._market, "get_contract_quotes", no_quotes)
    async with asyncio.timeout(5):
        await desk.send([leg(CE, "BUY", limit_price=None)], "SQUARE_OFF_ALL")
    assert (desk.dhan.posted[-1]["transactionType"], desk.dhan.posted[-1]["orderType"]) == ("BUY", "MARKET")


@pytest.mark.parametrize(("room", "side", "price"), [(None, "BUY", "100.10"), (2.0, "BUY", "102.00"), (2.0, "SELL", "97.00")])
def test_a_one_press_order_leaves_room_for_a_moving_price(room: float | None, side: str, price: str) -> None:
    quote = LegQuoteSchema(
        contract_id=CE, expiry=date(2026, 12, 1), option_type="CE", ltp=99.5, bid=99, ask=100, iv=12, delta=0, gamma=0,
        theta=0, vega=0, forward_price=24000, updated_at=datetime.now(UTC), is_live=True,
    )
    instr = OrderLegInstruction(contract_id=CE, side=side, lots=1, lot_size=LOT)  # type: ignore[arg-type]
    req = BatchOrderRequest(trading_mode="DHAN_LIVE", legs=[instr], limit_buffer_pct=room)
    got, _ = DhanExecutionProvider._price_leg(req, instr, "LIVE", {CE: quote}, "LIMIT", is_exit=False)
    assert got == Decimal(price)


def test_rupees_have_indian_commas() -> None:
    assert [indian(v) for v in (0, 999.6, 1999815, 49_41_899, -150000)] == ["0", "1,000", "19,99,815", "49,41,899", "-1,50,000"]
