"""The free server stays awake through the trading week, and Dhan logins are extended in time."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.calendar import IST
from app.services import stay_connected
from app.services.market_schedule import MarketScheduleService
from app.services.stay_connected import (
    renew_logins,
    should_renew,
    should_stay_awake,
)

SCHEDULE = MarketScheduleService()


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=IST)  # the 4th is a Monday


@pytest.mark.parametrize(
    ("when", "awake"),
    [
        (at(4, 1), True), (at(4, 8, 5), True), (at(4, 23), True), (at(5, 3), True),
        (at(8, 16), True), (at(8, 17), False), (at(9, 12), False), (at(10, 17, 50), False), (at(10, 18, 40), True), (at(11, 3), True),
        (at(25, 23), True), (at(26, 12), True), (at(27, 3), True),  # Tuesday the 26th is a holiday
    ],
)
def test_awake_through_the_trading_week(when: datetime, awake: bool) -> None:
    assert should_stay_awake(when, SCHEDULE) is awake


@pytest.mark.parametrize(
    ("now", "ends", "renew"),
    [
        (at(4, 12), at(4, 13), False),  # never while the market is open
        (at(4, 16), at(5, 8, 30), True),  # it would end in the night
        (at(4, 16), at(5, 15, 30), True),  # it would end before the close
        (at(4, 16, 5), at(5, 16, 2), False),  # it lasts through the next close
        (at(4, 15, 50), at(5, 9), False),  # ten minutes later it is worth more
        (at(5, 7), at(5, 9), True),
        (at(8, 16), at(9, 9), False),  # the evening visit is still to come
        (at(8, 18, 40), at(9, 8, 10), True),  # Friday evening: it would end before Saturday's visit
        (at(9, 8, 10), at(9, 18, 40), True),  # Saturday counts too, so that Monday needs no new one
        (at(10, 17), at(11, 8), True),
        (at(5, 7), at(5, 6), False),  # it has ended, and can not be extended any more
    ],
)
def test_when_a_login_is_extended(now: datetime, ends: datetime, renew: bool) -> None:
    assert should_renew(now, ends, SCHEDULE) is renew


async def test_each_login_is_extended_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stay_connected, "get_market_schedule", lambda: SCHEDULE)

    class Login:
        def __init__(self, slot: str, fails: bool = False) -> None:
            self.slot, self.fails, self.expires_at, self.calls = slot, fails, at(5, 8), 0

        def has_live_credentials(self) -> bool:
            return True

        async def renew_active_token(self, _: Any) -> None:
            self.calls += 1
            if self.fails:
                raise RuntimeError("Dhan is down")
            self.expires_at = now + timedelta(hours=24)

    now, tried, told = at(4, 16, 1), {}, []  # type: ignore[var-annotated]
    main, mum = Login("DHAN", fails=True), Login("acct")
    hub = SimpleNamespace(accounts={"a": SimpleNamespace(name="Mum", tokens=mum)})
    notifier = SimpleNamespace(notify=lambda kind, message, key: told.append(message))
    for _ in range(3):
        await renew_logins(now, tried, main, hub, notifier)  # type: ignore[arg-type]
        now += timedelta(minutes=1)
    assert (main.calls, mum.calls) == (1, 1) and len(told) == 1 and "05 Jan" in told[0]
    now += timedelta(minutes=30)
    await renew_logins(now, tried, main, hub, notifier)  # type: ignore[arg-type]
    assert (main.calls, mum.calls) == (2, 1)


def test_the_closing_time_of_the_admin_window_counts() -> None:
    later = MarketScheduleService(market_close_ist="17:00")
    assert should_stay_awake(at(8, 17, 10), later) and not should_stay_awake(at(8, 17, 30), later)
