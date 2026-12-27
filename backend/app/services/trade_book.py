"""Keeps a copy of Dhan's trade history, and loads trades for the journal and the rules.

Dhan's history has everything traded in the account, including orders placed in the Dhan app and
stops that Dhan filled on its own. This only ever reads from Dhan.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import IST
from app.core.contracts import (
    INDICES,
    build_future_contract_id,
    build_option_contract_id,
    is_index,
    parse_contract_id,
    symbol_in_words,
)
from app.core.stocks import find_stock
from app.db.models import BrokerTradeModel, VirtualOrderModel
from app.providers.dhan_broker import (
    WORKING_STATUSES,
    DhanBrokerError,
    DhanExecutionProvider,
    normalize_status,
)
from app.services.app_settings import read_setting, write_setting
from app.services.discipline import Waiting
from app.services.eod_history import load_index_closes
from app.services.stock_days import load_share_closes
from app.services.trades import Fill, Trade, build_trades

logger = logging.getLogger(__name__)

Book = Literal["LIVE", "PAPER"]

_SETTING = "broker_trades"
_INDICES = INDICES
_OURS = re.compile(r"(NIFTY|BANKNIFTY|FINNIFTY|SENSEX(?!50))(?![A-Z])")
_WINDOW_DAYS = 30  # Dhan is asked for a month at a time
_MAX_PAGES = 200
_RECHECK_DAYS = 4  # Dhan may add charges, or a late day, after we last looked
FIRST_SYNC_DAYS = 90  # longer than any index option held here lives, so no opening trade is missed
_CHARGE_FIELDS = (
    "sebiTax",
    "stt",
    "brokerageCharges",
    "serviceTax",
    "exchangeTransactionCharges",
    "stampDuty",
)


@dataclass(frozen=True, slots=True)
class SyncState:
    synced_from: date | None = None
    synced_to: date | None = None  # history is complete up to and including this day
    synced_at: datetime | None = None
    ignored: int = 0
    unreadable: int = 0


@dataclass(frozen=True, slots=True)
class SyncResult:
    new: list[BrokerTradeModel]
    ignored: int
    unreadable_today: int = 0


class UnreadableTradeError(ValueError):
    """A futures or options trade that may be ours, but does not say which contract it was."""


Resolve = Callable[[str, str], str | None]  # segment and Dhan's security ID -> our contract name


def _day(raw: Any) -> date | None:
    text = str(raw or "").strip()
    for size, fmt in ((10, "%Y-%m-%d"), (10, "%d-%m-%Y"), (11, "%d-%b-%Y")):
        try:
            return datetime.strptime(text[:size], fmt).date()
        except ValueError:
            continue
    return None


def _moment(item: dict[str, Any]) -> datetime | None:
    for name in ("exchangeTime", "updateTime", "createTime"):
        try:
            at = datetime.fromisoformat(str(item.get(name) or "").strip())
        except ValueError:
            continue
        if at.year > 2000:
            return at if at.tzinfo else at.replace(tzinfo=IST)
    return None


def _contract(item: dict[str, Any], resolve: Resolve | None = None) -> str | None:
    """Our name for a contract; None for shares, other indices and stock options on BSE."""
    segment = item.get("exchangeSegment")
    if segment not in ("NSE_FNO", "BSE_FNO"):
        return None
    words = str(item.get("customSymbol") or item.get("tradingSymbol") or "").upper().strip()
    if words and not _OURS.match(words) and (segment != "NSE_FNO" or _stock_in(words) is None):
        return None
    named = _from_fields(item, segment, words)
    if named is None and resolve is not None:
        named = resolve(segment, str(item.get("securityId") or ""))
    if named is None:
        raise UnreadableTradeError(f"trade in {words or 'an unnamed contract'} has no usable contract details")
    return named


def _stock_in(words: str) -> str | None:
    stock = find_stock(symbol_in_words(words) or "")
    return stock.symbol if stock is not None else None


def _from_fields(item: dict[str, Any], segment: str, words: str) -> str | None:
    stock = _stock_in(words) if segment == "NSE_FNO" else None
    symbol = stock or words.replace("-", " ").split(" ", 1)[0]
    expiry = _day(item.get("drvExpiryDate"))
    if (stock is None and symbol not in _INDICES) or expiry is None:
        return None
    kind = {"CALL": "CE", "PUT": "PE", "CE": "CE", "PE": "PE"}.get(
        str(item.get("drvOptionType") or "").upper()
    )
    try:
        strike = float(item.get("drvStrikePrice") or 0)
    except ValueError:
        return None
    if kind is None:
        # An option whose type is missing must not pass for a future.
        return build_future_contract_id(segment, symbol, expiry) if "FUT" in words and strike <= 0 else None
    if strike <= 0:
        return None
    return build_option_contract_id(segment, symbol, expiry, strike, kind)  # type: ignore[arg-type]


def _trade_id(item: dict[str, Any]) -> str:
    known = str(item.get("exchangeTradeId") or "").strip()
    return known or f"{item.get('exchangeTime')}|{item.get('tradedQuantity')}|{item.get('tradedPrice')}"


def parse_trade(item: dict[str, Any], resolve: Resolve | None = None) -> BrokerTradeModel | None:
    """The trade, or None when it is not one of ours. Raises UnreadableTradeError when unsure."""
    quantity = int(float(item.get("tradedQuantity") or 0))
    contract_id = _contract(item, resolve) if quantity > 0 else None
    if contract_id is None:
        return None
    at, side = _moment(item), str(item.get("transactionType") or "")
    if at is None or side not in ("BUY", "SELL"):
        raise UnreadableTradeError(f"trade in {contract_id} has no usable time or side")
    charges = None
    if any(name in item for name in _CHARGE_FIELDS):
        charges = Decimal(str(round(sum(float(item.get(n) or 0) for n in _CHARGE_FIELDS), 4)))
    return BrokerTradeModel(
        order_id=str(item.get("orderId") or ""),
        trade_id=_trade_id(item)[:64],
        contract_id=contract_id,
        side=side,
        quantity=quantity,
        price=Decimal(str(item.get("tradedPrice") or 0)),
        charges=charges,
        traded_on=at.astimezone(IST).date(),
        traded_at=at.astimezone(UTC),
    )


def _seen_before(item: dict[str, Any], state: SyncState) -> bool:
    at = _moment(item)
    if at is None or state.synced_from is None or state.synced_to is None:
        return False
    return state.synced_from <= at.astimezone(IST).date() <= state.synced_to


class TradeBook:
    def __init__(self, broker: DhanExecutionProvider, parquet_dir: str | Path) -> None:
        self._broker = broker
        self.parquet_dir = parquet_dir
        self._lock = asyncio.Lock()

    async def state(self, session: AsyncSession) -> SyncState:
        data = await read_setting(session, _SETTING)
        if not data:
            return SyncState()
        return SyncState(
            synced_from=date.fromisoformat(data["from"]),
            synced_to=date.fromisoformat(data["to"]),
            synced_at=datetime.fromisoformat(data["at"]),
            ignored=int(data.get("ignored", 0)),
            unreadable=int(data.get("unreadable", 0)),
        )

    def _parse(
        self, items: list[dict[str, Any]]
    ) -> tuple[list[BrokerTradeModel], list[dict[str, Any]], list[dict[str, Any]]]:
        """Our trades, those of other markets, and those that could not be read."""
        ours, others, unread = [], [], []
        for item in items:
            try:
                trade = parse_trade(item, self._broker.contract_of)
            except UnreadableTradeError as exc:
                logger.warning("Dhan %s", exc)
                unread.append(item)
                continue
            if trade is not None:
                ours.append(trade)
            else:
                others.append(item)
        return ours, others, unread

    async def waiting(self) -> list[Waiting]:
        """Orders in the real account that could still fill."""
        result = []
        for order in await self._broker.fetch_orders("LIVE"):
            left = order.quantity - order.filled_qty
            if order.contract_id and left > 0 and normalize_status(order.order_status) in WORKING_STATUSES:
                at = _moment({"createTime": order.create_time})
                # Without a time, count it as opened earlier today.
                at = at.astimezone(IST) if at else datetime.combine(datetime.now(IST).date(), time(0), IST)
                result.append(Waiting(order.contract_id, order.transaction_type, left, at))
        return result

    async def sync(self, session: AsyncSession, days: int | None = None) -> SyncResult:
        """Bring the copy up to date: past days once, and today's trades every time.

        `days` asks for that much history; otherwise what is already stored is kept complete.
        """
        async with self._lock:
            state = await self.state(session)
            today = datetime.now(IST).date()
            yesterday = today - timedelta(days=1)
            # Never less than FIRST_SYNC_DAYS, or the start of a trade that is still open is missed.
            asked_from = today - timedelta(days=max(days or 0, FIRST_SYNC_DAYS))
            ignored, unreadable = state.ignored, state.unreadable
            new: list[BrokerTradeModel] = []

            if state.synced_from is None or state.synced_to is None:
                wanted = [(asked_from, yesterday)]
            else:
                wanted = []
                if state.synced_to < yesterday:
                    wanted.append((state.synced_to - timedelta(days=_RECHECK_DAYS), yesterday))
                if days is not None:
                    wanted.append((asked_from, state.synced_from - timedelta(days=1)))
            for first, last in wanted:
                while first <= last:
                    until = min(last, first + timedelta(days=_WINDOW_DAYS - 1))
                    items = await self._history(first, until)
                    parsed, others, unread = self._parse(items)
                    ignored += sum(not _seen_before(i, state) for i in others)
                    unreadable += sum(not _seen_before(i, state) for i in unread)
                    new += await self._store(session, parsed, replace_days=True)
                    first = until + timedelta(days=1)

            todays, _, unread_today = self._parse(await self._broker.fetch_trades_today())
            new += await self._store(session, [t for t in todays if t.traded_on == today])

            oldest = state.synced_from or asked_from
            if days is not None:
                oldest = min(oldest, asked_from)
            await write_setting(
                session,
                _SETTING,
                {
                    "from": oldest.isoformat(),
                    "to": yesterday.isoformat(),
                    "at": datetime.now(UTC).isoformat(),
                    "ignored": ignored,
                    "unreadable": unreadable,
                },
            )
            await session.commit()
            return SyncResult(new, ignored, len(unread_today))

    async def _history(self, first: date, last: date) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for page in range(_MAX_PAGES):
            batch = await self._broker.fetch_trade_history(first, last, page)
            fresh = [i for i in batch if (str(i.get("orderId")), _trade_id(i)) not in seen]
            if not fresh:
                return items
            seen |= {(str(i.get("orderId")), _trade_id(i)) for i in fresh}
            items += fresh
        raise DhanBrokerError("Dhan returned more trade history than expected; nothing was saved.")

    @staticmethod
    async def _store(
        session: AsyncSession, trades: list[BrokerTradeModel], replace_days: bool = False
    ) -> list[BrokerTradeModel]:
        """Add trades not stored yet. History replaces its days, because it knows the charges."""
        if not trades:
            return []
        days = {t.traded_on for t in trades}
        if replace_days:
            await session.execute(
                delete(BrokerTradeModel).where(BrokerTradeModel.traded_on.in_(days))
            )
            have: set[tuple[str, str]] = set()
        else:
            rows = await session.execute(
                select(BrokerTradeModel.order_id, BrokerTradeModel.trade_id).where(
                    BrokerTradeModel.traded_on.in_(days)
                )
            )
            have = {(o, t) for o, t in rows}
        new = []
        for trade in trades:
            if (trade.order_id, trade.trade_id) not in have:
                have.add((trade.order_id, trade.trade_id))
                new.append(trade)
        session.add_all(new)
        await session.flush()
        return new

    async def load(self, session: AsyncSession, book: Book) -> list[Trade]:
        """Every trade in a book, oldest first."""
        fills = await (self._live_fills(session) if book == "LIVE" else self._paper_fills(session))
        closes = await asyncio.to_thread(load_index_closes, self.parquet_dir)
        shares = {s for f in fills if not is_index(s := parse_contract_id(f.contract_id).symbol)}
        known = await asyncio.to_thread(load_share_closes, self.parquet_dir, shares)
        return build_trades(
            fills, known | {("NIFTY", day): spot for day, spot, _ in closes}, datetime.now(IST)
        )

    @staticmethod
    async def _live_fills(session: AsyncSession) -> list[Fill]:
        rows = (await session.scalars(select(BrokerTradeModel))).all()
        orders: dict[tuple[str, str, str], list[BrokerTradeModel]] = defaultdict(list)
        for row in rows:
            orders[(row.order_id, row.contract_id, row.side)].append(row)
        fills: list[Fill] = []
        for (_, contract_id, side), parts in orders.items():
            quantity = sum(p.quantity for p in parts)
            known = all(p.charges is not None for p in parts)
            fills.append(
                Fill(
                    contract_id=contract_id,
                    side=side,  # type: ignore[arg-type]
                    quantity=quantity,
                    price=float(sum(p.price * p.quantity for p in parts) / quantity),
                    at=min(_ist(p.traded_at) for p in parts),
                    charges=float(sum(p.charges or 0 for p in parts)) if known else None,
                )
            )
        return fills

    @staticmethod
    async def _paper_fills(session: AsyncSession) -> list[Fill]:
        rows = (
            await session.scalars(
                select(VirtualOrderModel).where(
                    VirtualOrderModel.account_id.is_(None),
                    VirtualOrderModel.trading_mode == "PAPER_LIVE",
                    VirtualOrderModel.slice_index == 0,  # one row per order, not its slices
                    VirtualOrderModel.status == "FILLED",
                    VirtualOrderModel.fill_price.is_not(None),
                )
            )
        ).all()
        return [
            Fill(
                contract_id=row.contract_id,
                side=row.side,  # type: ignore[arg-type]
                quantity=row.quantity,
                price=float(row.fill_price or 0),
                at=_ist(row.executed_at),
                settled=row.action == "SETTLED_AT_EXPIRY",
            )
            for row in rows
        ]


def _ist(moment: datetime) -> datetime:
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(IST)


