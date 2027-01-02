"""Whether Dhan agrees with the app. It only looks: a difference is shown and never corrected."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.api.deps import get_strategy_guards
from app.db.models import LiveOrderModel, StrategyModel
from app.services.dhan_sync import DhanSync
from app.services.streams import StreamOwners
from tests.test_accounts import Family, family  # noqa: F401
from tests.test_live_order_safety import CE, LOT, PE, leg
from tests.test_strategy_guards import leg as saved_leg


class Desk:
    def __init__(self, home: Family) -> None:
        self.home = home
        self.sync = DhanSync(home.sessions, home.broker, home.broker._tokens, home.broker._scrip)
        self.sync.keep_s = 0

    async def save(self, *legs: dict[str, Any]) -> None:
        async with self.home.sessions() as session:
            session.add(StrategyModel(name="Fly", symbol="NIFTY", legs_json=list(legs)))
            await session.commit()

    async def says(self) -> dict[str, tuple[str, str]]:
        return {c.contract_id: (c.status, c.detail) for c in (await self.sync.state()).contracts}

    async def later(self, **change: Any) -> None:
        """The last order as it looks after the first half minute."""
        async with self.home.sessions() as session:
            from sqlalchemy import select

            for row in await session.scalars(select(LiveOrderModel)):
                row.updated_at = datetime.now(UTC) - timedelta(minutes=5)
                for name, value in change.items():
                    setattr(row, name, value)
            await session.commit()


@pytest.fixture()
async def desk(family: Family) -> Desk:  # noqa: F811
    return Desk(family)


async def test_dhan_is_not_asked_for_paper(desk: Desk) -> None:
    await desk.save(saved_leg("c", CE, "SELL", mode="PAPER_LIVE"))
    state = await desk.sync.state()
    assert state.contracts == [] and state.checked_at is None and desk.home.dad.calls == []


async def test_all_legs_and_other_strategies_of_a_contract_count_together(desk: Desk) -> None:
    await desk.save(saved_leg("a", CE, "SELL", 3), saved_leg("b", PE, "BUY"))
    await desk.save(saved_leg("c", CE, "BUY"))
    desk.home.dad.hold(CE, -2 * LOT)
    assert await desk.says() == {
        CE: ("IN_SYNC", ""), PE: ("MISMATCH", f"App {LOT} bought, Dhan nothing"),
    }
    assert desk.home.dad.posted == []  # only shown


async def test_the_way_of_one_order(desk: Desk) -> None:
    await desk.home.send([leg(CE, "SELL", 2)])
    await desk.save(saved_leg("c", CE, "SELL", 2))
    assert (await desk.says())[CE] == ("FILLED", "")
    await desk.later()
    assert (await desk.says())[CE] == ("IN_SYNC", "")
    await desk.later(status="SUBMITTING")
    desk.home.dad.orders.clear()  # Dhan has not seen it yet
    assert (await desk.says())[CE][0] == "SENDING"


async def test_waiting_and_failed(desk: Desk) -> None:
    desk.home.dad.fill = lambda b: {"orderStatus": "PART_TRADED", "filledQty": LOT, "averageTradedPrice": 99}
    await desk.home.send([leg(CE, "SELL", 2)])
    state = await desk.sync.state()
    assert [(o.status, o.detail) for o in state.orders] == [("WAITING", f"{LOT} of {2 * LOT}")]
    assert state.contracts[0].status == "WAITING"  # not a mismatch while the order works
    desk.home.dad.fill = lambda b: {"orderStatus": "REJECTED", "omsErrorDescription": "no margin"}
    await desk.home.send([leg(PE, "BUY")])
    assert (await desk.says())[PE] == ("FAILED", "no margin")


async def test_not_known_while_dhan_does_not_answer(desk: Desk) -> None:
    await desk.save(saved_leg("c", CE, "SELL"))
    desk.home.dad.hold(CE, -LOT)
    good = (await desk.sync.state()).checked_at
    assert good is not None

    async def broken(*args: Any) -> Any:
        raise httpx.ConnectError("down")

    desk.home.broker.fetch_positions = broken  # type: ignore[method-assign]
    state = await desk.sync.state()
    assert state.checked_at == good and state.contracts[0].status == "UNKNOWN" and "does not answer" in str(state.problem)
    desk.home.broker._tokens.access_token = ""
    state = await desk.sync.state()
    assert state.connected is False and state.contracts[0].detail == "Dhan is not connected."


async def test_several_screens_ask_dhan_once(desk: Desk) -> None:
    await desk.save(saved_leg("c", CE, "SELL"))
    desk.sync.keep_s = 8
    for _ in range(3):
        await desk.sync.state()
    assert len([c for c in desk.home.dad.calls if c[1] == "/positions"]) == 1


def test_one_owner_does_not_end_the_stream_of_another() -> None:
    class Feed:
        name = "feed"
        kept: set[str] = set()  # noqa: RUF012

        def keep_streaming(self, contracts: set[str]) -> None:
            self.kept = contracts

    feed = Feed()
    owners = StreamOwners(feed)  # type: ignore[arg-type]
    first, second = owners.view("intraday"), owners.view("guards")
    first.keep_streaming({CE})
    second.keep_streaming({PE})
    assert feed.kept == {CE, PE} and first.name == "feed"  # type: ignore[attr-defined]
    first.keep_streaming(set())
    assert feed.kept == {PE}


def test_the_app_wires_the_guards() -> None:
    assert get_strategy_guards() is get_strategy_guards()
