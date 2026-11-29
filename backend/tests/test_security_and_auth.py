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

