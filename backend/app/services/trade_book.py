"""Keeps a copy of Dhan's trade history, and loads trades for the journal and the rules.

Dhan's history has everything traded in the account, including orders placed in the Dhan app and
stops that Dhan filled on its own. This only ever reads from Dhan.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import IST
from app.core.contracts import build_future_contract_id, build_option_contract_id
from app.db.models import BrokerTradeModel, VirtualOrderModel
from app.providers.dhan_broker import DhanBrokerError, DhanExecutionProvider
from app.services.app_settings import read_setting, write_setting
from app.services.eod_history import load_index_closes
from app.services.trades import Fill, Trade, build_trades

logger = logging.getLogger(__name__)

Book = Literal["LIVE", "PAPER"]

_SETTING = "broker_trades"
_INDICES = ("NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX")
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


@dataclass(frozen=True, slots=True)
class SyncResult:
    new: list[BrokerTradeModel]
    ignored: int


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


def _contract(item: dict[str, Any]) -> str | None:
    """Our name for an index contract; None for shares, stock options and other indices."""
    segment = item.get("exchangeSegment")
    if segment not in ("NSE_FNO", "BSE_FNO"):
        return None
    words = str(item.get("customSymbol") or item.get("tradingSymbol") or "").upper()
    symbol = words.replace("-", " ").split(" ", 1)[0]
    expiry = _day(item.get("drvExpiryDate"))
    if symbol not in _INDICES or expiry is None:
        return None
    kind = {"CALL": "CE", "PUT": "PE", "CE": "CE", "PE": "PE"}.get(
        str(item.get("drvOptionType") or "").upper()
    )
    if kind is None:
        return build_future_contract_id(segment, symbol, expiry)
    strike = float(item.get("drvStrikePrice") or 0)
    if strike <= 0:
        return None
    return build_option_contract_id(segment, symbol, expiry, strike, kind)  # type: ignore[arg-type]


def _trade_id(item: dict[str, Any]) -> str:
    known = str(item.get("exchangeTradeId") or "").strip()
    return known or f"{item.get('exchangeTime')}|{item.get('tradedQuantity')}|{item.get('tradedPrice')}"


def parse_trade(item: dict[str, Any]) -> BrokerTradeModel | None:
    contract_id, at = _contract(item), _moment(item)
    quantity = int(float(item.get("tradedQuantity") or 0))
    side = str(item.get("transactionType") or "")
    if contract_id is None or at is None or quantity <= 0 or side not in ("BUY", "SELL"):
        return None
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
        )

    async def sync(self, session: AsyncSession, days: int | None = None) -> SyncResult:
        """Bring the copy up to date: past days once, and today's trades every time.

        `days` asks for that much history; otherwise what is already stored is kept complete.
        """
        async with self._lock:
            state = await self.state(session)
            today = datetime.now(IST).date()
            yesterday = today - timedelta(days=1)
            asked_from = today - timedelta(days=days or FIRST_SYNC_DAYS)
            ignored = state.ignored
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
                    parsed = [t for t in map(parse_trade, items) if t is not None]
                    ignored += sum(
                        _contract(i) is None and not _seen_before(i, state) for i in items
                    )
                    new += await self._store(session, parsed, replace_days=True)
                    first = until + timedelta(days=1)

            todays = [t for t in map(parse_trade, await self._broker.fetch_trades_today()) if t]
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
                },
            )
            await session.commit()
            return SyncResult(new, ignored)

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
        return build_trades(
            fills, {("NIFTY", day): spot for day, spot, _ in closes}, datetime.now(IST)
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


