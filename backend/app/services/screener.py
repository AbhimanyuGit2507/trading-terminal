"""Every share with options in one table: live prices from Dhan, size and earnings from NSE.

NSE does not answer this server, so the number of shares and the earnings per share are kept with the
app (app/data/stock_facts.csv). Market value and P/E follow from them and the live price.
"""

from __future__ import annotations

import asyncio
import csv
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from app.core.stocks import listed_stocks
from app.schemas.domain import ScreenerResponse, ScreenerRowSchema, StockRowSchema
from app.services.dhan_stock_day import day_of, number

logger = logging.getLogger(__name__)

FACTS_DATE = date(2026, 12, 24)
_FACTS = Path(__file__).resolve().parent.parent / "data" / "stock_facts.csv"
_FRESH_S = 4.0  # Dhan allows one such question a second, and prices are asked for elsewhere too
_CRORE = 10_000_000

Quotes = Callable[[dict[str, list[int]]], Awaitable[dict[str, dict[str, Any]]]]


@dataclass(frozen=True, slots=True)
class _Facts:
    shares: int
    eps: float  # of the last four quarters; 0: a loss, or not known
    indices: list[str]


def _read_facts() -> dict[str, _Facts]:
    with _FACTS.open(encoding="utf-8", newline="") as fh:
        return {
            r["symbol"]: _Facts(int(r["shares"]), float(r["eps"] or 0), [i for i in r["indices"].split("|") if i])
            for r in csv.DictReader(fh)
        }


class Screener:
    def __init__(self, quotes: Quotes, closes_before: Callable[[date], Mapping[str, float]] = lambda _day: {}) -> None:
        self._quotes = quotes
        self._closes_before = closes_before
        self._facts = _read_facts()
        self._asking = asyncio.Lock()
        self._asked = -_FRESH_S
        self._found: dict[str, dict[str, Any]] = {}
        self._found_at: datetime | None = None
        self._problem = ""
        self._no_changes = False

    async def _refresh(self) -> None:
        """Everybody who looks at the same time shares one question to Dhan."""
        async with self._asking:
            if time.monotonic() - self._asked < _FRESH_S:
                return
            ids = {int(s.security_id): s.symbol for s in listed_stocks() if s.security_id.isdigit()}
            try:
                answer = (await self._quotes({"NSE_EQ": list(ids)})).get("NSE_EQ") or {}
                self._found = {
                    ids[int(i)]: q for i, q in answer.items() if str(i).isdigit() and int(i) in ids and isinstance(q, dict)
                }
                self._found_at, self._problem = datetime.now(UTC), ""
            except (RuntimeError, ValueError, httpx.HTTPError, OSError) as exc:
                logger.warning("No prices for the screener: %s", exc)
                # Old prices shown as new ones would mislead.
                self._found, self._found_at = {}, None
                self._problem = str(exc) if isinstance(exc, RuntimeError) else "Dhan could not be reached."
            self._asked = time.monotonic()

    async def table(self, stocks: list[StockRowSchema]) -> ScreenerResponse:
        await self._refresh()
        # After the close Dhan says zero change for every share.
        self._no_changes = not any(number(q.get("net_change")) for q in self._found.values())
        days = [d for q in self._found.values() if (d := day_of(q.get("last_trade_time"))) is not None]
        return ScreenerResponse(
            rows=[self._row(s) for s in stocks],
            priced_at=self._found_at,
            traded_on=max(days, default=None),
            facts_date=FACTS_DATE,
            problem=self._problem,
        )

    def _row(self, stock: StockRowSchema) -> ScreenerRowSchema:
        quote, facts, day = self._found.get(stock.symbol, {}), self._facts.get(stock.symbol), stock.day
        price = number(quote.get("last_price")) or None
        # On days without trading Dhan answers with the last price, but zero change and volume.
        traded_on = day_of(quote.get("last_trade_time"))
        traded = price is not None and traded_on is not None
        change = number(quote.get("net_change")) if traded else None
        if price is not None and traded_on is not None and self._no_changes:
            close = self._closes_before(traded_on).get(stock.symbol)
            change = price - close if close else None
        before = price - change if price is not None and change is not None else 0.0
        high, low = number(quote.get("52_week_high")), number(quote.get("52_week_low"))
        return ScreenerRowSchema(
            symbol=stock.symbol,
            name=stock.name,
            sector=stock.industry,
            indices=facts.indices if facts else [],
            lot_size=stock.lot_size,
            banned=stock.banned,
            price=price,
            change=None if change is None else round(change, 2),
            change_pct=round(change / before * 100, 2) if change is not None and before > 0 else None,
            volume=int(number(quote.get("volume"))) if traded else None,
            market_cap=round(price * facts.shares / _CRORE, 1) if price is not None and facts else None,
            pe=round(price / facts.eps, 2) if price is not None and facts and facts.eps > 0 else None,
            from_high_pct=round((price / high - 1) * 100, 2) if price is not None and high > 0 else None,
            from_low_pct=round((price / low - 1) * 100, 2) if price is not None and low > 0 else None,
            iv=day.atm_iv if day else None,
            iv_rank=stock.iv_rank,
            build_up=day.build_up if day else None,
            oi_change_pct=day.future_oi_change_pct if day else None,
            option_lots=day.option_lots if day else None,
        )
