"""Lets several parts of the server keep prices streamed, where the price feed knows only one list."""

from __future__ import annotations

from typing import Any

from app.providers.base import MarketDataProvider


class StreamOwners:
    def __init__(self, market: MarketDataProvider) -> None:
        self._market = market
        self._wanted: dict[str, set[str]] = {}

    def keep(self, owner: str, contract_ids: set[str]) -> None:
        self._wanted[owner] = set(contract_ids)
        self._market.keep_streaming(set().union(*self._wanted.values()))

    def view(self, owner: str) -> MarketDataProvider:
        """The price feed for one owner: its `keep_streaming` leaves the contracts of the others alone."""
        return _OwnersFeed(self, owner)  # type: ignore[return-value]


class _OwnersFeed:
    def __init__(self, owners: StreamOwners, owner: str) -> None:
        self._owners, self._owner = owners, owner

    def keep_streaming(self, contract_ids: set[str]) -> None:
        self._owners.keep(self._owner, contract_ids)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._owners._market, name)
