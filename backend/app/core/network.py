"""Shared outbound HTTP client helpers supporting optional static egress proxy."""

from __future__ import annotations

import ssl
from functools import lru_cache
from typing import Any

import httpx

from app.core.config import get_settings


def get_egress_proxy_url() -> str | None:
    """Return the resolved static egress proxy URL, or None for direct connection."""
    return get_settings().resolved_egress_proxy_url()


@lru_cache
def _tls() -> ssl.SSLContext:
    """Loading the certificates takes most of the time of a call, so it is done once."""
    return httpx.create_ssl_context()


def create_dhan_httpx_client(**kwargs: Any) -> httpx.AsyncClient:
    """Construct an httpx.AsyncClient routed via static egress proxy when configured."""
    proxy = get_egress_proxy_url()
    if proxy and "proxy" not in kwargs:
        kwargs["proxy"] = proxy
    kwargs.setdefault("verify", _tls())
    return httpx.AsyncClient(**kwargs)

