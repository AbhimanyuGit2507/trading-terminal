"""The Orders page: one list of all orders, what each belongs to, and what it did to its strategy."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.calendar import IST
from app.db.base import Base
from app.db.models import (
    BrokerTradeModel,
    IntradayTradeModel,
    LiveOrderModel,
    StrategyModel,
    VirtualOrderModel,
)
from app.services.order_history import order_history, strategy_slippage

JAN = "2027-01-05"
CE, PE = f"NSE_FNO:NIFTY:{JAN}:26000:CE", f"NSE_FNO:NIFTY:{JAN}:26000:PE"
TODAY = date(2026, 12, 31)


@pytest.fixture()
async def db() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=IST).astimezone(UTC)


def order(model: Any, when: datetime, contract: str, side: str, batch: uuid.UUID, price: int = 100, **more: Any) -> Any:
    lots = more.pop("lots", 1)
    base: dict[str, Any] = {
        "idempotency_key": uuid.uuid4(), "contract_id": contract, "side": side, "lots": lots, "quantity": lots * 65,
        "fill_price": Decimal(price), "metadata_json": {"batch_idempotency_key": str(batch)}, "created_at": when,
        "executed_at": when, "action": "OPEN_LEGS",
    }
    if model is LiveOrderModel:
        base |= {"trading_mode": "DHAN_LIVE", "environment": "LIVE", "status": "TRADED", "filled_qty": lots * 65}
    else:
        base |= {"trading_mode": "PAPER_LIVE", "status": "FILLED"}
    return model(**(base | more))


async def saved(db: AsyncSession, name: str, holds: bool, expiry: str = JAN) -> uuid.UUID:
    legs = [{"placed_mode": "PAPER_LIVE", "status": "OPEN", "expiry": expiry}] if holds else []
    row = StrategyModel(name=name, symbol="NIFTY", legs_json=legs, realized_pnl=Decimal(650))
    db.add(row)
    await db.flush()
    return row.id


async def see(db: AsyncSession, **filters: Any) -> Any:
    await db.commit()
    return await order_history(db, today=TODAY, **filters)


async def test_what_each_order_did_to_its_strategy(db: AsyncSession) -> None:
    sid = await saved(db, "My straddle", holds=False)
    first, roll, half, last = (uuid.uuid4() for _ in range(4))
    db.add_all([
        order(VirtualOrderModel, at(30, 10), CE, "SELL", first, strategy_id=sid, lots=2),
        order(VirtualOrderModel, at(30, 10), PE, "SELL", first, strategy_id=sid, lots=2),
        order(VirtualOrderModel, at(30, 11), CE.replace("26000", "26200"), "BUY", roll, strategy_id=sid),
        order(VirtualOrderModel, at(30, 12), CE, "BUY", half, strategy_id=sid, action="PARTIAL_EXIT"),
        order(VirtualOrderModel, at(31, 10), CE, "BUY", last, strategy_id=sid),
        order(VirtualOrderModel, at(31, 10), PE, "BUY", last, strategy_id=sid, lots=2),
        order(VirtualOrderModel, at(31, 10), CE.replace("26000", "26200"), "SELL", last, strategy_id=sid),
        # The same strategy with real money is another book.
        order(LiveOrderModel, at(31, 11), CE, "SELL", uuid.uuid4(), strategy_id=sid),
    ])
    found = await see(db)
    assert [o.step for o in found.orders] == ["OPENED", "CLOSED", "CLOSED", "CLOSED", "PART_CLOSED", "ADJUSTED", "OPENED", "OPENED"]
    assert {o.group_name for o in found.orders} == {"My straddle"}
    assert [(g.name, g.orders, g.open, g.earned) for g in found.groups] == [("My straddle", 8, False, Decimal(650))]
    # A page that ends in the middle still knows what came before.
    assert [o.step for o in (await see(db, limit=2)).orders] == ["OPENED", "CLOSED"]


async def test_filters_and_totals(db: AsyncSession) -> None:
    opened, closed, old = await saved(db, "Open one", True), await saved(db, "Closed", False), await saved(db, "Ran out", True, "2026-12-29")
    db.add_all([
        order(VirtualOrderModel, at(31, 0, 5), CE, "BUY", uuid.uuid4(), strategy_id=opened),  # still 30 Dec in London
        order(VirtualOrderModel, at(30, 23, 55), CE, "SELL", uuid.uuid4(), strategy_id=closed),
        order(VirtualOrderModel, at(1, 10), CE, "SELL", uuid.uuid4(), strategy_id=old),
        order(LiveOrderModel, at(31, 10), CE, "BUY", uuid.uuid4(), price=200),
        order(LiveOrderModel, at(31, 11), CE, "SELL", uuid.uuid4(), status="REJECTED", filled_qty=0, fill_price=None, oms_error="No margin"),
        order(VirtualOrderModel, at(31, 12), CE, "BUY", uuid.uuid4(), trading_mode="SIMULATOR", executed_at=at(1, 9, 20)),
    ])
    assert (await see(db)).total == 6
    today = await see(db, since=TODAY, until=TODAY)
    assert today.total == 4 and today.orders[-1].group_name == "Open one"
    assert {t.money: (t.orders, t.filled, t.not_filled, t.bought, t.sold) for t in today.totals} == {
        "real": (2, 1, 1, 13000, 0), "paper": (1, 1, 0, 6500, 0), "practice": (1, 1, 0, 6500, 0),
    }
    assert (today.orders[0].money, today.orders[0].replayed_at is not None) == ("practice", True)
    assert (today.orders[1].problem, today.orders[1].price, today.orders[1].step) == ("No margin", None, None)
    assert [o.group_name for o in (await see(db, open_only=True)).orders] == ["Open one"]
    assert (await see(db, money="real")).total == 2
    one = await see(db, strategy=str(closed))
    assert one.total == 1 and len(one.groups) == 4  # the others stay to choose from
    assert (await see(db, strategy="none")).total == 3
    few = await see(db, limit=2)
    assert len(few.orders) == 2 and few.total == 6


async def test_intraday_trades_and_their_copies(db: AsyncSession) -> None:
    set_id, account = uuid.uuid4(), "abc"
    trade = IntradayTradeModel(
        id=uuid.uuid4(), set_id=set_id, set_name="UP", contract_id=CE, side="BUY", lots=1, lot_size=65, trading_mode="PAPER_LIVE",
        product_type="INTRADAY", exit_at=at(31, 15), status="CLOSED", exits=1, exit_reason="Stop loss", copy_ids=[account],
    )
    exit_key = uuid.uuid5(trade.id, "exit:0")
    db.add_all([
        trade,
        order(VirtualOrderModel, at(31, 10), CE, "BUY", set_id),
        order(VirtualOrderModel, at(31, 11), CE, "SELL", exit_key, action="SQUARE_OFF_ALL"),
        order(VirtualOrderModel, at(31, 11, 1), CE, "SELL", uuid.uuid5(exit_key, f"account:{account}"), account_id=account),
        order(VirtualOrderModel, at(31, 12), CE, "BUY", uuid.uuid4()),
    ])
    found = await see(db, account_names={account: "Mum"})
    assert [(o.group_name, o.step, o.reason, o.account_name) for o in found.orders] == [
        ("Not saved as a strategy", None, None, None),
        ("Intraday UP", "CLOSED", "Stop loss", "Mum"),
        ("Intraday UP", "CLOSED", "Stop loss", None),
        ("Intraday UP", "OPENED", None, None),
    ]
    assert (await see(db, strategy="intraday")).total == 3 and (await see(db, strategy="none")).total == 1
    assert (await see(db, open_only=True)).total == 0
    trade.status = "OPEN"
    assert (await see(db, open_only=True)).total == 3


async def test_trades_from_the_dhan_app_are_there_once(db: AsyncSession) -> None:
    def part(order_id: str, n: int, quantity: int, price: int) -> BrokerTradeModel:
        return BrokerTradeModel(
            order_id=order_id, trade_id=str(n), contract_id=PE, side="BUY", quantity=quantity, price=price,
            traded_on=TODAY, traded_at=at(31, 13, n),
        )

    parent = order(LiveOrderModel, at(31, 9), PE, "BUY", uuid.uuid4(), lots=2, total_slices=2)
    db.add(parent)
    await db.flush()
    slices = [
        order(LiveOrderModel, at(31, 9), PE, "BUY", uuid.uuid4(), slice_index=n, total_slices=2, parent_order_id=parent.id, broker_order_id=f"S{n}")
        for n in (1, 2)
    ]
    db.add_all([*slices, part("S1", 1, 65, 100), part("S2", 1, 65, 100), part("HAND", 1, 65, 100), part("HAND", 2, 130, 130)])
    found = await see(db)
    assert [(o.group_id, o.quantity, o.price, o.parts, o.lots) for o in found.orders] == [
        ("dhan", 195, Decimal("120.00"), 1, None), ("none", 130, Decimal("100.00"), 2, 2),
    ]
    assert (await see(db, strategy="dhan")).total == 1
    assert found.totals[0].bought == Decimal("36400.00")


def _slip(batch: uuid.UUID, price: float, spot: float | None = 26000, done: float | None = 26000) -> dict[str, Any]:
    slip = {"price": price, "spot": spot, "spot_done": done, "delta": 0.5}
    return {"batch_idempotency_key": str(batch), "slip": slip}


async def test_slippage_of_orders_strategies_and_options(db: AsyncSession) -> None:
    sid = await saved(db, "Spread", holds=True)
    a, b, old = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cut = order(LiveOrderModel, at(31, 11), CE, "BUY", b, 104, strategy_id=sid, lots=2, total_slices=2,
                metadata_json=_slip(b, 100, done=None))
    db.add_all([
        order(LiveOrderModel, at(31, 10), CE, "BUY", a, 102, strategy_id=sid, metadata_json=_slip(a, 100)),
        order(LiveOrderModel, at(31, 10), PE, "SELL", a, 101, strategy_id=sid, metadata_json=_slip(a, 100)),
        order(LiveOrderModel, at(30, 10), PE, "BUY", old, 50, strategy_id=sid),  # from before it was recorded
        cut,
    ])
    await db.flush()
    db.add(order(LiveOrderModel, at(31, 11), CE, "BUY", b, 104, parent_order_id=cut.id, slice_index=1,
                 total_slices=2, strategy_id=sid, lots=2, metadata_json=_slip(b, 100, done=26006)))
    seen = await see(db)
    # The cut-up order paid 4 more, 3 of them because Nifty moved meanwhile.
    assert {(x.contract_id[-2:], x.side, x.slippage_pct) for x in seen.orders} == {
        ("CE", "BUY", 1.0), ("PE", "SELL", -1.0), ("CE", "BUY", 2.0), ("PE", "BUY", None)
    }
    assert seen.groups[0].slippage_pct == seen.totals[0].slippage_pct == 0.75  # (2 x 1 + 2 - 1) of 4 lots
    (of_strategy,) = await strategy_slippage(db)
    assert of_strategy.slippage_pct == 0.75
    assert {x.contract_id[-2:]: x.slippage_pct for x in of_strategy.legs} == {"CE": 1.33, "PE": -1.0}
