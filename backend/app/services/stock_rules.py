"""What a stock contract does not allow, and an index contract does. Exits never come here."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from app.core.contracts import contract_name, is_index, parse_contract_id
from app.core.stocks import is_banned


def why_refused(legs: Iterable[tuple[str, str | None]], now: datetime) -> str | None:
    """Why the exchange or Dhan would not open these positions, given as (contract, product type)."""
    for contract_id, product in legs:
        contract = parse_contract_id(contract_id)
        if is_index(contract.symbol) or contract.expiry is None:
            continue
        if is_banned(contract.symbol, now.date()):
            return (
                f"{contract.symbol} is on NSE's ban list today: too many contracts are open. Positions can only be "
                "closed until it is off the list."
            )
        if contract.expiry != now.date():
            continue
        if contract.kind != "FUT":
            return (
                f"{contract_name(contract_id)} expires today. Dhan takes no new stock option positions on that day, "
                "because what is left open turns into buying or selling the shares."
            )
        if product != "INTRADAY":
            return (
                f"{contract_name(contract_id)} expires today, so Dhan takes only intraday trades in it."
            )
    return None
