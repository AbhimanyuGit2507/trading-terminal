"""Turns order fills into trades: what was opened, when it was closed and what it made.

Fills come from Dhan's own trade history (everything in the account, including orders placed in
the Dhan app) or from this app's paper orders. Legs opened together count as one trade, so the
winning and losing sides of a spread are never mistaken for a win and a loss. What is opened after
everything was closed is a new trade, however soon: limits on trades and losses count on it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Literal

from app.core.calendar import get_instrument_spec, trading_ends
from app.core.contracts import ParsedContractId, is_index, parse_contract_id
from app.quant.charges import estimate_leg_charges

OPENED_TOGETHER = timedelta(minutes=2)

Status = Literal["OPEN", "CLOSED", "UNKNOWN"]
IndexCloses = Mapping[tuple[str, date], float]


@dataclass(frozen=True, slots=True)
class Fill:
    contract_id: str
    side: Literal["BUY", "SELL"]
    quantity: int
    price: float
    at: datetime  # IST
    charges: float | None = None  # what the broker charged; None = estimate it
    settled: bool = False  # expired rather than traded


@dataclass(frozen=True, slots=True)
class Exit:
    """Part or all of a leg being closed, and what that part made."""

    at: datetime
    quantity: int
    value: float
    gross: float
    fees: float  # for closing it, plus its share of the fees for opening it

    @property
    def net(self) -> float:
        return self.gross - self.fees


@dataclass(slots=True)
class Leg:
    contract_id: str
    symbol: str
    option_type: str
    strike: float | None
    expiry: date
    side: Literal["BUY", "SELL"]
    lot_size: int
    opened_at: datetime
    first_quantity: int = 0  # bought or sold within the first two minutes
    quantity: int = 0  # everything bought or sold to open
    entry_value: float = 0.0
    charges: float = 0.0
    exits: list[Exit] = field(default_factory=list)
    open_cost: float = 0.0  # what the part still open was opened for
    open_fees: float = 0.0
    closed_at: datetime | None = None
    status: Status = "OPEN"
    added_at_loss: bool = False
    expired: bool = False

    @property
    def closed_quantity(self) -> int:
        return sum(e.quantity for e in self.exits)

    @property
    def open_quantity(self) -> int:
        return self.quantity - self.closed_quantity

    @property
    def entry_price(self) -> float:
        return self.entry_value / self.quantity

    @property
    def exit_price(self) -> float | None:
        closed = self.closed_quantity
        return sum(e.value for e in self.exits) / closed if closed else None

    @property
    def gross(self) -> float:
        return sum(e.gross for e in self.exits)

    @property
    def lots(self) -> float:
        return self.quantity / self.lot_size

    def add(self, price: float, quantity: int, fees: float) -> None:
        self.quantity += quantity
        self.entry_value += price * quantity
        self.open_cost += price * quantity
        self.charges += fees
        self.open_fees += fees

    def reduce(self, at: datetime, price: float, quantity: int, fees: float) -> None:
        """Close some of it at the average price of what is open."""
        share = quantity / self.open_quantity
        cost, opening_fees = self.open_cost * share, self.open_fees * share
        moved = price * quantity - cost
        self.open_cost -= cost
        self.open_fees -= opening_fees
        self.charges += fees
        self.exits.append(
            Exit(at, quantity, price * quantity, moved if self.side == "BUY" else -moved, fees + opening_fees)
        )


@dataclass(slots=True)
class Trade:
    symbol: str
    legs: list[Leg] = field(default_factory=list)

    @property
    def opened_at(self) -> datetime:
        return self.legs[0].opened_at

    @property
    def closed_at(self) -> datetime | None:
        if self.status != "CLOSED":
            return None
        return max(leg.closed_at for leg in self.legs if leg.closed_at is not None)

    @property
    def status(self) -> Status:
        states = {leg.status for leg in self.legs}
        if "UNKNOWN" in states:
            return "UNKNOWN"
        return "OPEN" if "OPEN" in states else "CLOSED"

    @property
    def gross(self) -> float:
        return round(sum(leg.gross for leg in self.legs), 2)

    @property
    def charges(self) -> float:
        return round(sum(leg.charges for leg in self.legs), 2)

    @property
    def net(self) -> float:
        return round(self.gross - self.charges, 2)

    def exits_on(self, day: date) -> list[Exit]:
        return [e for leg in self.legs for e in leg.exits if e.at.date() == day]

    @property
    def size(self) -> float:
        """Lots of the largest leg, which is how traders describe the size of a spread."""
        return max(leg.lots for leg in self.legs)


def _charges(fill: Fill, quantity: int) -> float:
    if fill.charges is not None:
        return fill.charges * quantity / fill.quantity
    contract = parse_contract_id(fill.contract_id)
    whole = estimate_leg_charges(
        fill.price,
        fill.quantity,
        fill.side,
        contract.kind,  # type: ignore[arg-type]
        exchange="BSE_FNO" if contract.exchange == "BSE_FNO" else "NSE_FNO",
        on_date=fill.at.date(),
        settled=fill.settled,
        delivered_at=_delivered_at(contract, fill) if fill.settled and not is_index(contract.symbol) else 0.0,
    ).total
    return whole * quantity / fill.quantity


def _delivered_at(contract: ParsedContractId, fill: Fill) -> float:
    """What each share changes hands for when a stock contract is held to its end. 0: nothing is delivered."""
    if contract.strike is None:
        return fill.price
    return contract.strike if fill.price > 0 else 0.0


def _new_leg(fill: Fill) -> Leg:
    contract = parse_contract_id(fill.contract_id)
    if contract.expiry is None:
        raise ValueError(f"{fill.contract_id} is not a futures or options contract")
    return Leg(
        contract_id=fill.contract_id,
        symbol=contract.symbol,
        option_type=contract.kind,
        strike=contract.strike,
        expiry=contract.expiry,
        side=fill.side,
        lot_size=get_instrument_spec(contract.symbol, contract.expiry).lot_size,
        opened_at=fill.at,
    )


def _legs_of_contract(fills: list[Fill]) -> list[Leg]:
    legs: list[Leg] = []
    leg: Leg | None = None
    for fill in fills:
        left = fill.quantity
        while left > 0:
            if leg is None:
                leg = _new_leg(fill)
                legs.append(leg)
            if fill.side == leg.side:
                worse = (
                    fill.price < leg.entry_price if leg.side == "BUY" else fill.price > leg.entry_price
                ) if leg.quantity else False
                together = fill.at - leg.opened_at <= OPENED_TOGETHER
                leg.added_at_loss |= worse and not together
                if together:
                    leg.first_quantity += left
                leg.add(fill.price, left, _charges(fill, left))
                break
            take = min(left, leg.open_quantity)
            leg.reduce(fill.at, fill.price, take, _charges(fill, take))
            left -= take
            if leg.open_quantity == 0:
                leg.closed_at = fill.at
                leg.status = "CLOSED"
                leg.expired = fill.settled
                leg = None
    return legs


def _settle(leg: Leg, closes: IndexCloses, now: datetime) -> None:
    """Close what was held to expiry, once the index close that decides its value is known."""
    end = trading_ends(leg.symbol, leg.expiry)
    if leg.status != "OPEN" or now <= end:
        return
    index_close = closes.get((leg.symbol, leg.expiry))
    if index_close is None:
        leg.status = "UNKNOWN"
        return
    if leg.option_type == "FUT" or leg.strike is None:
        value = index_close
    elif leg.option_type == "CE":
        value = max(index_close - leg.strike, 0.0)
    else:
        value = max(leg.strike - index_close, 0.0)
    left = leg.open_quantity
    side: Literal["BUY", "SELL"] = "SELL" if leg.side == "BUY" else "BUY"
    fees = _charges(Fill(leg.contract_id, side, left, value, end, settled=True), left)
    leg.reduce(end, value, left, fees)
    leg.closed_at, leg.status, leg.expired = end, "CLOSED", True


def build_trades(fills: Iterable[Fill], closes: IndexCloses, now: datetime) -> list[Trade]:
    """Every trade in the fills, oldest first."""
    by_contract: dict[str, list[Fill]] = defaultdict(list)
    for fill in sorted(fills, key=lambda f: f.at):
        by_contract[fill.contract_id].append(fill)
    legs = [leg for group in by_contract.values() for leg in _legs_of_contract(group)]
    trades: list[Trade] = []
    latest: dict[str, Trade] = {}
    for leg in sorted(legs, key=lambda x: x.opened_at):
        _settle(leg, closes, now)
        trade = latest.get(leg.symbol)
        over = trade is not None and trade.closed_at is not None and trade.closed_at <= leg.opened_at
        if trade is None or over or leg.opened_at - trade.opened_at > OPENED_TOGETHER:
            trade = latest[leg.symbol] = Trade(leg.symbol)
            trades.append(trade)
        trade.legs.append(leg)
    return sorted(trades, key=lambda t: t.opened_at)
