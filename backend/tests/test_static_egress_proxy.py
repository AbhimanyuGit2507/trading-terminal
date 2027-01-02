"""Tests for Static Egress Proxy configuration, URL masking, HTTP client routing, and /egress-ip."""

from __future__ import annotations

import pytest

from app.api.v1 import system as system_api
from app.core.config import Settings, get_settings
from app.core.network import create_dhan_httpx_client


def test_settings_builds_encoded_proxy_url_and_masks_secret() -> None:
    s = Settings(
        static_egress_proxy_host="ipv6-mumbai.trueip.in",
        static_egress_proxy_port=11308,
        static_egress_proxy_username="u1308_2b8eab4f",
        static_egress_proxy_password="p@ss:word#1/test",
    )
    proxy_url, err = s.egress_proxy_status()
    assert err is None
    assert (
        proxy_url
        == "http://u1308_2b8eab4f:p%40ss%3Aword%231%2Ftest@ipv6-mumbai.trueip.in:11308"
    )
    assert s.masked_egress_proxy_url() == "http://u1308_2b8eab4f:***@ipv6-mumbai.trueip.in:11308"


def test_settings_reports_missing_password_warning() -> None:
    s = Settings(
        static_egress_proxy_host="ipv6-mumbai.trueip.in",
        static_egress_proxy_port=11308,
        static_egress_proxy_username="u1308_2b8eab4f",
        static_egress_proxy_password="",
    )
    proxy_url, err = s.egress_proxy_status()
    assert proxy_url is None
    assert err is not None
    assert "STATIC_EGRESS_PROXY_PASSWORD" in err


def test_settings_rejects_placeholder_proxy_url() -> None:
    s = Settings(
        static_egress_proxy_url="http://u1308_2b8eab4f:••••••@ipv6-mumbai.trueip.in:11308",
    )
    proxy_url, err = s.egress_proxy_status()
    assert proxy_url is None
    assert err is not None


async def test_create_dhan_httpx_client_applies_proxy_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("STATIC_EGRESS_PROXY_URL", "http://user1:secret@127.0.0.1:11308")
    get_settings.cache_clear()
    try:
        async with create_dhan_httpx_client(timeout=5.0) as client:
            assert client._transport._fixed._pool._proxy_url.port == 11308  # type: ignore[attr-defined]
    finally:
        get_settings.cache_clear()


async def test_egress_ip_endpoint_surfaces_missing_proxy_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("STATIC_EGRESS_PROXY_URL", "")
    monkeypatch.setenv("STATIC_EGRESS_PROXY_HOST", "ipv6-mumbai.trueip.in")
    monkeypatch.setenv("STATIC_EGRESS_PROXY_PORT", "11308")
    monkeypatch.setenv("STATIC_EGRESS_PROXY_USERNAME", "u1308_2b8eab4f")
    monkeypatch.setenv("STATIC_EGRESS_PROXY_PASSWORD", "")
    get_settings.cache_clear()
    try:
        resp = await system_api.get_egress_ip()
        assert resp.public_ip is None
        assert resp.provider == "static-egress-proxy"
        assert resp.error is not None
        assert "STATIC_EGRESS_PROXY_PASSWORD" in resp.error
    finally:
        get_settings.cache_clear()

