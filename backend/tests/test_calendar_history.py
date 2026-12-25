"""Contract facts published by NSE/BSE: lot sizes, expiry weekdays, holidays, freeze limits."""

from datetime import date, datetime

import pytest

from app.core import calendar as cal
from app.core.calendar import IST, get_expiries, get_instrument_spec
from app.services.market_schedule import DEFAULT_HOLIDAYS, MarketScheduleService


@pytest.mark.parametrize(
    ("symbol", "expiry", "lot"),
    [
        ("NIFTY", date(2024, 12, 19), 25),
        ("NIFTY", date(2025, 1, 2), 75),
        ("NIFTY", date(2025, 1, 30), 25),  # January monthly kept the old lot size
        ("NIFTY", date(2025, 2, 27), 75),
        ("NIFTY", date(2025, 12, 30), 75),
        ("NIFTY", date(2026, 1, 6), 65),
        ("BANKNIFTY", date(2025, 1, 30), 15),
        ("BANKNIFTY", date(2025, 2, 27), 30),
        ("BANKNIFTY", date(2025, 6, 26), 30),
        ("BANKNIFTY", date(2025, 7, 31), 35),
        ("BANKNIFTY", date(2025, 12, 30), 35),
        ("BANKNIFTY", date(2026, 1, 27), 30),
        ("FINNIFTY", date(2025, 12, 30), 65),
        ("FINNIFTY", date(2026, 1, 27), 60),
        ("SENSEX", date(2026, 12, 31), 20),
        ("SENSEX", date(2027, 1, 7), 25),
    ],
)
def test_lot_size_belongs_to_the_expiry(symbol: str, expiry: date, lot: int) -> None:
    assert get_instrument_spec(symbol, expiry).lot_size == lot


def test_current_freeze_limits_never_exceed_the_exchange() -> None:
    d = date(2026, 12, 29)
    assert get_instrument_spec("NIFTY", d).freeze_qty == 1755
    assert get_instrument_spec("BANKNIFTY", d).freeze_qty == 600
    assert get_instrument_spec("FINNIFTY", d).freeze_qty == 1200


def _dates(symbol: str, when: datetime, count: int) -> list[date]:
    return [e.expiry_date for e in get_expiries(symbol, when, count=count)]


def test_upcoming_nifty_expiries_match_dhan_instrument_list() -> None:
    # Dhan scrip master, 25 Dec 2026. 26 Jan 2027 is Republic Day, so that monthly moves to Monday.
    assert _dates("NIFTY", datetime(2026, 12, 25, 10, 0, tzinfo=IST), 5) == [
        date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 12), date(2027, 1, 19),
        date(2027, 1, 25),
    ]
    assert _dates("BANKNIFTY", datetime(2026, 12, 25, 10, 0, tzinfo=IST), 3) == [
        date(2026, 12, 29), date(2027, 1, 25), date(2027, 2, 23),
    ]


def test_weekday_switch_applies_to_future_expiries() -> None:
    assert _dates("NIFTY", datetime(2025, 8, 25, 10, 0, tzinfo=IST), 3) == [
        date(2025, 8, 28), date(2025, 9, 2), date(2025, 9, 9),
    ]


def test_2024_holidays_and_banknifty_weekday() -> None:
    assert date(2024, 8, 14) in _dates("NIFTY", datetime(2024, 8, 9, 10, 0, tzinfo=IST), 2)
    assert _dates("BANKNIFTY", datetime(2024, 11, 25, 10, 0, tzinfo=IST), 1) == [date(2024, 11, 27)]


def test_broker_listed_contracts_override_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cal, "_LISTED", {})
    monkeypatch.setattr(cal, "_LISTED_ON", None)
    today = datetime.now(IST).date()
    exp = date(today.year + 1, 3, 3)
    cal.register_listed_contracts({"NIFTY": {exp: 40}}, today)
    assert get_instrument_spec("NIFTY", exp).lot_size == 40
    assert _dates("NIFTY", datetime.now(IST), 4) == [exp]


def test_new_default_holidays_survive_an_old_saved_list() -> None:
    legacy = [d for d in DEFAULT_HOLIDAYS if d[:4] in ("2025", "2026") and d != "2026-05-01"]
    svc = MarketScheduleService()
    svc.restore_saved({"holidays": [*legacy, "2026-07-07"]})
    assert date(2027, 1, 26) in svc.holidays  # shipped later, must still arrive
    assert date(2026, 7, 7) in svc.holidays  # user's own addition kept
    assert date(2026, 5, 1) not in svc.holidays  # user's removal kept
