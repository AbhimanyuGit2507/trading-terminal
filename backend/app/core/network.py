"""Calls to Dhan, through the fixed-IP service when one is set up.

Dhan wants the fixed IP only for orders. Prices, logins and lists must not stop when the service ends or is
down: on 30 December 2026 that took away all prices and, a day later, the login.
"""

from __future__ import annotations

import logging
import ssl
import time
from functools import lru_cache
from typing import Any

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_TRY_AGAIN_S = 300.0  # how long the service is left alone after it did not answer
_down_until = 0.0
_CONNECT_S = 4.0  # a service that is there answers in well under a second


def get_egress_proxy_url() -> str | None:
    """Return the resolved static egress proxy URL, or None for direct connection."""
    return get_settings().resolved_egress_proxy_url()


@lru_cache
def _tls() -> ssl.SSLContext:
    """Loading the certificates takes most of the time of a call, so it is done once."""
    return httpx.create_ssl_context()


def proxy_is_down() -> bool:
    return time.monotonic() < _down_until


def proxy_failed(why: str) -> None:
    global _down_until
    if not proxy_is_down():
        logger.warning("The fixed-IP service does not answer (%s). Prices and logins go without it; orders can't.", why)
    _down_until = time.monotonic() + _TRY_AGAIN_S


def proxy_works() -> None:
    global _down_until
    _down_until = 0.0


class _FixedIpOrDirect(httpx.AsyncBaseTransport):
    """Through the fixed IP; without it when the service can't be reached and the request needs none.

    Changing something at Dhan (an order) always goes through the fixed IP. Only a request that never left is
    repeated, so nothing can arrive twice.
    """

    def __init__(self, proxy: str, verify: ssl.SSLContext, orders: bool) -> None:
        self._fixed = httpx.AsyncHTTPTransport(proxy=proxy, verify=verify)
        self._direct = httpx.AsyncHTTPTransport(verify=verify)
        self._orders = orders

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._orders and request.method != "GET":
            response = await self._fixed.handle_async_request(request)
            proxy_works()
            return response
        if proxy_is_down():
            return await self._direct.handle_async_request(request)
        wait = request.extensions.get("timeout") or {}
        request.extensions = {**request.extensions, "timeout": {**wait, "connect": min(wait.get("connect") or _CONNECT_S, _CONNECT_S)}}
        try:
            response = await self._fixed.handle_async_request(request)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError) as exc:
            proxy_failed(exc.__class__.__name__)
            request.extensions = {**request.extensions, "timeout": wait}
            return await self._direct.handle_async_request(request)
        proxy_works()
        return response

    async def aclose(self) -> None:
        await self._fixed.aclose()
        await self._direct.aclose()


def create_dhan_httpx_client(*, orders: bool = False, strict: bool = False, **kwargs: Any) -> httpx.AsyncClient:
    """A client for Dhan. `orders`: anything but a GET needs the fixed IP. `strict`: never without it."""
    proxy = get_egress_proxy_url()
    verify = kwargs.setdefault("verify", _tls())
    if proxy and "proxy" not in kwargs and "transport" not in kwargs:
        if strict:
            kwargs["proxy"] = proxy
        else:
            kwargs["transport"] = _FixedIpOrDirect(proxy, verify, orders)
    return httpx.AsyncClient(**kwargs)
