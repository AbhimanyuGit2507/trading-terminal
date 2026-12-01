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

