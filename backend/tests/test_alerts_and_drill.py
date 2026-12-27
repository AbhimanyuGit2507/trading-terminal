"""Dhan's trade history, rules on live orders, approvals, alerts and the crash drill."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import main
from app.api.deps import get_eod_history, get_notifier, get_trade_book
from app.core.calendar import IST
from app.db.base import Base
from app.db.models import (
    AlertModel,
    ApprovalModel,
    BrokerTradeModel,
    LiveOrderModel,
    PriceAlertModel,
)
from app.db.session import get_db_session
from app.main import app
from app.providers.dhan_broker import DhanBrokerError
from app.quant.payoff import PayoffLeg
from app.schemas.domain import (
    BatchOrderRequest,
    BrokerOrderRecordSchema,
    DisciplineRules,
    KillSwitchTriggerResponse,
)
from app.services.approvals import Approvals
from app.services.crash_drill import run_crash_drill
from app.services.discipline import NewTrade, Waiting, broken_rules
from app.services.discipline_guard import DisciplineError, DisciplineGuard, load_rules, save_rules
from app.services.eod_history import EodHistoryService
from app.services.fill_quality import fill_quality
from app.services.notifier import (
    Notifier,
    Telegram,
    TelegramConfig,
    _Event,
    load_config,
    save_config,
)
from app.services.risk_guard import KillSwitchEngagedError
from app.services.trade_book import TradeBook, UnreadableTradeError, parse_trade
from app.services.trades import Fill, build_trades
from app.services.watcher import Watcher, day_summary
from tests.test_live_order_safety import CE, EXPIRY, LOT, PE, Desk, desk, leg  # noqa: F401

TOKEN = "123456:" + "A" * 35
TODAY = datetime.now(IST).date()


def _record(order: str, side: str, price: float, at: datetime, qty: int = LOT, **more: Any) -> dict[str, Any]:
    return {
        "orderId": order,
        "exchangeTradeId": f"T{order}",
        "transactionType": side,
        "exchangeSegment": "NSE_FNO",
        "customSymbol": "NIFTY 24400 CALL",
        "tradedQuantity": qty,
        "tradedPrice": price,
        "exchangeTime": at.strftime("%Y-%m-%d %H:%M:%S"),
        "drvExpiryDate": EXPIRY.isoformat(),
        "drvOptionType": "CALL",
        "drvStrikePrice": 24400.0,
        **more,
    }


class FakeBroker:
    def __init__(self) -> None:
        self.today: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []
        self.asked: list[tuple[date, date, int]] = []
        self.orders: list[BrokerOrderRecordSchema] = []

    def contract_of(self, segment: str, security_id: str) -> str | None:
        return CE if security_id == "42" else None

    async def fetch_orders(self, env: str) -> list[BrokerOrderRecordSchema]:
        return self.orders

    async def fetch_trades_today(self) -> list[dict[str, Any]]:
        return self.today

    async def fetch_trade_history(self, first: date, last: date, page: int) -> list[dict[str, Any]]:
        self.asked.append((first, last, page))
        rows = [r for r in self.history if first.isoformat() <= r["exchangeTime"][:10] <= last.isoformat()]
        return rows[page * 2 : page * 2 + 2]


class FakeTelegram:
    """Answers like Telegram's Bot API and keeps what was sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []
        self.down = False
        self.blocked: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no route")
        method, body = request.url.path.rsplit("/", 1)[-1], json.loads(request.content or b"{}")
        if TOKEN not in request.url.path:
            return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "dad_bot"}})
        if method == "getUpdates":
            found = [u for u in self.updates if u["update_id"] >= body.get("offset", 0)]
            return httpx.Response(200, json={"ok": True, "result": found})
        if method == "sendMessage":
            if str(body["chat_id"]) in self.blocked:
                return httpx.Response(403, json={"ok": False, "description": "bot was blocked by the user"})
            self.sent.append(body)
        return httpx.Response(200, json={"ok": True, "result": {}})

    def press(self, data: str, chat_id: int) -> None:
        self.updates.append(
            {"update_id": len(self.updates) + 1, "callback_query": {"id": "q", "from": {"id": chat_id}, "data": data}}
        )


@pytest.fixture
async def sessions(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/a.db", poolclass=NullPool)
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(db, expire_on_commit=False)
    await db.dispose()


@pytest.fixture
def phone() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def notifier(sessions: async_sessionmaker[AsyncSession], phone: FakeTelegram) -> Notifier:
    client = httpx.AsyncClient(transport=httpx.MockTransport(phone))
    return Notifier(sessions, Telegram(client))


# ------------------------------------------------------------- Dhan's history


def test_dhan_trade_records_are_understood() -> None:
    at = datetime(2026, 12, 21, 10, 5, tzinfo=IST)
    trade = parse_trade(_record("1", "BUY", 101.5, at, stt=1.5, brokerageCharges=20))
    assert trade is not None and trade.contract_id == CE and trade.charges == Decimal("21.5")
    assert trade.traded_at == at and trade.traded_on == date(2026, 12, 21)
    assert parse_trade(_record("1", "BUY", 1, at)).charges is None  # type: ignore[union-attr]
    for wrong in (
        {"exchangeSegment": "NSE_EQ"},
        {"customSymbol": "RELIANCE 3000 CALL"},
        {"customSymbol": "NIFTYNXT50 60000 CALL"},
        {"tradedQuantity": 0},
    ):
        assert parse_trade(_record("1", "BUY", 1, at, **wrong)) is None
    for unclear in ({"drvExpiryDate": "NA"}, {"drvOptionType": None}, {"customSymbol": "", "drvExpiryDate": None}):
        with pytest.raises(UnreadableTradeError):
            parse_trade(_record("1", "BUY", 1, at, **unclear))
        named = parse_trade(_record("1", "BUY", 1, at, securityId="42", **unclear), FakeBroker().contract_of)
        assert named is not None and named.contract_id == CE


async def test_sync_reads_every_page_once_and_keeps_charges(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    broker = FakeBroker()
    book = TradeBook(broker, tmp_path)  # type: ignore[arg-type]
    day = datetime.combine(TODAY - timedelta(days=2), time(10), IST)
    broker.history = [
        _record(str(i), "BUY" if i % 2 else "SELL", 100, day + timedelta(minutes=i), stt=1.0) for i in range(5)
    ] + [_record("x", "BUY", 1, day, exchangeSegment="NSE_EQ")]
    broker.today = [_record("t", "BUY", 90, datetime.combine(TODAY, time(0, 1), IST))]
    async with sessions() as session:
        first = await book.sync(session)
        assert len(first.new) == 6 and first.ignored == 1
        asked = len(broker.asked)
        again = await book.sync(session)
        assert again.new == [] and again.ignored == 1
        assert len(broker.asked) == asked  # the past is only read once a day
        await book.sync(session, days=200)
        assert min(a[0] for a in broker.asked) == TODAY - timedelta(days=200)
        rows = (await session.scalars(select(BrokerTradeModel))).all()
        assert len(rows) == 6 and (await book.state(session)).synced_from == TODAY - timedelta(days=200)


# ------------------------------------------------------------ rules and orders


async def _with_rules(d: Desk, tmp_path: Path, telegram: FakeTelegram, **rules: Any) -> FakeBroker:
    broker = FakeBroker()
    sessions = async_sessionmaker(d.session.bind, expire_on_commit=False)
    notifier = Notifier(sessions, Telegram(httpx.AsyncClient(transport=httpx.MockTransport(telegram))))
    d.guard.discipline = DisciplineGuard(TradeBook(broker, tmp_path), Approvals(notifier))  # type: ignore[arg-type]
    await save_rules(d.session, DisciplineRules(enabled=True, **rules))
    return broker


async def test_rules_stop_a_live_entry_but_never_an_exit(
    desk: Desk, tmp_path: Path, phone: FakeTelegram  # noqa: F811
) -> None:
    broker = await _with_rules(desk, tmp_path, phone, max_losses_per_day=1)
    await desk.send([leg(CE, "BUY")])
    assert len(desk.dhan.posted) == 1
    now = datetime.now(IST)
    start = datetime.combine(TODAY, time(0, 0, 1), IST)
    broker.today = [_record("a", "BUY", 100, start), _record("b", "SELL", 90, min(now, start + timedelta(seconds=5)))]
    with pytest.raises(DisciplineError, match="1 losing trade today"):
        await desk.send([leg(CE, "BUY")])
    assert len(desk.dhan.posted) == 1
    desk.dhan.hold(CE, LOT)
    await desk.send([leg(CE, "SELL")], action="PARTIAL_EXIT")
    assert len(desk.dhan.posted) == 2


async def test_unreadable_history_blocks_entries(desk: Desk, tmp_path: Path, phone: FakeTelegram) -> None:  # noqa: F811
    await _with_rules(desk, tmp_path, phone, max_losses_per_day=1)
    desk.guard.discipline.book = TradeBook(desk.broker, tmp_path)  # type: ignore[union-attr]  # answers 404
    with pytest.raises(DisciplineError, match="could not be read"):
        await desk.send([leg(CE, "BUY")])
    assert desk.dhan.posted == []


async def test_a_large_order_waits_for_the_chosen_person(
    desk: Desk, tmp_path: Path, phone: FakeTelegram  # noqa: F811
) -> None:
    await _with_rules(desk, tmp_path, phone, approval_over_lots=1)
    await desk.send([leg(CE, "BUY", 1)])  # small enough
    with pytest.raises(DisciplineError, match="nobody is set up"):
        await desk.send([leg(CE, "BUY", 2)])
    config = TelegramConfig(TOKEN, "dad_bot", {"7": "Asha", "8": "Ravi"}, [], "7")
    await save_config(desk.session, config)
    approvals = desk.guard.discipline.approvals  # type: ignore[union-attr]

    async def try_two(lots: int = 2) -> None:
        approvals._polled = 0.0
        await desk.send([leg(CE, "BUY", lots)])

    for _ in range(2):  # asked once, however often the button is pressed
        with pytest.raises(DisciplineError, match="waiting for Asha"):
            await try_two()
    assert len(phone.sent) == 1 and phone.sent[0]["chat_id"] == "7" and "2 lots" in phone.sent[0]["text"]
    yes = phone.sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]

    phone.press(yes, 8)  # the wrong person
    with pytest.raises(DisciplineError, match="waiting"):
        await try_two()
    phone.press(yes, 7)
    with pytest.raises(DisciplineError, match="waiting"):
        await try_two(3)  # a different size needs its own yes
    await try_two()
    assert desk.dhan.posted[-1]["quantity"] == 2 * LOT
    with pytest.raises(DisciplineError, match="waiting"):
        await try_two()  # one yes, one order

    no = phone.sent[-1]["reply_markup"]["inline_keyboard"][0][1]["callback_data"]
    phone.press(no, 7)
    with pytest.raises(DisciplineError, match="said no"):
        await try_two()
    assert len(desk.dhan.posted) == 2


async def test_an_old_approval_is_worthless(desk: Desk, tmp_path: Path, phone: FakeTelegram) -> None:  # noqa: F811
    await _with_rules(desk, tmp_path, phone, approval_over_lots=0)
    await save_config(desk.session, TelegramConfig(TOKEN, "dad_bot", {"7": "Asha"}, [], "7"))
    with pytest.raises(DisciplineError):
        await desk.send([leg(CE, "BUY")])
    row = (await desk.session.scalars(select(ApprovalModel))).one()
    row.status, row.created_at = "APPROVED", datetime.now(UTC) - timedelta(minutes=11)
    await desk.session.commit()
    with pytest.raises(DisciplineError, match="waiting"):
        await desk.send([leg(CE, "BUY")])


async def test_loosened_rules_start_the_next_day(sessions: async_sessionmaker[AsyncSession]) -> None:
    day = date(2026, 12, 21)
    async with sessions() as session:
        await save_rules(session, DisciplineRules(enabled=True, max_trades_per_day=2), day)
        state = await save_rules(session, DisciplineRules(enabled=False), day)
        assert state.rules.enabled and state.from_tomorrow is not None and state.starts_on == date(2026, 12, 22)
        assert not (await load_rules(session, date(2026, 12, 22))).rules.enabled


async def test_real_fills_are_measured_against_the_market(desk: Desk) -> None:  # noqa: F811
    await desk.send([leg(CE, "BUY")])
    row = (await desk.session.scalars(select(LiveOrderModel))).one()
    assert "bid" in row.metadata_json  # empty here, because the test market is not live
    since = datetime.now(IST) - timedelta(days=1)
    assert (await fill_quality(desk.session, since)).fills == 0
    row.metadata_json = {**row.metadata_json, "bid": 98.0, "ask": 100.0}
    row.fill_price = Decimal("100.50")
    await desk.session.commit()
    result = await fill_quality(desk.session, since)
    assert result.overall is not None and result.overall.real_points == pytest.approx(1.5)
    assert result.overall.real_cost == pytest.approx(1.5 * LOT) and not result.enough


# -------------------------------------------------------------------- alerts


async def _alerts(sessions: async_sessionmaker[AsyncSession]) -> list[AlertModel]:
    async with sessions() as session:
        return list((await session.scalars(select(AlertModel).order_by(AlertModel.at))).all())


async def test_alerts_are_kept_sent_once_and_retried(
    sessions: async_sessionmaker[AsyncSession], notifier: Notifier, phone: FakeTelegram
) -> None:
    notifier.notify("RISK", "before a bot exists")
    await notifier.drain()
    async with sessions() as session:
        await save_config(session, TelegramConfig(TOKEN, "dad_bot", {"7": "Asha", "8": "Ravi"}, ["PAPER"]))
    notifier.notify("PAPER", "muted")
    notifier.notify("ORDERS", "a fill", key="fill:1")
    notifier.notify("ORDERS", "a fill", key="fill:1")
    phone.blocked = {"7"}
    await notifier.drain()
    assert [m["chat_id"] for m in phone.sent] == ["8"]  # one blocked chat does not stop the other
    assert [a.delivery for a in await _alerts(sessions)] == ["OFF", "OFF", "SENT"]
    phone.down = True
    notifier.notify("RISK", "later")
    await notifier.drain()
    assert (await _alerts(sessions))[-1].delivery == "PENDING"
    phone.down = False
    await notifier.deliver()
    assert (await _alerts(sessions))[-1].delivery == "SENT" and phone.sent[-1]["text"] == "later"


async def test_a_pause_stops_every_alert_and_sends_none_of_them_later(
    sessions: async_sessionmaker[AsyncSession], notifier: Notifier, phone: FakeTelegram
) -> None:
    config = TelegramConfig(TOKEN, "dad_bot", {"7": "Asha"}, ["PAPER"], paused=True)
    async with sessions() as session:
        await save_config(session, config)
    notifier.use(config)
    notifier.notify("RISK", "while paused")
    await notifier.drain()
    await notifier._send_unsaved(_Event("RISK", "while the database is down", None, datetime.now(UTC)))
    async with sessions() as session:
        assert (await load_config(session)).paused
        config.paused = False
        await save_config(session, config)
    notifier.notify("RISK", "after the pause")
    await notifier.drain()
    assert [m["text"] for m in phone.sent] == ["after the pause"]
    assert [a.delivery for a in await _alerts(sessions)] == ["OFF", "SENT"]  # still listed in the app
    assert config.muted == ["PAPER"]  # the choices from before the pause are kept


class FakeMarket:
    def __init__(self, tokens: Any) -> None:
        self.token_manager = tokens
        self.ticks: dict[str, Any] = {}
        self.live = True

    async def get_contract_quotes(self, ids: list[str], as_of: Any = None) -> dict[str, Any]:
        return {cid: type("Q", (), {"is_live": self.live, "ltp": 60.0})() for cid in ids}


async def test_watcher_reports_fills_losses_prices_and_the_token(
    desk: Desk, sessions: async_sessionmaker[AsyncSession], notifier: Notifier, tmp_path: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, tokens = FakeBroker(), desk.guard._tokens
    monkeypatch.setattr(tokens, "market_data_ready", lambda: True)
    monkeypatch.setattr(tokens, "has_live_credentials", lambda: True)
    monkeypatch.setattr("app.services.watcher.is_trading_day", lambda d: True)
    market = FakeMarket(tokens)
    watcher = Watcher(sessions, notifier, tokens, desk.guard, TradeBook(broker, tmp_path), market)  # type: ignore[arg-type]
    now = datetime.combine(TODAY, time(11), IST)
    desk.guard.live_armed, desk.guard.last_net_mtm_inr, desk.guard.daily_max_loss_inr = True, -13_000.0, 25_000.0
    tokens.expires_at = datetime.combine(TODAY, time(14), IST).astimezone(UTC)
    broker.today = [_record("a", "SELL", 100, now), _record("old", "BUY", 50, now - timedelta(hours=1))]
    async with sessions() as session:
        session.add(PriceAlertModel(contract_ids=[CE, CE], direction="ABOVE", level=Decimal(120), note="exit"))
        session.add(PriceAlertModel(contract_ids=[CE], direction="ABOVE", level=Decimal(61)))
        await session.commit()
        await watcher.book.sync(session)  # a rule check that stored the fill first must not silence it

    market.live = False  # a stored price must not set off an alert
    await watcher.tick(now)
    await notifier.drain()
    kinds = [a.kind for a in await _alerts(sessions)]
    assert sorted(kinds) == ["CONNECTION", "ORDERS", "RISK"]
    market.live = True
    await watcher.tick(now + timedelta(seconds=40))
    await watcher.tick(now + timedelta(seconds=80))
    await notifier.drain()
    texts = {a.kind: a.message for a in await _alerts(sessions)}
    assert len(await _alerts(sessions)) == 4  # nothing repeated
    assert texts["ORDERS"].startswith(f"Sold {LOT} NIFTY") and "50%" in texts["RISK"]
    assert "now 120.00 (exit)" in texts["PRICE"] and "14:00" in texts["CONNECTION"]

    desk.guard.breaker_error = "Loss limit is NOT being watched"
    broker.today.append(_record("b", "BUY", 90, now + timedelta(minutes=30)))
    await watcher.tick(datetime.combine(TODAY, time(15, 55), IST))
    await notifier.drain()
    summary = next(a.message for a in await _alerts(sessions) if a.kind == "SUMMARY")
    assert "1 trade closed, 1 won" in summary and "still open" in summary


# ---------------------------------------------------------------- crash drill


BASE = datetime(2026, 12, 22, 15, 30, tzinfo=IST)
HISTORY = [(date(2024, 6, 3), 23000.0, 20.0), (date(2024, 6, 4), 21620.0, 27.0), (date(2024, 6, 5), 22000.0, 19.0)]


def _short_put(**kw: Any) -> PayoffLeg:
    leg_ = {"leg_id": "1", "symbol": "NIFTY", "expiry": date(2026, 12, 29), "option_type": "PE", "side": "SELL",
            "lots": 1, "lot_size": 65, "entry_price": 80.0, "entry_iv": 0.14, "strike": 24500.0, "forward_at_base": 25000.0}
    return PayoffLeg(**{**leg_, **kw})


def test_drill_finds_the_worst_day_and_counts_the_limit() -> None:
    result = run_crash_drill([_short_put()], 25000.0, BASE, HISTORY, 20_000)
    assert result.days == 2 and result.worst[0].day == date(2024, 6, 4)
    assert result.worst[0].pnl < -60_000 and result.days_over_limit == 1  # 6% down, through the strike
    hedged = run_crash_drill([_short_put(), _short_put(strike=24300.0, side="BUY")], 25000.0, BASE, HISTORY, 20_000)
    assert -200 * 65 < hedged.worst[0].pnl < 0 and hedged.days_over_limit == 0
    assert sum(b.days for b in result.buckets) == 2


def test_drill_settles_what_expires_and_refuses_what_it_cannot_price() -> None:
    # On the morning of expiry the drill still looks at the next close; the option settles first.
    today = _short_put(expiry=date(2026, 12, 23), strike=25000.0, entry_iv=0.0001)
    result = run_crash_drill([today], 25000.0, BASE, HISTORY, 0)
    assert result.worst[0].pnl == pytest.approx(-(25000 * 0.06) * 65, rel=5e-3)
    future = _short_put(option_type="FUT", strike=None, side="BUY")
    assert run_crash_drill([future], 25000.0, BASE, HISTORY, 0).worst[0].pnl == pytest.approx(-1500 * 65, rel=1e-3)
    for legs, history in (([_short_put(status="CLOSED")], HISTORY), ([_short_put(expiry=date(2026, 12, 1))], HISTORY), ([_short_put()], [])):
        with pytest.raises(ValueError):
            run_crash_drill(legs, 25000.0, BASE, history, 0)  # type: ignore[arg-type]


# ----------------------------------------------------------------- endpoints


@pytest.fixture
def client(sessions: async_sessionmaker[AsyncSession], notifier: Notifier, tmp_path: Path) -> Iterator[TestClient]:
    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as s:
            yield s

    async def back_up() -> None: ...

    broker = FakeBroker()
    day = datetime.combine(TODAY - timedelta(days=1), time(10), IST)
    broker.history = [_record("a", "BUY", 100, day), _record("b", "SELL", 90, day + timedelta(minutes=9))]
    app.dependency_overrides |= {
        get_db_session: session,
        get_notifier: lambda: notifier,
        get_trade_book: lambda: TradeBook(broker, tmp_path),  # type: ignore[arg-type]
        get_eod_history: lambda: EodHistoryService(tmp_path, back_up),
    }
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_journal_endpoints(client: TestClient) -> None:
    url = "/api/v1/journal"
    assert client.get(url).json()["summary"]["trades"] == 0
    assert client.post(f"{url}/sync", json={"days": 30}).json()["new_trades"] == 2
    got = client.get(url, params={"days": 30}).json()
    assert got["summary"]["trades"] == 1 and got["trades"][0]["net"] < -10 * LOT
    assert client.get(url, params={"book": "PAPER"}).json()["trades"] == []
    day = got["to_day"]
    assert client.put(f"{url}/notes", json={"day": day, "note": " calm "}).json()["note"] == "calm"
    assert client.get(url).json()["notes"] == [{"day": day, "note": "calm"}]
    client.put(f"{url}/notes", json={"day": day, "note": ""})
    assert client.get(url).json()["notes"] == []
    assert client.put(f"{url}/rules", json={"enabled": True, "max_trades_per_day": 1}).json()["rules"]["enabled"]
    loose = client.put(f"{url}/rules", json={"enabled": True, "max_trades_per_day": 9}).json()
    assert loose["rules"]["max_trades_per_day"] == 1 and loose["from_tomorrow"]["max_trades_per_day"] == 9
    assert client.put(f"{url}/rules", json={"no_entry_after": "25:00"}).status_code == 422
    tried = client.post(f"{url}/rules/test", json={"no_entry_after": "09:59"}).json()
    assert tried["blocked"] == 1 and tried["net_with_rules"] == 0
    assert client.get(f"{url}/fills").json()["fills"] == 0 and client.get(f"{url}/approval").json() is None


def test_alert_endpoints_never_show_the_token(
    client: TestClient, phone: FakeTelegram, sessions: async_sessionmaker[AsyncSession]
) -> None:
    url = "/api/v1/alerts"
    wrong = client.post(f"{url}/telegram", json={"token": "999999:" + "B" * 35})
    assert wrong.status_code == 400 and "BotFather" in wrong.json()["detail"] and "BBB" not in wrong.text
    assert client.post(f"{url}/telegram", json={"token": TOKEN}).json()["bot_name"] == "dad_bot"
    assert client.post(f"{url}/telegram/people").status_code == 404
    phone.updates = [
        {"update_id": 1, "message": {"chat": {"id": 7, "first_name": "Asha"}}},
        {"update_id": 2, "message": {"chat": {"id": -5, "title": "Family"}}},
    ]
    assert client.post(f"{url}/telegram/people").json()["people"] == ["Asha", "Family"]
    assert client.put(f"{url}/settings", json={"approver": "Family"}).status_code == 400
    saved = client.put(f"{url}/settings", json={"approver": "Asha", "muted": ["PAPER"]})
    assert saved.json()["approver"] == "Asha" and TOKEN not in saved.text
    assert client.put(f"{url}/settings", json={"paused": True}).json()["paused"] is True
    assert client.get(f"{url}/settings").json() == {**saved.json(), "paused": True}
    assert client.put(f"{url}/settings", json={"muted": []}).json()["paused"] is True
    assert client.post(f"{url}/telegram/test").status_code == 204
    made = client.post(f"{url}/prices", json={"contract_ids": [CE], "direction": "BELOW", "level": 20})
    assert made.status_code == 201 and len(client.get(f"{url}/prices").json()) == 1
    assert client.post(f"{url}/prices", json={"contract_ids": ["x"], "direction": "BELOW", "level": 2}).status_code == 422
    assert client.delete(f"{url}/prices/{made.json()['id']}").status_code == 204
    assert client.delete(f"{url}/prices/{uuid.uuid4()}").status_code == 404
    assert client.delete(f"{url}/telegram").json()["bot_name"] is None


def test_drill_endpoint_asks_for_prices_first(client: TestClient) -> None:
    body = {"spot": 25000, "as_of": BASE.isoformat(), "legs": [
        {"leg_id": "1", "contract_id": CE, "symbol": "NIFTY", "expiry": "2026-12-29", "strike": 24500,
         "option_type": "PE", "side": "SELL", "lots": 1, "lot_size": 65, "entry_price": 80, "entry_iv": 0.14}]}
    answer = client.post("/api/v1/analytics/crash-drill", json=body)
    assert answer.status_code == 400 and "Download" in answer.json()["detail"]


async def test_config_survives_a_round_trip(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with sessions() as session:
        await save_config(session, TelegramConfig(TOKEN, "dad_bot", {"7": "Asha"}, ["PRICE"], "7"))
        assert await load_config(session) == TelegramConfig(TOKEN, "dad_bot", {"7": "Asha"}, ["PRICE"], "7")




# ------------------------------------------------ holes found by a review of the rules


def _start(seconds: int = 1) -> datetime:
    return datetime.combine(TODAY, time(0), IST) + timedelta(seconds=seconds)


def _resting(side: str, lots: int = 1, contract: str = CE, at: datetime | None = None) -> BrokerOrderRecordSchema:
    return BrokerOrderRecordSchema(
        order_id="r", order_status="PENDING", transaction_type=side, exchange_segment="NSE_FNO", security_id="1",
        contract_id=contract, quantity=lots * LOT, create_time=f"{at or _start():%Y-%m-%d %H:%M:%S}",
    )


async def test_an_exit_never_waits_for_telegram(desk: Desk, tmp_path: Path, phone: FakeTelegram) -> None:  # noqa: F811
    await _with_rules(desk, tmp_path, phone, approval_over_lots=0)
    await save_config(desk.session, TelegramConfig(TOKEN, "dad_bot", {"7": "Asha"}, [], "7"))
    asked, answer = asyncio.Event(), asyncio.Event()

    async def hang(request: httpx.Request) -> httpx.Response:
        asked.set()
        await answer.wait()
        return phone(request)

    telegram = desk.guard.discipline.approvals._notifier.telegram  # type: ignore[union-attr]
    telegram._client = httpx.AsyncClient(transport=httpx.MockTransport(hang))
    desk.dhan.hold(PE, LOT)
    async with async_sessionmaker(desk.session.bind, expire_on_commit=False)() as other:
        entry = asyncio.create_task(desk.send([leg(CE, "BUY")]))
        await asyncio.wait_for(asked.wait(), 5)
        out = BatchOrderRequest(trading_mode="DHAN_LIVE", action="SQUARE_OFF_ALL", legs=[leg(PE, "SELL")])
        await asyncio.wait_for(desk.broker.execute_orders(other, out, uuid.uuid4()), 5)
        assert [p["transactionType"] for p in desk.dhan.posted] == ["SELL"] and not entry.done()
    answer.set()
    with pytest.raises(DisciplineError, match="waiting for Asha"):
        await entry


async def test_the_kill_switch_stops_an_entry_that_was_being_checked(
    desk: Desk, tmp_path: Path, phone: FakeTelegram, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await _with_rules(desk, tmp_path, phone, max_trades_per_day=5)

    async def pressed_meanwhile(*_: Any, **__: Any) -> None:
        desk.guard.daily_kill_switch_active = True

    monkeypatch.setattr(desk.guard.discipline, "check", pressed_meanwhile)
    with pytest.raises(KillSwitchEngagedError):
        await desk.send([leg(CE, "BUY")])
    assert desk.dhan.posted == []


async def test_cover_needs_no_approval_and_splitting_does_not_avoid_it(
    desk: Desk, tmp_path: Path, phone: FakeTelegram  # noqa: F811
) -> None:
    broker = await _with_rules(desk, tmp_path, phone, approval_over_lots=1)
    with pytest.raises(DisciplineError, match="nobody is set up"):
        await desk.send([leg(CE, "BUY") for _ in range(2)])
    broker.orders = [_resting("BUY")]
    with pytest.raises(DisciplineError, match="nobody is set up"):
        await desk.send([leg(CE, "BUY")])
    broker.orders, broker.today = [], [_record("a", "BUY", 100, _start())]
    with pytest.raises(DisciplineError, match="nobody is set up"):
        await desk.send([leg(CE, "BUY")])
    assert desk.dhan.posted == []
    broker.today.append(_record("b", "SELL", 100, _start(2), tradedQuantity=6 * LOT))  # now short 5
    await desk.send([leg(CE, "BUY", 5)])
    assert desk.dhan.posted[-1]["quantity"] == 5 * LOT


async def test_an_order_can_only_be_changed_to_a_smaller_size(desk: Desk) -> None:  # noqa: F811
    desk.dhan.fill = lambda body: {"orderStatus": "PENDING", "filledQty": 0}
    await desk.send([leg(CE, "SELL", 2)])
    with pytest.raises(DhanBrokerError, match="only be made smaller"):
        await desk.broker.modify_order("LIVE", "O1", Decimal(100), 3 * LOT)
    await desk.broker.modify_order("LIVE", "O1", Decimal(100), LOT)
    await desk.broker.modify_order("LIVE", "O1", Decimal(101))


def test_waiting_entries_count_as_trades_and_waiting_exits_do_not() -> None:
    rules = DisciplineRules(enabled=True, max_trades_per_day=1)
    at = datetime(2026, 12, 21, 11, tzinfo=IST)
    new = NewTrade(at, "NIFTY", 1, ((PE, "BUY", LOT),))
    entry = Waiting(CE, "SELL", LOT, at - timedelta(hours=1))
    assert broken_rules(rules, [], new, [entry]) and not broken_rules(rules, [], new)
    yesterday = build_trades([Fill(CE, "BUY", LOT, 100, at - timedelta(days=1), 0.0)], {}, at)
    assert not broken_rules(rules, yesterday, new, [entry])


async def test_waiting_sells_use_up_cover(desk: Desk, tmp_path: Path, phone: FakeTelegram) -> None:  # noqa: F811
    broker = await _with_rules(desk, tmp_path, phone, no_uncovered_sells=True)
    broker.orders, broker.today = [_resting("SELL")], [_record("a", "BUY", 100, _start())]
    with pytest.raises(DisciplineError, match="without buying cover"):  # the one held is spoken for
        await desk.send([leg(CE, "SELL")])
    broker.orders = [_resting("BUY")]
    with pytest.raises(DisciplineError, match="without buying cover"):  # the waiting buy may never fill
        await desk.send([leg(CE, "SELL", 2)])


async def test_several_indices_in_one_order_are_several_trades(
    desk: Desk, tmp_path: Path, phone: FakeTelegram  # noqa: F811
) -> None:
    await _with_rules(desk, tmp_path, phone, max_trades_per_day=1)
    guard = desk.guard.discipline
    both = [leg(CE, "BUY"), leg(CE.replace("NIFTY", "BANKNIFTY"), "BUY")]
    with pytest.raises(DisciplineError, match="already opened 1 trade"):
        await guard.check(  # type: ignore[union-attr]
            desk.session, BatchOrderRequest(trading_mode="DHAN_LIVE", action="OPEN_LEGS", legs=both), live=True
        )


@pytest.mark.parametrize(
    "rule", [{"stop_after_loss_inr": 1000}, {"max_losses_per_day": 1}, {"pause_after_loss_min": 375}]
)
async def test_keeping_one_lot_does_not_hide_a_loss(
    desk: Desk, tmp_path: Path, phone: FakeTelegram, rule: dict[str, Any]  # noqa: F811
) -> None:
    broker = await _with_rules(desk, tmp_path, phone, **rule)
    just_now = datetime.now(IST).replace(microsecond=0)
    broker.today = [
        _record("a", "BUY", 100, _start(), tradedQuantity=10 * LOT),
        _record("b", "SELL", 50, max(just_now, _start(2)), tradedQuantity=9 * LOT),
    ]
    with pytest.raises(DisciplineError):
        await desk.send([leg(PE, "BUY")])


async def test_trades_dhan_does_not_name_stop_entries(desk: Desk, tmp_path: Path, phone: FakeTelegram) -> None:  # noqa: F811
    broker = await _with_rules(desk, tmp_path, phone, max_losses_per_day=1)
    blank = {"drvExpiryDate": None, "drvOptionType": None, "drvStrikePrice": 0.0}
    broker.today = [_record("a", "BUY", 100, _start(), **blank)]
    with pytest.raises(DisciplineError, match="could not be identified"):
        await desk.send([leg(CE, "BUY")])


async def test_a_short_first_sync_still_reads_ninety_days(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    broker = FakeBroker()
    async with sessions() as session:
        await TradeBook(broker, tmp_path).sync(session, 30)  # type: ignore[arg-type]
    assert min(a[0] for a in broker.asked) == TODAY - timedelta(days=90)


def test_the_approver_is_told_before_being_removed(client: TestClient, phone: FakeTelegram) -> None:
    url = "/api/v1/alerts"
    client.post(f"{url}/telegram", json={"token": TOKEN})
    phone.updates = [{"update_id": 1, "message": {"chat": {"id": 7, "first_name": "Asha"}}}]
    client.post(f"{url}/telegram/people")
    client.put(f"{url}/settings", json={"approver": "Asha"})
    client.put("/api/v1/journal/rules", json={"enabled": True, "approval_over_lots": 1})
    phone.down = True
    assert client.delete(f"{url}/telegram").status_code == 400
    assert client.get(f"{url}/settings").json()["approver"] == "Asha"
    phone.down = False
    assert client.delete(f"{url}/telegram").status_code == 200
    assert "no longer approve" in phone.sent[-1]["text"] and str(phone.sent[-1]["chat_id"]) == "7"


def test_day_summary_on_expiry_day_and_after_a_partial_exit() -> None:
    day = date(2026, 12, 22)
    contract = f"NSE_FNO:NIFTY:{day}:25000:CE"
    before = datetime(2026, 12, 21, 10, tzinfo=IST)
    evening = datetime(2026, 12, 22, 15, 40, tzinfo=IST)
    buy = Fill(contract, "BUY", 10 * LOT, 200, before, 0.0)
    text = day_summary(build_trades([buy], {}, evening), day, True)
    assert text is not None and "1 held to expiry" in text
    cut = Fill(contract, "SELL", 9 * LOT, 150, evening.replace(hour=11), 0.0)
    text = day_summary(build_trades([buy, cut], {}, evening), day, True)
    assert text is not None and f"-₹{50 * 9 * LOT:,}" in text


async def test_each_press_of_the_kill_switch_is_reported_once(
    sessions: async_sessionmaker[AsyncSession], notifier: Notifier, phone: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "get_notifier", lambda: notifier)
    async with sessions() as session:
        await save_config(session, TelegramConfig(TOKEN, "dad_bot", {"7": "Asha"}, [], None))
    for hour in (5, 5, 8):  # the second is a retry of the first
        main._tell_kill_switch(
            KillSwitchTriggerResponse(
                kill_switch_active=True, cancelled_orders=0, exited_positions=0, fallback_exits=0, flat=True, environments=["LIVE"], reason="Manual",
                triggered_at=datetime(2026, 12, 22, hour, tzinfo=UTC),
            )
        )
    await notifier.drain()
    assert len(phone.sent) == 2
