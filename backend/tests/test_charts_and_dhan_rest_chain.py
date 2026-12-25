"""Tests for DhanHQ live REST Option Chain, analytics summary, and Rolling Straddle chart."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.core.calendar import IST, get_expiries
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.quant.mock_chain import compute_chain_analytics
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster


@pytest.mark.asyncio
async def test_dhan_rest_option_chain_and_stockmock_summary(tmp_path: Path) -> None:
    mgr = DhanTokenManager()
    mgr.client_id = "11009988"
    mgr.access_token = "live-jwt-tok"
    mgr.expires_at = datetime.now(UTC) + timedelta(hours=12)

    master = DhanScripMaster(tmp_path / "scrip.csv")
    near, following = (e.expiry_date for e in get_expiries("NIFTY", datetime.now(IST), count=2))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/optionchain/expirylist":
            return httpx.Response(200, json={"data": [near.isoformat(), following.isoformat()]})
        if request.url.path == "/v2/optionchain":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "last_price": 24360.0,
                        "oc": {
                            "24300.000000": {
                                "ce": {"last_price": 170.0, "top_bid_price": 169.5, "top_ask_price": 170.5, "oi": 150000, "previous_oi": 120000, "implied_volatility": 13.8, "greeks": {"delta": 0.62}},
                                "pe": {"last_price": 90.0, "top_bid_price": 89.5, "top_ask_price": 90.5, "oi": 300000, "previous_oi": 240000, "implied_volatility": 14.4, "greeks": {"delta": -0.38}},
                            },
                            "24350.000000": {
                                "ce": {"last_price": 135.0, "top_bid_price": 134.5, "top_ask_price": 135.5, "oi": 250000, "previous_oi": 200000, "implied_volatility": 13.5, "greeks": {"delta": 0.52}},
                                "pe": {"last_price": 115.0, "top_bid_price": 114.5, "top_ask_price": 115.5, "oi": 260000, "previous_oi": 210000, "implied_volatility": 14.1, "greeks": {"delta": -0.48}},
                            },
                            "24400.000000": {
                                "ce": {"last_price": 102.0, "top_bid_price": 101.5, "top_ask_price": 102.5, "oi": 400000, "previous_oi": 310000, "implied_volatility": 13.4, "greeks": {"delta": 0.41}},
                                "pe": {"last_price": 142.0, "top_bid_price": 141.5, "top_ask_price": 142.5, "oi": 120000, "previous_oi": 100000, "implied_volatility": 14.0, "greeks": {"delta": -0.59}},
                            },
                        },
                    }
                },
            )
        if request.url.path == "/v2/charts/intraday":
            return httpx.Response(200, json={"open": [24310.0, 24320.0]})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DhanLiveMarketProvider(
            token_manager=mgr,
            scrip_master=master,
            mock_fallback=None,
            parquet_provider=None,
            http_client=client,
        )
        chain, expiries = await provider.get_option_chain("NIFTY", expiry=near)
        assert expiries[0].expiry_date == near
        assert chain.spot == 24360.0
        assert chain.day_open == 24310.0
        assert len(chain.rows) == 3

        summary = compute_chain_analytics(
            rows=chain.rows,
            spot=chain.spot,
            futures_price=chain.futures_price,
            forward_price=chain.forward_price,
            atm_strike=24350.0,
            strike_step=50,
            day_open=chain.day_open,
        )
        assert summary.spot_change == 50.0
        assert summary.straddle_premium == 250.0
        assert summary.total_call_oi == 800000
        assert summary.total_put_oi == 680000
        assert summary.total_call_oi_change == 170000
        assert summary.pcr == 0.85
        assert summary.max_pain == 24350.0


@pytest.mark.asyncio
async def test_disconnected_auto_mode_returns_empty_chain_without_dummy_data(tmp_path: Path) -> None:
    mgr = DhanTokenManager()
    master = DhanScripMaster(tmp_path / "scrip.csv")
    provider = DhanLiveMarketProvider(
        token_manager=mgr,
        scrip_master=master,
        mock_fallback=None,
        parquet_provider=None,
    )
    chain, expiries = await provider.get_option_chain("NIFTY")
    assert provider.feed_status == "MOCK_FALLBACK" or provider.feed_status == "DISCONNECTED"
    assert chain.rows == []
    assert chain.spot == 0.0
    assert len(expiries) > 0


def test_simulator_ingest_endpoint_calls_ingest_symbol_and_preserves_cors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient

    from app.api.deps import get_historical_provider, get_token_manager
    from app.main import app
    from app.providers.parquet_hist import ParquetHistoricalProvider
    from app.services.historical_ingestor import DhanRollingOptionIngestor, IngestionStats

    mgr = DhanTokenManager()
    mgr.client_id = "1107953419"
    mgr.access_token = "live-jwt-tok"
    mgr.expires_at = datetime.now(UTC) + timedelta(hours=12)

    called: dict[str, object] = {}

    async def _fake_ingest_symbol(
        self: DhanRollingOptionIngestor,
        symbol: str,
        from_date: date,
        to_date: date,
        strikes_each_side: int = 15,
        expiry_flag: str = "WEEK",
    ) -> IngestionStats:
        called.update(
            {
                "symbol": symbol,
                "from_date": from_date,
                "to_date": to_date,
                "strikes_each_side": strikes_each_side,
                "expiry_flag": expiry_flag,
            }
        )
        return IngestionStats(
            symbol=symbol,
            bars_written=620,
            files_written=1,
            iv_backfilled=10,
            requests_made=42,
        )

    monkeypatch.setattr(DhanRollingOptionIngestor, "ingest_symbol", _fake_ingest_symbol)
    app.dependency_overrides[get_token_manager] = lambda: mgr
    app.dependency_overrides[get_historical_provider] = lambda: ParquetHistoricalProvider(tmp_path)

    try:
        client = TestClient(app)
        res = client.post(
            "/api/v1/simulator/ingest",
            headers={"Origin": "http://localhost:3000"},
            json={
                "symbol": "SENSEX",
                "from_date": "2026-10-30",
                "to_date": "2026-11-29",
                "expiry_flag": "WEEK",
            },
        )
        assert res.status_code == 200
        assert res.headers.get("access-control-allow-origin") == "http://localhost:3000"
        body = res.json()
        assert body["bars_written"] == 620
        assert called["symbol"] == "SENSEX"
        assert called["strikes_each_side"] == 10
    finally:
        app.dependency_overrides.clear()


