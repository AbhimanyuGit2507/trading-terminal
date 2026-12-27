"""The at-the-money strike follows the price it is asked for: spot, future or synthetic future."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.core.calendar import IST, future_contract_for
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.quant.black76 import nearest_strike
from app.quant.mock_chain import MockChainData, compute_chain_analytics
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions
from tests.test_default_expiry import _set_clock

# SENSEX as stored on 24 Dec 2026: spot is nearest 82100, but call and put cost about the same at 82200.
SPOT = 82121.24
PRICES = {82000.0: (605.05, 442.6), 82100.0: (562.1, 483.05), 82200.0: (508.3, 546.05), 82300.0: (465.0, 599.8)}
EXPIRY = date(2026, 12, 31)
CLOSE = datetime(2026, 12, 24, 15, 29)
SUNDAY = datetime(2026, 12, 27, 20, 0)


def _summary(chain: MockChainData) -> tuple[float, float, float, float]:
    s = compute_chain_analytics(
        rows=chain.rows, spot=chain.spot, futures_price=chain.futures_price, forward_price=chain.forward_price,
        atm_strike=chain.atm_strike, day_open=chain.day_open,
    )
    return chain.atm_strike, s.atm_strike_fut, s.atm_strike_synth, s.straddle_premium


def _store(folder: Path) -> ParquetHistoricalProvider:
    write_parquet_partitions(folder, [
        HistoricalOptionBar(CLOSE, "SENSEX", EXPIRY, k, side, px, px, px, px, 10, 10, 0.14, SPOT, 0.0)
        for k, both in PRICES.items() for side, px in zip(("CE", "PE"), both, strict=True)
    ])
    return ParquetHistoricalProvider(folder)


def test_nearest_strike() -> None:
    assert nearest_strike([82100, 82200], 82121.24) == 82100
    assert nearest_strike([82100, 82200], 0) == 0 and nearest_strike([], 100) == 0


async def test_stored_prices_keep_the_three_apart(tmp_path: Path) -> None:
    chain, _ = await _store(tmp_path).get_option_chain("SENSEX", as_of=CLOSE.replace(tzinfo=IST))
    spot, future, synthetic, straddle = _summary(chain)
    assert (spot, synthetic) == (82100, 82200)
    assert future == 0  # no future is stored, and another price must not stand in for it
    assert straddle == round(562.1 + 483.05, 2)  # of the strike at the money, not of the synthetic one


@pytest.mark.parametrize("works", [True, False])
async def test_the_future_shows_its_last_price_while_the_market_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    _set_clock(monkeypatch, SUNDAY)
    tokens = DhanTokenManager()
    tokens.client_id, tokens.access_token = "1", "t"
    tokens.expires_at = datetime.now(UTC) + timedelta(hours=5)
    master = DhanScripMaster(tmp_path / "s.csv")
    master.contract_to_dhan[future_contract_for("SENSEX", EXPIRY)] = ("BSE_FNO", "777")
    asked: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        if request.url.path.endswith("charts/intraday") and "FUTIDX" in body:
            asked.append(body)
            if works:
                return httpx.Response(200, json={"close": [82300.0, 82271.5]})
        return httpx.Response(502)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        provider = DhanLiveMarketProvider(tokens, master, None, _store(tmp_path / "p"), http_client=client)
        for _ in range(3):
            chain, _unused = await provider.get_option_chain("SENSEX")
        frame = await provider.build_tick_frame("SENSEX", None, [])
    assert len(asked) == 1 and "777" in asked[0] and "2026-12-24" in asked[0]
    price, strike = (82271.5, 82300) if works else (0, 0)
    assert (chain.futures_price, frame.futures_price) == (price, price)
    assert _summary(chain)[:3] == (82100, strike, 82200)
