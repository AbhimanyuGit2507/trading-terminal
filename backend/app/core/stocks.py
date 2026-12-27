"""Shares with options on NSE: company, tick, freeze limit, and the lot size of each expiry.

Nothing here is a fixed rule: exchanges change lots, ticks and strikes stock by stock. The shipped
table is where the app starts from, and Dhan's daily instrument list keeps it current.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from pathlib import Path
from typing import Any

_SHIPPED = Path(__file__).resolve().parent.parent / "data" / "fno_stocks.csv"
_UNKNOWN_FREEZE_LOTS = 15  # below the smallest limit NSE has given any stock (18 lots)


@dataclass(slots=True)
class Stock:
    symbol: str
    name: str
    industry: str
    security_id: str  # Dhan's number for the share on NSE
    tick_size: float  # of its options
    future_tick: float  # often coarser
    freeze_qty: int  # 0: not known
    strike_step: float = 0.0  # usual gap near the price; the listed strikes decide, never this
    lots: dict[date, int] = field(default_factory=dict)
    listed: bool = True  # False once NSE stopped its options

    def lot_for(self, expiry: date) -> int:
        """The lot of this expiry, or of the listed expiry nearest to it when asked about another day."""
        if expiry in self.lots:
            return self.lots[expiry]
        later = [d for d in self.lots if d > expiry]
        nearest = min(later) if later else max(self.lots, default=None)
        return self.lots[nearest] if nearest is not None else 1

    def freeze_for(self, expiry: date) -> int:
        return self.freeze_qty or _UNKNOWN_FREEZE_LOTS * self.lot_for(expiry)


def _shipped() -> dict[str, Stock]:
    with _SHIPPED.open(encoding="utf-8", newline="") as fh:
        return {
            row["symbol"]: Stock(
                symbol=row["symbol"],
                name=row["name"],
                industry=row["industry"],
                security_id=row["security_id"],
                tick_size=float(row["tick_size"]),
                future_tick=float(row["future_tick"]),
                freeze_qty=int(row["freeze_qty"]),
                lots={
                    date.fromisoformat(day): int(lot)
                    for day, lot in (pair.split("=") for pair in row["lots"].split())
                },
            )
            for row in csv.DictReader(fh)
        }


_STOCKS: dict[str, Stock] = _shipped()
_current = False  # Dhan's list has been read since the start


def find_stock(symbol: str) -> Stock | None:
    return _STOCKS.get(symbol.upper())


def listed_stocks() -> list[Stock]:
    return sorted((s for s in _STOCKS.values() if s.listed), key=lambda s: s.symbol)


def register_listed_stocks(current: Mapping[str, Stock]) -> None:
    """Take over Dhan's list of today. Lots of earlier expiries stay known, for trades made in them."""
    global _current
    _current = True
    for symbol, new in current.items():
        old = _STOCKS.get(symbol)
        if old is not None:
            new.industry = new.industry or old.industry
            new.freeze_qty = new.freeze_qty or old.freeze_qty
            new.lots = {**old.lots, **new.lots}
        _STOCKS[symbol] = new
    for symbol, stock in _STOCKS.items():
        stock.listed = symbol in current


_banned: tuple[date | None, frozenset[str]] = (None, frozenset())


def set_ban_list(day: date | None, symbols: Iterable[str]) -> None:
    """The stocks in which NSE allows no new positions on this day."""
    global _banned
    _banned = (day, frozenset(symbols))


def ban_list() -> tuple[date | None, frozenset[str]]:
    return _banned


def is_banned(symbol: str, on: date) -> bool:
    """As far as the list for that day is known."""
    return _banned[0] == on and symbol.upper() in _banned[1]


def set_freeze_limits(limits: Mapping[str, int]) -> None:
    for symbol, limit in limits.items():
        if (stock := _STOCKS.get(symbol)) is not None and limit > 0:
            stock.freeze_qty = limit


def to_saved() -> dict[str, Any]:
    """Everything known so far. Kept across restarts, so that a trade in a stock that has left stays readable."""
    return {
        s.symbol: {**asdict(s), "lots": {d.isoformat(): lot for d, lot in sorted(s.lots.items())}}
        for s in _STOCKS.values()
    }


def restore_saved(saved: Mapping[str, Any]) -> None:
    """Bring back what earlier days taught. Today's list, if it was read already, counts more."""
    known = {f.name for f in fields(Stock)}
    for symbol, data in saved.items():
        values = {k: v for k, v in data.items() if k in known}
        values["lots"] = {date.fromisoformat(d): int(lot) for d, lot in data["lots"].items()}
        stock, present = Stock(**values), _STOCKS.get(symbol)
        if present is not None and _current:
            present.lots = {**stock.lots, **present.lots}
            present.freeze_qty = present.freeze_qty or stock.freeze_qty
            continue
        if present is not None:
            stock.lots = {**present.lots, **stock.lots}
        stock.listed = stock.listed and not _current
        _STOCKS[symbol] = stock


def add_lots(found: Mapping[str, Mapping[date, int]]) -> None:
    """Lots read from old exchange files. What Dhan listed counts more."""
    for symbol, lots in found.items():
        if (stock := _STOCKS.get(symbol)) is not None:
            stock.lots = {**lots, **stock.lots}
