"""Several Dhan accounts: the right order in the right account, and no account harms another."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import main as app_main
from app.api.deps import (
    get_account_hub,
    get_dhan_broker,
    get_execution_provider,
    get_notifier,
    get_risk_guard,
)
from app.core.calendar import IST
from app.db.base import Base
from app.db.models import BrokerCredentialModel, LiveOrderModel, VirtualOrderModel
from app.db.session import get_db_session
from app.providers.dhan_broker import (
    CompositeExecutionProvider,
    DhanBrokerError,
    DhanExecutionProvider,
)
from app.providers.margin_provider import StressMarginProvider
from app.providers.mock_static import MockStaticProvider
from app.providers.virtual_broker import VirtualSimulatorBroker
from app.schemas.domain import (
    BatchOrderRequest,
    BrokerAccountCreate,
    BrokerAccountUpdate,
    ExecutionResultSchema,
)
from app.services import dhan_auth
from app.services.accounts import ALL_STOPPED, Account, AccountError, AccountHub
from app.services.dhan_auth import DhanAuthError, DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.risk_guard import RiskGuardService, RiskLimitError
from app.services.trade_book import TradeBook
from tests.test_live_order_safety import CE, LOT, PE, SEC, FakeDhan, leg

DAD, MUM, RAVI = "1000000001", "1000000002", "1000000003"


class Book(FakeDhan):
    """One client's Dhan account. Fills move its positions, like the real thing."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        before = len(self.posted)
        response = super().__call__(request)
        if len(self.posted) > before:
            order = self.orders[f"O{len(self.posted)}"]
            self.move(order["securityId"], order["transactionType"], int(order.get("filledQty") or 0))
        return response

    def move(self, security_id: str, side: str, quantity: int) -> None:
        contract = next(c for c, s in SEC.items() if s == security_id)
        held = next((p for p in self.positions if p["securityId"] == security_id), None)
        if held is None:
            self.hold(contract, 0)
            held = self.positions[-1]
        held["netQty"] += quantity if side == "BUY" else -quantity
        if held["netQty"] == 0:
            self.positions.remove(held)

    def net(self, contract: str) -> int:
        return sum(p["netQty"] for p in self.positions if p["securityId"] == SEC[contract])


class Exchange:
    """Every client's account behind one address, told apart by the login, as at Dhan."""

    def __init__(self) -> None:
        self.books = {c: Book() for c in (DAD, MUM, RAVI)}
        self.dead: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        client = request.headers["client-id"]
        assert request.headers["access-token"] == f"token-{client}", "wrong login for this account"
        if b"dhanClientId" in request.content:
            assert client.encode() in request.content, "order names another client"
        if client in self.dead:
            return httpx.Response(401, json={})
        if request.url.path.endswith("/profile"):
            return httpx.Response(200, json={"dhanClientId": client, "dhanClientName": client})
        return self.books[client](request)


class Family:
    def __init__(self, exchange: Exchange, hub: AccountHub, main: CompositeExecutionProvider,
                 guard: RiskGuardService, sessions: async_sessionmaker[AsyncSession], client: httpx.AsyncClient,
                 broker: DhanExecutionProvider) -> None:
        self.exchange, self.hub, self.main, self.guard = exchange, hub, main, guard
        self.sessions, self.client, self.broker = sessions, client, broker
        self.dad, self.mum, self.ravi = (exchange.books[c] for c in (DAD, MUM, RAVI))

    async def add(self, name: str, client_id: str | None, size: str = "1", live: bool = True) -> Account:
        async with self.sessions() as session:
            account = await self.hub.add(session, BrokerAccountCreate(name=name, lot_multiplier=Decimal(size)))
            if client_id:
                await account.tokens.validate_and_save_token(
                    session, client_id, f"token-{client_id}", http_client=self.client
                )
                if live:
                    await self.hub.update(session, account, BrokerAccountUpdate(live_orders=True, confirmed=True))
        account.broker._poll_timeout_s, account.broker._poll_interval_s = 0.05, 0.005
        account.guard.exit_wait_s = account.guard.exit_poll_s = 0.02
        return account

    async def send(self, legs: list[Any], action: str = "OPEN_LEGS", mode: str = "DHAN_LIVE",
                   to: list[Account] | None = None, key: uuid.UUID | None = None) -> ExecutionResultSchema:
        chosen = list(self.hub.accounts.values()) if to is None else to
        req = BatchOrderRequest(
            trading_mode=mode, action=action, legs=legs, account_ids=[a.id for a in chosen],  # type: ignore[arg-type]
        )
        async with self.sessions() as session:
            return await self.hub.execute(session, req, key or uuid.uuid4(), self.main)


@pytest.fixture()
async def family(tmp_path: Path) -> AsyncIterator[Family]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/a.db", poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    exchange = Exchange()
    tokens = DhanTokenManager()
    tokens.client_id, tokens.access_token = DAD, f"token-{DAD}"
    scrip = DhanScripMaster(tmp_path / "scrip.csv")
    for cid, sec in SEC.items():
        scrip.contract_to_dhan[cid] = ("NSE_FNO", sec)
        scrip.dhan_to_contract["NSE_FNO", sec] = cid
    scrip.loaded_at = datetime.now(IST)
    market, margin = MockStaticProvider(deterministic=True), StressMarginProvider()
    async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as client:
        guard = RiskGuardService(tokens, market, margin, http_client=client)
        async with sessions() as session:
            await guard.load_or_init(session)
        guard.active_execution_mode = "DHAN_LIVE"
        guard.exit_wait_s = guard.exit_poll_s = 0.02
        broker = DhanExecutionProvider(
            tokens, scrip, market, risk_guard=guard, http_client=client, poll_timeout_s=0.05, poll_interval_s=0.005
        )
        hub = AccountHub(sessions, tokens, guard, scrip, market, margin, broker, http_client=client)
        hub.settle_s = hub.confirm_s = 0
        main = CompositeExecutionProvider(VirtualSimulatorBroker(market), broker, guard)
        yield Family(exchange, hub, main, guard, sessions, client, broker)
    await engine.dispose()


def _by_name(result: Any) -> dict[str, tuple[str, int]]:
    return {a.name: (a.status, a.lots) for a in result.accounts}


# --- New trades ----------------------------------------------------------------------------------


async def test_each_account_gets_its_own_size_under_its_own_login(family: Family) -> None:
    await family.add("Mum", MUM)
    await family.add("Ravi", RAVI, size="2.5")
    res = await family.send([leg(CE, "SELL", 2), leg(PE, "BUY", 2)])
    assert _by_name(res) == {"Mum": ("DONE", 4), "Ravi": ("DONE", 10)}
    assert (family.dad.net(CE), family.mum.net(CE), family.ravi.net(CE)) == (-2 * LOT, -2 * LOT, -5 * LOT)
    assert [b["transactionType"] for b in family.ravi.posted] == ["BUY", "SELL"]  # the hedge first


async def test_only_the_named_accounts_get_a_new_trade(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    await family.add("Ravi", RAVI)
    await family.send([leg(CE, "SELL")], to=[mum])
    await family.send([leg(CE, "SELL")], to=[])
    assert (len(family.dad.posted), len(family.mum.posted), len(family.ravi.posted)) == (2, 1, 0)


async def test_nothing_real_is_sent_until_real_orders_are_switched_on(family: Family) -> None:
    mum = await family.add("Mum", MUM, live=False)
    res = await family.send([leg(CE, "SELL")])
    assert res.accounts[0].status == "SKIPPED" and "switched off" in res.accounts[0].message
    assert family.mum.posted == []
    async with family.sessions() as session:
        with pytest.raises(AccountError, match="Confirm"):
            await family.hub.update(session, mum, BrokerAccountUpdate(live_orders=True))
        other = await family.hub.add(session, BrokerAccountCreate(name="Ravi"))
        with pytest.raises(AccountError, match="Connect Ravi"):
            await family.hub.update(session, other, BrokerAccountUpdate(live_orders=True, confirmed=True))


async def test_a_size_that_does_not_fit_is_left_out_whole(family: Family) -> None:
    await family.add("Mum", MUM, size="0.5")
    res = await family.send([leg(CE, "SELL", 2), leg(PE, "BUY", 1)])
    assert res.accounts[0].status == "SKIPPED" and "whole number" in res.accounts[0].message
    assert family.mum.posted == []
    assert _by_name(await family.send([leg(CE, "SELL", 2)])) == {"Mum": ("DONE", 1)}


async def test_failed_main_order_is_not_copied(family: Family) -> None:
    await family.add("Mum", MUM)
    family.dad.fill = lambda b: {"orderStatus": "REJECTED", "omsErrorDescription": "no margin"}
    res = await family.send([leg(CE, "SELL")])
    assert res.accounts[0].status == "PROBLEM" and "did not go through" in res.accounts[0].message
    with pytest.raises(RiskLimitError):
        await family.send([leg(CE, "SELL", lot_size=1)])
    assert family.mum.posted == []


async def test_one_account_failing_leaves_the_others_alone(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    await family.add("Ravi", RAVI)
    family.exchange.dead.add(MUM)
    res = await family.send([leg(CE, "SELL")])
    assert _by_name(res) == {"Mum": ("PROBLEM", 0), "Ravi": ("DONE", 1)}
    assert res.complete is True and family.dad.net(CE) == family.ravi.net(CE) == -LOT
    assert mum.tokens.token_expired is True and family.broker._tokens.token_expired is False


async def test_same_request_twice_sends_once_everywhere(family: Family) -> None:
    await family.add("Mum", MUM)
    key = uuid.uuid4()
    first = await family.send([leg(CE, "SELL")], key=key)
    again = await family.send([leg(CE, "SELL")], key=key)
    family.hub._recent.clear()  # the server restarted
    assert first.accounts[0].status == again.accounts[0].status == "DONE"
    assert (await family.hub.report(key))[0].status == "DONE"
    assert len(family.dad.posted) == len(family.mum.posted) == 1


async def test_retry_after_a_crash_does_not_copy_late(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    key = uuid.uuid4()
    await family.send([leg(CE, "SELL")], to=[], key=key)
    res = await family.send([leg(CE, "SELL")], to=[mum], key=key)
    assert res.deduplicated is True and res.accounts == [] and family.mum.posted == []


async def test_own_limits_apply_per_account(family: Family) -> None:
    mum = await family.add("Mum", MUM, size="3")
    async with family.sessions() as session:
        await family.hub.update(session, mum, BrokerAccountUpdate(max_lots_per_order=2, max_open_lots=5))
    res = await family.send([leg(CE, "SELL")])
    assert res.accounts[0].status == "PROBLEM" and "your limit of" in res.accounts[0].message
    assert family.dad.net(CE) == -LOT and family.mum.posted == []


# --- Exits ---------------------------------------------------------------------------------------


async def test_partial_and_full_exits_keep_the_same_share(family: Family) -> None:
    await family.add("Mum", MUM, size="0.5")
    ravi = await family.add("Ravi", RAVI, size="2")
    await family.send([leg(CE, "SELL", 2)])
    async with family.sessions() as session:  # a later change of size must not leave a rest behind
        await family.hub.update(session, ravi, BrokerAccountUpdate(lot_multiplier=Decimal(1), copy_trades=False))
    await family.send([leg(CE, "BUY", 1)], "PARTIAL_EXIT", to=[])
    assert (family.dad.net(CE), family.mum.net(CE), family.ravi.net(CE)) == (-LOT, 0, -2 * LOT)
    res = await family.send([leg(CE, "BUY", 1)], "SQUARE_OFF_ALL", to=[])
    assert (family.dad.net(CE), family.mum.net(CE), family.ravi.net(CE)) == (0, 0, 0)
    assert _by_name(res) == {"Ravi": ("DONE", 2)}  # Mum's was closed already


async def test_exit_reaches_the_others_when_the_main_exit_fails(family: Family) -> None:
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL")])
    family.dad.positions.clear()  # closed in the Dhan app
    with pytest.raises(DhanBrokerError, match="no open position.*Mum done"):
        await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    assert family.mum.net(CE) == 0


async def test_exit_leaves_the_owners_own_trades_alone(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    family.mum.hold(CE, -4 * LOT)
    family.mum.hold(PE, 3 * LOT)
    assert (await family.send([leg(PE, "BUY")], to=[])).accounts == []
    await family.send([leg(CE, "SELL")])
    await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    assert (family.mum.net(CE), family.mum.net(PE)) == (-4 * LOT, 3 * LOT)
    with pytest.raises(AccountError, match="no copied trades"):
        await family.hub.close_copied(mum, live=True)


async def test_exit_closes_only_what_is_left_at_dhan(family: Family) -> None:
    mum = await family.add("Mum", MUM, size="3")
    await family.send([leg(CE, "SELL")])
    family.mum.move(SEC[CE], "BUY", 2 * LOT)  # Mum closed two of her three lots herself
    assert (await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")).accounts[0].lots == 1
    assert family.mum.net(CE) == 0
    async with family.sessions() as session:
        await family.hub.remove(session, mum)  # nothing is open, so she can be removed


async def test_exit_cancels_an_entry_that_never_filled(family: Family) -> None:
    await family.add("Mum", MUM)
    family.mum.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    res = await family.send([leg(CE, "SELL")])
    assert res.accounts[0].status == "WAITING"
    res = await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    assert res.accounts[0].status == "DONE" and "cancelled" in res.accounts[0].message
    assert family.mum.orders["O1"]["orderStatus"] == "CANCELLED" and len(family.mum.posted) == 1


async def test_a_waiting_copy_is_updated_when_it_fills(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    family.mum.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    await family.send([leg(CE, "SELL")])
    assert family.hub.describe(mum).last_copy.status == "WAITING"  # type: ignore[union-attr]
    family.mum.orders["O1"].update(orderStatus="TRADED", filledQty=LOT, averageTradedPrice=100)
    await family.hub.refresh_waiting()
    assert (mum.last.status, mum.last.lots) == ("DONE", 1)  # type: ignore[union-attr]


async def test_exit_works_with_real_orders_switched_off_and_after_a_stop(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL")])
    async with family.sessions() as session:
        await family.hub.update(session, mum, BrokerAccountUpdate(live_orders=False, copy_trades=False))
    mum.guard.daily_kill_switch_active = True
    await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    assert family.mum.net(CE) == 0


async def test_exit_with_a_dead_token_says_so_loudly(family: Family) -> None:
    told: list[str] = []
    family.hub._tell = lambda kind, message, key: told.append(message)
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL")])
    family.exchange.dead.add(MUM)
    res = await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    assert res.complete is True and res.accounts[0].status == "PROBLEM"
    assert family.dad.net(CE) == 0 and len(told) == 1 and "Mum" in told[0] and "expired" in told[0]


async def test_cancel_and_change_reach_the_copies(family: Family) -> None:
    await family.add("Mum", MUM, size="2")
    for book in (family.dad, family.mum):
        book.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    await family.send([leg(CE, "SELL", 2)])
    changed: list[tuple[str, Decimal, int | None]] = []
    mum = next(iter(family.hub.accounts.values()))

    async def modify(env: str, order_id: str, price: Decimal, quantity: int | None = None) -> None:
        changed.append((order_id, price, quantity))

    mum.broker.modify_order = modify  # type: ignore[method-assign,assignment]
    async with family.sessions() as session:
        await family.hub.follow(session, "O1", Decimal(90), LOT)
        assert changed == [("O1", Decimal(90), 2 * LOT)]
        done = await family.hub.follow(session, "O1", None, None)
        assert [d.status for d in done] == ["DONE"]
        assert family.mum.orders["O1"]["orderStatus"] == "CANCELLED"
        assert await family.hub.follow(session, "O1", None, None) == []


# --- Stops and loss limits -----------------------------------------------------------------------


async def test_stopping_the_main_account_stops_everyone(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    ravi = await family.add("Ravi", RAVI)
    await family.send([leg(CE, "SELL")], to=[mum])
    family.ravi.hold(PE, LOT)  # his own trade; nothing was ever copied to him
    async with family.sessions() as session:
        assert (await family.guard.trigger_kill_switch(session, "loss limit")).flat
        assert {a.name: a.status for a in await family.hub.stopped()} == {"Mum": "DONE", "Ravi": "DONE"}
        assert family.dad.positions == family.mum.positions == []
        assert family.ravi.net(PE) == LOT
        assert mum.guard.daily_kill_switch_active and ravi.guard.daily_kill_switch_active
        assert (mum.guard.kill_switch_reason or "").startswith(ALL_STOPPED)
        await family.guard.unlock_kill_switch(session, "UNLOCK")
        await family.hub.unlock_all(session)
    assert not mum.guard.daily_kill_switch_active and not ravi.guard.daily_kill_switch_active


async def test_stopping_one_account_leaves_the_rest_trading(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    await family.add("Ravi", RAVI)
    await family.send([leg(CE, "SELL")])
    async with family.sessions() as session:
        await mum.guard.evaluate_mtm_and_enforce(session, -10_000_000, env="LIVE")
    assert family.mum.positions == [] and family.dad.net(CE) == family.ravi.net(CE) == -LOT
    res = await family.send([leg(CE, "SELL")])
    assert _by_name(res) == {"Mum": ("PROBLEM", 0), "Ravi": ("DONE", 1)}
    async with family.sessions() as session:
        await family.guard.trigger_kill_switch(session, "x")
        await family.hub.stopped()
        await family.hub.unlock_all(session)
    assert mum.guard.daily_kill_switch_active is True  # stopped for its own reason, so it stays stopped


async def test_stop_during_a_trade_blocks_the_copy(family: Family) -> None:
    await family.add("Mum", MUM)
    original = family.main.execute_orders

    async def stopped_right_after(*args: Any) -> Any:
        res = await original(*args)
        family.hub._stop_all("pressed")
        return res

    family.main.execute_orders = stopped_right_after  # type: ignore[method-assign]
    res = await family.send([leg(CE, "SELL")])
    assert res.accounts[0].status == "PROBLEM" and family.mum.posted == []
    await family.hub.stopped()


async def test_every_account_is_watched_and_survives_a_restart(family: Family) -> None:
    mum = await family.add("Mum", MUM, size="1.5")
    await family.send([leg(CE, "SELL", 2)])
    async with family.sessions() as session:
        await mum.guard.trigger_kill_switch(session, "her own limit")
    watched: list[str | None] = []

    async def watch(guard: Any, broker: Any, tokens: Any) -> None:
        watched.append(tokens.client_id)

    again = AccountHub(
        family.sessions, DhanTokenManager(), family.guard, family.broker._scrip, family.broker._market,
        StressMarginProvider(), family.broker,
    )
    await again.load()
    again.start(watch)  # type: ignore[arg-type]
    await asyncio.sleep(0)
    await again.close()
    loaded = again.get(mum.id)
    assert watched == [MUM]
    assert (loaded.multiplier, loaded.live_orders, loaded.tokens.access_token) == (Decimal("1.5"), True, f"token-{MUM}")
    assert loaded.guard.daily_kill_switch_active and loaded.guard.live_armed


# --- Records stay apart --------------------------------------------------------------------------


async def test_one_accounts_orders_never_count_for_another(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    family.mum.fill = lambda b: {"orderStatus": "PENDING", "filledQty": 0}
    await family.send([leg(CE, "SELL")])
    async with family.sessions() as session:
        assert await family.guard.count_trades_today(session) == await mum.guard.count_trades_today(session) == 1
        assert await family.broker.has_unsettled_orders(session, "LIVE") is False
        assert await mum.broker.has_unsettled_orders(session, "LIVE") is True
        await family.broker.reconcile_orders(session, "LIVE")
        rows = (await session.scalars(select(LiveOrderModel))).all()
        assert {r.account_id: r.status for r in rows} == {None: "TRADED", mum.id: "PENDING"}


async def test_paper_trades_are_copied_valued_and_kept_out_of_the_main_journal(family: Family) -> None:
    mum = await family.add("Mum", None, size="2")  # paper needs no Dhan login
    family.guard.active_execution_mode = "PAPER_LIVE"
    res = await family.send([leg(CE, "SELL", limit_price=None)], mode="PAPER_LIVE")
    assert _by_name(res) == {"Mum": ("DONE", 2)}
    shown = await family.hub.positions(mum, live=False)
    assert shown.positions[0].lots == -2 and shown.open_pnl is not None
    async with family.sessions() as session:
        fills = await TradeBook._paper_fills(session)
        assert [f.quantity for f in fills] == [LOT]
    done = await family.hub.close_copied(mum, live=False)
    assert (done.status, done.lots) == ("DONE", 2)
    shown = await family.hub.positions(mum, live=False)
    assert shown.positions == [] and shown.open_pnl == 0 and shown.booked_today != 0
    assert all(not b.posted for b in family.exchange.books.values())  # paper never reaches Dhan


async def test_replay_and_sandbox_are_not_copied(family: Family) -> None:
    await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL")], mode="SIMULATOR")
    async with family.sessions() as session:
        rows = (await session.scalars(select(VirtualOrderModel))).all()
    assert [r.account_id for r in rows] == [None]


# --- Logins --------------------------------------------------------------------------------------


async def test_a_login_can_only_be_used_once_and_never_changes_owner(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    ravi = await family.add("Ravi", None)
    async with family.sessions() as session:
        for account, client, why in ((ravi, DAD, "main account"), (ravi, MUM, "already added as Mum"),
                                     (mum, RAVI, "different Dhan account")):
            with pytest.raises(DhanAuthError, match=why):
                await account.tokens.validate_and_save_token(session, client, f"token-{client}", family.client)
        with pytest.raises(DhanAuthError, match="already added as Mum"):
            await family.broker._tokens.validate_and_save_token(session, MUM, f"token-{MUM}", family.client)
        saved = (await session.scalars(select(BrokerCredentialModel))).all()
    assert [(s.broker, s.client_id) for s in saved] == [(f"DHAN:{mum.id}", MUM)]


async def test_the_main_login_stays_while_its_real_trades_are_open(family: Family) -> None:
    """Under another login the loss limit and the exits would look at the wrong account."""
    async with family.sessions() as session:
        await family.send([leg(CE, "SELL")])
        await family.hub.note_main_holdings(session)
        with pytest.raises(DhanAuthError, match="still open"):
            await family.broker._tokens.validate_and_save_token(session, MUM, f"token-{MUM}", family.client)
        await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
        await family.hub.note_main_holdings(session)
        await family.broker._tokens.validate_and_save_token(session, MUM, f"token-{MUM}", family.client)


async def test_removing_an_account_needs_its_real_trades_closed(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    await family.send([leg(CE, "SELL")])
    async with family.sessions() as session:
        with pytest.raises(AccountError, match="still has real trades"):
            await family.hub.remove(session, mum)
        await family.hub.close_copied(mum, live=True)
        await family.hub.remove(session, mum)
        assert (await session.scalars(select(BrokerCredentialModel))).all() == []
    assert family.hub.accounts == {}


def test_account_api(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _db() -> AsyncIterator[AsyncSession]:
        async with family.sessions() as session:
            yield session

    class Quiet:
        def notify(self, *_: Any, **__: Any) -> None: ...

    monkeypatch.setattr(dhan_auth, "create_dhan_httpx_client",
                        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(family.exchange)))
    app = app_main.app
    app.dependency_overrides = {
        get_db_session: _db, get_account_hub: lambda: family.hub, get_execution_provider: lambda: family.main,
        get_risk_guard: lambda: family.guard, get_dhan_broker: lambda: family.broker, get_notifier: Quiet,
    }
    family.guard.active_execution_mode = "PAPER_LIVE"
    try:
        with TestClient(app) as http:
            made = http.post("/api/v1/accounts", json={"name": "Mum", "lot_multiplier": 2}).json()
            base = f"/api/v1/accounts/{made['id']}"
            assert (made["live_orders"], made["copy_trades"], made["dhan"]["connected"]) == (False, True, False)
            assert http.post("/api/v1/accounts", json={"name": "mum"}).status_code == 400
            assert http.post("/api/v1/accounts", json={"name": "X", "lot_multiplier": 0}).status_code == 422
            linked = http.post(f"{base}/token", json={"client_id": MUM, "access_token": f"token-{MUM}"})
            assert linked.json()["dhan"]["connected"] is True and f"token-{MUM}" not in linked.text
            assert http.patch(base, json={"live_orders": True}).status_code == 400
            assert http.patch(base, json={"live_orders": True, "confirmed": True}).json()["live_orders"] is True

            key = str(uuid.uuid4())
            order = {
                "trading_mode": "PAPER_LIVE", "account_ids": [made["id"]],
                "legs": [{"contract_id": CE, "side": "SELL", "lots": 1, "lot_size": LOT}],
            }
            sent = http.post("/api/v1/orders/execute", json=order, headers={"X-Idempotency-Key": key})
            assert sent.json()["accounts"][0]["lots"] == 2
            assert http.get(f"/api/v1/orders/batch/{key}").json()["accounts"][0]["status"] == "DONE"
            assert {o["account_name"] for o in http.get("/api/v1/orders").json()} == {None, "Mum"}
            assert len(http.get(f"{base}/positions?live=false").json()["positions"]) == 1
            assert http.post(f"{base}/close?live=false").json()["status"] == "DONE"
            assert http.post(f"{base}/close?live=false").status_code == 400

            stopped = http.post("/api/v1/risk/kill-switch", json={"reason": "test"}).json()
            assert [a["name"] for a in stopped["accounts"]] == ["Mum"]
            assert http.get("/api/v1/accounts").json()[0]["stopped"] is True
            http.post("/api/v1/risk/unlock", json={"confirmation_text": "UNLOCK"})
            assert http.get("/api/v1/accounts").json()[0]["stopped"] is False
            assert http.post(f"{base}/stop").json()["status"] == "DONE"
            assert http.post(f"{base}/unlock", json={"confirmation_text": "no"}).status_code == 422
            assert http.post(f"{base}/unlock", json={"confirmation_text": "UNLOCK"}).json()["stopped"] is False
            assert http.delete(base).status_code == 204
            assert http.get(f"{base}/positions?live=false").status_code == 404
    finally:
        app.dependency_overrides = {}


async def test_a_fill_without_a_price_is_never_given_a_result(family: Family) -> None:
    mum = await family.add("Mum", MUM)
    family.mum.fill = lambda b: {"orderStatus": "TRADED", "filledQty": b["quantity"]}
    await family.send([leg(CE, "SELL")])
    shown = await family.hub.positions(mum, live=True)
    assert (shown.positions[0].average_price, shown.positions[0].pnl, shown.open_pnl) == (None, None, None)
    await family.send([leg(CE, "BUY")], "SQUARE_OFF_ALL")
    shown = await family.hub.positions(mum, live=True)
    assert shown.positions == [] and shown.booked_today == 0 and "not complete" in (shown.note or "")
