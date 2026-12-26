"""Tests for single-user Terminal Auth, DB encryption, Postgres SSL URL normalization, and rate limits."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.core.security import AuthRateLimiter, decrypt_secret, encrypt_secret
from app.main import app


def test_normalized_database_url_handles_render_postgres_and_ssl() -> None:
    s = Settings(
        database_url="postgres://user:pass@dpg-12345.oregon-postgres.render.com:5432/tradefastly?sslmode=require"
    )
    url, ssl_req = s.normalized_database_url()
    assert url == "postgresql+asyncpg://user:pass@dpg-12345.oregon-postgres.render.com:5432/tradefastly"
    assert ssl_req is True


def test_comma_separated_cors_origins_env_parses_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("CORS_ORIGINS", "https://tradefastly.vercel.app,http://localhost:3000")
    get_settings.cache_clear()
    try:
        s = get_settings()
        assert s.cors_origins == ["https://tradefastly.vercel.app", "http://localhost:3000"]
    finally:
        get_settings.cache_clear()


def test_secret_encryption_roundtrip_and_tamper_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("TERMINAL_ACCESS_KEY", "super-secret-passcode-123")
    get_settings.cache_clear()
    try:
        ct = encrypt_secret("dhan-jwt-token-xyz")
        assert ct.startswith("enc:v2:")
        assert "dhan-jwt-token-xyz" not in ct
        assert decrypt_secret(ct) == "dhan-jwt-token-xyz"

        # Tampering ciphertext fails HMAC verification cleanly
        parts = ct.split(":")
        tampered = ":".join(parts[:-1] + ["AAAA" + parts[-1][4:]])
        assert decrypt_secret(tampered) == ""
    finally:
        get_settings.cache_clear()


def test_auth_rate_limiter_blocks_after_threshold() -> None:
    rl = AuthRateLimiter(max_failures=3, window_seconds=60)
    assert rl.is_blocked("1.2.3.4") is False
    rl.record_failure("1.2.3.4")
    rl.record_failure("1.2.3.4")
    assert rl.is_blocked("1.2.3.4") is False
    rl.record_failure("1.2.3.4")
    assert rl.is_blocked("1.2.3.4") is True
    rl.reset("1.2.3.4")
    assert rl.is_blocked("1.2.3.4") is False


async def test_terminal_access_key_enforces_401_and_allows_verified_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("TERMINAL_ACCESS_KEY", "tf-secret-999")
    get_settings.cache_clear()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            health = await client.get("/health")
            assert health.status_code == 200

            st = await client.get("/api/v1/system/auth-status")
            assert st.status_code == 200
            assert st.json()["auth_required"] is True

            unauth = await client.get("/api/v1/market/instruments")
            assert unauth.status_code == 401

            bad = await client.post("/api/v1/system/auth-verify", json={"key": "wrong"})
            assert bad.status_code == 401

            ok_verify = await client.post("/api/v1/system/auth-verify", json={"key": "tf-secret-999"})
            assert ok_verify.status_code == 200
            assert ok_verify.json()["authenticated"] is True

            authed = await client.get(
                "/api/v1/market/instruments",
                headers={"X-Terminal-Key": "tf-secret-999"},
            )
            assert authed.status_code == 200
    finally:
        get_settings.cache_clear()


def test_production_mode_fails_closed_without_terminal_access_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.security import is_auth_required, verify_terminal_key

    get_settings.cache_clear()
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("TERMINAL_ACCESS_KEY", "")
    get_settings.cache_clear()
    try:
        assert is_auth_required() is True
        assert verify_terminal_key("") is False
        assert verify_terminal_key("any-key") is False
        with pytest.raises(ValueError):
            encrypt_secret("dhan-secret")
    finally:
        get_settings.cache_clear()


def test_masked_egress_proxy_url_redacts_credentials_and_malformed_urls() -> None:
    assert (
        Settings(static_egress_proxy_url="http://user:pass@1.2.3.4:8080").masked_egress_proxy_url()
        == "http://user:***@1.2.3.4:8080"
    )
    assert (
        Settings(static_egress_proxy_url="http://secret_token@1.2.3.4:8080").masked_egress_proxy_url()
        == "http://***:***@1.2.3.4:8080"
    )
    assert (
        Settings(static_egress_proxy_url="not a valid ://[url").masked_egress_proxy_url()
        == "[redacted-proxy-url]"
    )


def test_websocket_auth_frame_and_origin_enforcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    get_settings.cache_clear()
    monkeypatch.setenv("TERMINAL_ACCESS_KEY", "ws-secret-42")
    monkeypatch.setenv("CORS_ORIGINS", "https://tradefastly.vercel.app")
    get_settings.cache_clear()
    try:
        with TestClient(app) as client:
            # Disallowed Origin is rejected
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect(
                    "/api/v1/ws/stream",
                    headers={"origin": "https://evil.example.com"},
                ),
            ):
                pass

            # Missing/bad auth frame sends error frame then closes with 4401
            with client.websocket_connect(
                "/api/v1/ws/stream",
                headers={"origin": "https://tradefastly.vercel.app"},
            ) as ws:
                ws.send_json({"action": "auth", "token": "wrong"})
                msg = ws.receive()
                if msg["type"] == "websocket.send":
                    msg = ws.receive()
                assert msg["type"] == "websocket.close"
                assert msg["code"] == 4401

            # Valid auth frame stays open and responds to ping
            with client.websocket_connect(
                "/api/v1/ws/stream",
                headers={"origin": "https://tradefastly.vercel.app"},
            ) as ws:
                ws.send_json({"action": "auth", "token": "ws-secret-42"})
                ws.send_json({"action": "ping"})
                pong = ws.receive_json()
                assert pong["type"] == "pong"
    finally:
        get_settings.cache_clear()


def test_market_schedule_hours_holidays_and_off_hours_freeze() -> None:
    from datetime import date, datetime

    from app.core.calendar import IST
    from app.services.market_schedule import MarketScheduleService

    svc = MarketScheduleService()
    svc.apply_payload(
        {
            "market_open_ist": "09:15",
            "market_close_ist": "15:30",
            "trading_weekdays": [0, 1, 2, 3, 4],
            "holidays": ["2026-12-03"],
            "freeze_off_market_hours": True,
        }
    )

    # 8:18 AM IST is OFF_HOURS
    open_818, reason_818 = svc.is_market_open_at(datetime(2026, 12, 2, 8, 18, tzinfo=IST))
    assert open_818 is False
    assert reason_818 == "OFF_HOURS"

    # 10:00 AM IST on trading day is OPEN
    open_1000, reason_1000 = svc.is_market_open_at(datetime(2026, 12, 2, 10, 0, tzinfo=IST))
    assert open_1000 is True
    assert reason_1000 == "OPEN"

    # Custom holiday 2026-12-03 is HOLIDAY even at 11:00 AM IST
    open_hol, reason_hol = svc.is_market_open_at(datetime(2026, 12, 3, 11, 0, tzinfo=IST))
    assert open_hol is False
    assert reason_hol == "HOLIDAY"

    # Freezing off-hours at 8:18 AM clamps to prior trading day's 15:30 IST close
    frozen = svc.last_session_close_at(datetime(2026, 12, 2, 8, 18, tzinfo=IST))
    assert frozen.date() == date(2026, 12, 1)
    assert frozen.hour == 15 and frozen.minute == 30


def test_get_client_ip_prefers_rightmost_xff() -> None:
    from types import SimpleNamespace

    from app.core.security import get_client_ip

    req = SimpleNamespace(
        headers={"X-Forwarded-For": "1.2.3.4, 10.20.30.40"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    assert get_client_ip(req) == "10.20.30.40"


def test_auto_ingest_and_catchup_no_credentials_clean() -> None:
    import asyncio
    from unittest.mock import MagicMock, patch

    from app.services.market_schedule import run_daily_auto_ingest, run_missed_days_catchup

    fake_mgr = MagicMock()
    fake_mgr.has_live_credentials.return_value = False

    with patch("app.api.deps.get_token_manager", return_value=fake_mgr):
        asyncio.run(run_missed_days_catchup(lookback_trading_days=2))
        res = asyncio.run(run_daily_auto_ingest(force=True))
    assert res["ran"] is False
    assert res["reason"] == "no_credentials"




def test_guesses_by_a_stranger_do_not_lock_the_owner_out(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app import main
    from app.api.v1 import system
    from app.core.security import auth_rate_limiter

    for module in (main, system):
        monkeypatch.setattr(module, "verify_terminal_key", lambda key: key == "right")
    monkeypatch.setattr(main, "is_auth_required", lambda: True)
    client = TestClient(main.app)
    try:
        wrong = [client.post("/api/v1/system/auth-verify", json={"key": f"guess {i}"}) for i in range(20)]
        assert wrong[-1].status_code == 429
        assert client.get("/api/v1/nothing", headers={"X-Terminal-Key": "guess"}).status_code == 429
        assert client.get("/api/v1/nothing", headers={"X-Terminal-Key": "right"}).status_code == 404
        assert client.post("/api/v1/system/auth-verify", json={"key": "right"}).status_code == 200
    finally:
        auth_rate_limiter._failures.clear()
