"""The live screens open on an expiry that still trades, also when prices are from the last session."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.core import calendar
from app.core.calendar import IST
from app.core.contracts import build_option_contract_id
from app.providers import dhan_ws
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.services import market_schedule
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions

DEC_24, DEC_29, DEC_31 = date(2026, 12, 24), date(2026, 12, 29), date(2026, 12, 31)
LAST_BAR = datetime(2026, 12, 24, 15, 29)

CASES = [
    # Thursday 24 Dec was SENSEX's expiry, Friday 25 Dec a holiday.
    ("SENSEX", datetime(2026, 12, 24, 15, 0), DEC_24),
    ("SENSEX", datetime(2026, 12, 24, 15, 30), DEC_24),
    ("SENSEX", datetime(2026, 12, 24, 18, 0), DEC_31),
    ("SENSEX", datetime(2026, 12, 25, 11, 0), DEC_31),
    ("SENSEX", datetime(2026, 12, 26, 20, 0), DEC_31),
    ("SENSEX", datetime(2026, 12, 28, 8, 0), DEC_31),
    ("NIFTY", datetime(2026, 12, 26, 20, 0), DEC_29),
    ("NIFTY", datetime(2026, 12, 29, 12, 0), DEC_29),
    ("NIFTY", datetime(2026, 12, 29, 18, 0), date(2027, 1, 5)),
    ("NIFTY", datetime(2026, 12, 30, 8, 0), date(2027, 1, 5)),
    # 26 Jan 2027 is a holiday, so the January monthlies expire a day early.
    ("BANKNIFTY", datetime(2026, 12, 29, 18, 0), date(2027, 1, 25)),
    ("FINNIFTY", datetime(2026, 12, 30, 8, 0), date(2027, 1, 25)),
]


def _old_expiry(symbol: str) -> date:
    return DEC_24 if symbol == "SENSEX" else DEC_29


def _set_clock(monkeypatch: pytest.MonkeyPatch, at: datetime) -> None:
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def,override]
            moment = at.replace(tzinfo=IST)
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    monkeypatch.setattr(dhan_ws, "datetime", Clock)
    monkeypatch.setattr(market_schedule, "datetime", Clock)
    monkeypatch.setattr(calendar, "_LISTED_ON", None)


def _bars(symbol: str, expiry: date, price: float) -> list[HistoricalOptionBar]:
    return [
        HistoricalOptionBar(
            LAST_BAR, symbol, expiry, 85000.0, side, price, price, price, price, 10, 10, 0.14, 85010.0, 0.0
        )
        for side in ("CE", "PE")
    ]


def _offline(tmp_path: Path) -> DhanLiveMarketProvider:
    return DhanLiveMarketProvider(
        DhanTokenManager(), DhanScripMaster(tmp_path / "s.csv"), None, ParquetHistoricalProvider(tmp_path / "p")
    )


@pytest.mark.parametrize(("symbol", "at", "expected"), CASES)
async def test_opens_on_the_next_valid_expiry_while_dhan_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symbol: str, at: datetime, expected: date
) -> None:
    _set_clock(monkeypatch, at)
    provider = _offline(tmp_path)
    for stored in (False, True):
        if stored:
            bars = [bar for exp in {_old_expiry(symbol), expected} for bar in _bars(symbol, exp, 400.0)]
            write_parquet_partitions(tmp_path / "p", bars)
        chain, expiries = await provider.get_option_chain(symbol)
        assert (chain.expiry, expiries[0].expiry_date) == (expected, expected)
        assert (await provider.build_tick_frame(symbol, None, [])).chain_expiry == expected  # type: ignore[arg-type]
    assert chain.rows[0].ce_ltp > 0


@pytest.mark.parametrize(("symbol", "at", "expected"), CASES)
async def test_opens_on_the_next_valid_expiry_while_dhan_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symbol: str, at: datetime, expected: date
) -> None:
    _set_clock(monkeypatch, at)
    tokens = DhanTokenManager()
    tokens.client_id, tokens.access_token = "1", "t"
    tokens.expires_at = datetime.now(UTC) + timedelta(hours=5)
    listed = sorted({_old_expiry(symbol), expected})  # Dhan may still list an expiry that is over

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("expirylist"):
            return httpx.Response(200, json={"data": [d.isoformat() for d in listed]})
        if request.url.path.endswith("optionchain"):
            side = {"last_price": 100.0, "top_bid_price": 99.0, "top_ask_price": 101.0, "oi": 10}
            return httpx.Response(200, json={"data": {"last_price": 85000.0, "oc": {"85000": {"ce": side, "pe": side}}}})
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        provider = DhanLiveMarketProvider(tokens, DhanScripMaster(tmp_path / "s.csv"), http_client=client)
        # Pricing an open position of the old expiry must not bring that expiry back into the list.
        exchange = calendar.get_instrument_spec(symbol).exchange
        await provider.get_contract_quotes(
            [build_option_contract_id(exchange, symbol, _old_expiry(symbol), 85000, "CE")]
        )
        chain, expiries = await provider.get_option_chain(symbol)
        assert (chain.expiry, expiries[0].expiry_date) == (expected, expected)
        assert expiries[0].dte == (expected - at.date()).days
        assert (await provider.build_tick_frame(symbol, None, [])).chain_expiry == expected  # type: ignore[arg-type]


async def test_a_replay_of_the_expiry_day_still_shows_that_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_clock(monkeypatch, datetime(2026, 12, 26, 20, 0))
    write_parquet_partitions(tmp_path / "p", _bars("SENSEX", DEC_24, 5.0) + _bars("SENSEX", DEC_31, 400.0))
    replay = LAST_BAR.replace(tzinfo=IST)
    history = ParquetHistoricalProvider(tmp_path / "p")
    for provider in (history, _offline(tmp_path)):
        chain, expiries = await provider.get_option_chain("SENSEX", as_of=replay)
        assert chain.expiry == expiries[0].expiry_date == DEC_24
        assert chain.rows[0].ce_ltp == 5.0
