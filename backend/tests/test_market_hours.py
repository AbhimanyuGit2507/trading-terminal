"""Index options trade until 15:45 since 7 December 2026, and until 15:30 on their expiry day."""

from __future__ import annotations

from datetime import date, datetime, time
from pathlib import Path

import pytest

from app.core.calendar import IST, contract_close, options_close
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.services.backtest_engine import iter_days
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions
from app.services.market_schedule import MarketScheduleService

EXPIRY_DAY, NEXT = date(2026, 12, 22), date(2026, 12, 29)


@pytest.mark.parametrize(
    ("day", "close"),
    [
        (date(2026, 7, 31), time(15, 30)),
        (date(2026, 8, 3), time(15, 40)),
        (date(2026, 12, 4), time(15, 40)),
        (date(2026, 12, 7), time(15, 45)),
        (date(2027, 1, 4), time(15, 45)),
    ],
)
def test_the_close_follows_the_exchange(day: date, close: time) -> None:
    assert options_close(day) == close
    assert contract_close(day, day) == time(15, 30)
    schedule = MarketScheduleService()
    assert schedule.is_market_open_at(datetime.combine(day, close, IST))[0]
    assert not schedule.is_market_open_at(datetime.combine(day, close.replace(minute=close.minute + 1), IST))[0]
    assert schedule.last_session_close_at(datetime.combine(day, time(20), IST)).time() == close


@pytest.mark.parametrize(
    ("saved", "close"),
    [
        ({"market_close_ist": "15:30"}, "15:45"),  # saved while 15:30 was the default
        ({"market_close_ist": "15:20"}, "15:20"),  # the user's own time stays
        ({"market_close_ist": "15:30", "default_close": "15:45"}, "15:30"),  # chosen after the change
    ],
)
def test_a_saved_default_follows_the_new_hours_and_a_chosen_time_stays(saved: dict, close: str) -> None:
    schedule = MarketScheduleService()
    schedule.restore_saved(saved)
    assert schedule.market_close_ist == close
    at_close = datetime(2026, 12, 21, 15, int(close[3:]), tzinfo=IST)
    assert schedule.is_market_open_at(at_close)[0]
    assert not schedule.is_market_open_at(at_close.replace(minute=int(close[3:]) + 1))[0]


async def test_replay_shows_the_last_minutes_and_drops_the_expired_contract(tmp_path: Path) -> None:
    def bar(minute: int, expiry: date, price: float, spot: float) -> HistoricalOptionBar:
        at = datetime(2026, 12, 22, 15, minute)
        return HistoricalOptionBar(at, "NIFTY", expiry, 25450.0, "CE", price, price, price, price, 1, 1, 0.1, spot, 0.0)

    write_parquet_partitions(
        tmp_path,
        [bar(29, EXPIRY_DAY, 5.0, 25450.0), bar(29, NEXT, 100.0, 25450.0)]
        # Dhan repeats the last price of the expired contract, and the index stands still.
        + [bar(m, EXPIRY_DAY, 5.0, 25455.0) for m in range(30, 45)]
        + [bar(m, NEXT, 100.0 + m, 25455.0) for m in range(30, 45)],
    )
    history = ParquetHistoricalProvider(tmp_path)
    before = (await history.get_option_chain("NIFTY", as_of=datetime(2026, 12, 22, 15, 29, tzinfo=IST)))[0]
    assert (before.expiry, before.rows[0].ce_ltp) == (EXPIRY_DAY, 5.0)
    for asked in (None, EXPIRY_DAY):
        chain, listed = await history.get_option_chain(
            "NIFTY", expiry=asked, as_of=datetime(2026, 12, 22, 15, 44, tzinfo=IST)
        )
        assert (chain.expiry, chain.rows[0].ce_ltp) == (NEXT, 144.0)
        assert listed[0].expiry_date == NEXT
    assert history.index_close("NIFTY", EXPIRY_DAY) == 25450.0  # settled on trading before 15:30 only


def test_a_backtest_day_ends_with_the_shares_in_every_year(tmp_path: Path) -> None:
    bars = [
        HistoricalOptionBar(
            datetime(2026, 12, 21, 15, minute), "NIFTY", EXPIRY_DAY, 25450.0, "CE", 5.0, 5.0, 5.0, 5.0, 1, 1, 0.1, 25450.0, 0.0
        )
        for minute in (28, 29, 30, 44)
    ]
    write_parquet_partitions(tmp_path, bars)
    day = next(iter_days(tmp_path / "symbol=NIFTY", date(2026, 12, 21), date(2026, 12, 21)))
    assert max(day.index).time() == time(15, 29)
