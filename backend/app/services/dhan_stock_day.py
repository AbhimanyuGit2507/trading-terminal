"""One day of every stock from Dhan's quotes, for servers that NSE does not answer.

Asked for after the close, when the quotes stand still. Two things NSE's files have are missing: the
ban list and how much of the position limit is used.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.core.stocks import listed_stocks
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.stock_days import Contract

logger = logging.getLogger(__name__)

_PER_REQUEST = 1000  # Dhan's limit, and one request per second
_PAUSE_S = 1.2
_OPTION_EXPIRIES = 2  # the third month hardly trades
_FEWEST_SHARES = 0.8  # of all stocks must have an answer, or the day is not worth keeping

Quotes = Callable[[dict[str, list[int]]], Awaitable[dict[str, dict[str, Any]]]]  # segment -> id -> quote
OpenBefore = Mapping[tuple[str, date, float, str], int]  # open interest of the day before


@dataclass(frozen=True, slots=True)
class _Traded:
    price: float
    before: float
    day: date | None
    volume: int
    oi: int


def number(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def day_of(value: object) -> date | None:
    text = str(value or "")
    for layout in ("%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], layout).date()
        except ValueError:
            continue
    return None


def read_quote(quote: Mapping[str, Any]) -> _Traded:
    price = number(quote.get("last_price"))
    return _Traded(
        price=price,
        before=round(price - number(quote.get("net_change")), 2) if price > 0 else 0.0,
        day=day_of(quote.get("last_trade_time")),
        volume=int(number(quote.get("volume"))),
        oi=int(number(quote.get("oi"))),
    )


async def fetch_closes_before(quotes: Quotes, day: date) -> dict[str, float]:
    """What each share closed at the day before, asked while this day's trading goes on.

    After the close Dhan says zero change for every share, and it can't be told any more.
    """
    symbols = {int(s.security_id): s.symbol for s in listed_stocks() if s.security_id.isdigit()}
    if not symbols:
        return {}
    answer = (await quotes({"NSE_EQ": list(symbols)})).get("NSE_EQ") or {}
    shares = {
        symbols[int(n)]: read_quote(q)
        for n, q in answer.items()
        if str(n).isdigit() and int(n) in symbols and isinstance(q, Mapping)
    }
    today = {s: q for s, q in shares.items() if q.day == day and q.before > 0}
    moved = sum(q.before != q.price for q in today.values())
    if len(today) < len(symbols) * _FEWEST_SHARES or moved < len(today) / 2:
        return {}
    return {s: q.before for s, q in today.items()}


async def _ask(quotes: Quotes, segment: str, ids: list[int], pause_s: float) -> dict[int, _Traded]:
    """Only what is needed of each answer is kept: a server has little memory."""
    found: dict[int, _Traded] = {}
    for at in range(0, len(ids), _PER_REQUEST):
        answer = await quotes({segment: ids[at : at + _PER_REQUEST]})
        if at == 0:
            sample = next(iter(answer.get(segment, {}).values()), None)
            shown = {k: v for k, v in sample.items() if k != "depth"} if isinstance(sample, Mapping) else sample
            logger.info("Dhan's first %s quote of %d: %s", segment, len(answer.get(segment, {})), shown)
        for number, quote in answer.get(segment, {}).items():
            if str(number).isdigit() and isinstance(quote, Mapping):
                found[int(number)] = read_quote(quote)
        await asyncio.sleep(pause_s)
    return found


def _wanted(master: DhanScripMaster, symbols: set[str], since: date) -> Iterator[tuple[str, date, float, str, int]]:
    """(stock, expiry, strike, kind, Dhan's id) of every contract worth asking about."""
    for symbol, expiries in master.stock_contracts():
        if symbol not in symbols:
            continue
        for at, (expiry, listed) in enumerate(sorted(((e, c) for e, c in expiries.items() if e >= since), key=lambda x: x[0])):
            if listed.future:
                yield symbol, expiry, 0.0, "FUT", listed.future
            if at >= _OPTION_EXPIRIES:
                continue
            for kind, numbers in (("CE", listed.calls), ("PE", listed.puts)):
                for strike, number in zip(listed.strikes, numbers, strict=True):
                    if number:
                        yield symbol, expiry, strike, kind, number


async def fetch_from_dhan(
    quotes: Quotes,
    master: DhanScripMaster,
    day: date,
    open_before: OpenBefore,
    pause_s: float = _PAUSE_S,
) -> tuple[list[Contract], dict[str, float]] | None:
    """(every contract, each share's price the day before), or None when Dhan's quotes are of another day.

    A share without a change is left out of the second: after the close Dhan says that of all of them.
    """
    stocks = {int(s.security_id): s for s in listed_stocks() if s.security_id.isdigit()}
    if not stocks:
        logger.warning("Dhan's list of stocks is not loaded yet")
        return None
    shares = {n: q for n, q in (await _ask(quotes, "NSE_EQ", list(stocks), pause_s)).items() if q.price > 0}
    last_traded = Counter(q.day for q in shares.values()).most_common(1)
    if len(shares) < len(stocks) * _FEWEST_SHARES or last_traded[0][0] != day:
        logger.warning(
            "Dhan's quotes can't be used for %s: %d of %d shares, mostly last traded on %s",
            day, len(shares), len(stocks), last_traded[0][0] if last_traded else None,
        )
        return None
    by_symbol = {s.symbol: s for s in stocks.values()}
    spot = {stocks[n].symbol: q for n, q in shares.items()}
    wanted = list(_wanted(master, set(spot), day))
    answers = await _ask(quotes, "NSE_FNO", [number for *_, number in wanted], pause_s)
    contracts = []
    for symbol, expiry, strike, kind, number in wanted:
        quote = answers.get(number)
        if quote is None:
            continue
        traded = quote.day == day and quote.volume > 0
        if not traded and quote.oi <= 0:
            continue
        lot = by_symbol[symbol].lot_for(expiry)
        known = open_before.get((symbol, expiry, strike, kind))
        contracts.append(
            Contract(
                symbol=symbol,
                expiry=expiry,
                strike=strike,
                kind=kind,
                close=quote.price if traded else 0.0,
                prev_close=quote.before,
                oi=quote.oi,
                oi_change=quote.oi - known if known is not None else 0,
                lots_traded=max(1, quote.volume // max(lot, 1)) if traded else 0,
                lot_size=lot,
                spot=spot[symbol].price,
            )
        )
    return (contracts, {s: q.before for s, q in spot.items() if 0 < q.before != q.price}) if contracts else None
