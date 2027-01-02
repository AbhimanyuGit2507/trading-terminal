"""Prices and logins go on without the fixed-IP service. Orders never do."""

from __future__ import annotations

import httpx
import pytest

from app.core import network


class _Way(httpx.AsyncBaseTransport):
    def __init__(self, fails: type[Exception] | None = None) -> None:
        self.fails, self.seen = fails, 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.seen += 1
        if self.fails is not None:
            raise self.fails("no way through")
        return httpx.Response(200, text="ok")


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(network, "get_egress_proxy_url", lambda: "http://127.0.0.1:9")
    network.proxy_works()
    yield  # type: ignore[misc]
    network.proxy_works()


def _client(orders: bool, fails: type[Exception] | None) -> tuple[httpx.AsyncClient, _Way, _Way]:
    client = network.create_dhan_httpx_client(orders=orders, timeout=5.0)
    fixed, direct = _Way(fails), _Way()
    client._transport._fixed, client._transport._direct = fixed, direct  # type: ignore[attr-defined]
    return client, fixed, direct


@pytest.mark.parametrize("fails", [httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError])
async def test_prices_go_on_without_the_service(fails: type[Exception]) -> None:
    client, fixed, direct = _client(False, fails)
    assert (await client.post("https://x.test/quote")).text == "ok" and (fixed.seen, direct.seen) == (1, 1)
    assert network.proxy_is_down()
    await client.get("https://x.test/quote")
    assert (fixed.seen, direct.seen) == (1, 2)  # not asked again for a while


async def test_an_order_never_goes_another_way() -> None:
    client, _, direct = _client(True, httpx.ConnectError)
    with pytest.raises(httpx.ConnectError):
        await client.post("https://x.test/orders")
    assert (await client.get("https://x.test/orders")).text == "ok"
    with pytest.raises(httpx.ConnectError):  # also while the service counts as down
        await client.delete("https://x.test/orders/1")
    assert direct.seen == 1


async def test_a_request_that_may_have_arrived_is_not_repeated() -> None:
    client, _, direct = _client(False, httpx.ReadTimeout)
    with pytest.raises(httpx.ReadTimeout):
        await client.get("https://x.test/renew")
    assert direct.seen == 0 and not network.proxy_is_down()


async def test_the_ip_check_is_never_answered_by_another_way() -> None:
    client = network.create_dhan_httpx_client(strict=True, timeout=1.0)
    with pytest.raises(httpx.ConnectError):
        await client.get("https://x.test/ip")
