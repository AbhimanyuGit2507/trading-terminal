"""Watches the account, the market and the calendar, and says when something needs attention.

Reads only: it never places, changes or cancels an order.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Awaitable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import duckdb
import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.calendar import IST, is_trading_day, options_close
from app.core.contracts import build_spot_contract_id, contract_name, parse_contract_id
from app.core.money import indian
from app.core.security import redact_secrets
from app.db.models import BrokerTradeModel, PriceAlertModel
from app.providers.dhan_broker import DhanBrokerError
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.services.dhan_auth import DhanAuthError, DhanTokenManager
from app.services.discipline_guard import load_rules
from app.services.notifier import Notifier
from app.services.risk_guard import RiskGuardService
from app.services.trade_book import TradeBook
from app.services.trades import Trade

logger = logging.getLogger(__name__)

_MORNING = time(8, 0)  # the server is woken then, and may sleep again soon after
_OPEN = time(9, 15)
_EVENING = time(15, 55)  # after the last session has ended
_LOSS_WARNINGS = (0.8, 0.5)  # share of the daily loss limit
_OLD_NEWS = timedelta(minutes=10)
_TRADES_EVERY = timedelta(seconds=30)


def rupees(value: float) -> str:
    return f"{'-' if value < 0 else '+'}₹{indian(abs(value))}"


class Watcher:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        notifier: Notifier,
        tokens: DhanTokenManager,
        guard: RiskGuardService,
        book: TradeBook,
        provider: DhanLiveMarketProvider,
    ) -> None:
        self.sessions = sessions
        self.notifier = notifier
        self.tokens = tokens
        self.guard = guard
        self.book = book
        self.provider = provider
        self._trades_checked: datetime | None = None
        self._told: set[tuple[str, str]] = set()  # fills already sent as alerts
        self._watch_broken = False
        self._summed_up: date | None = None

    async def tick(self, now: datetime | None = None) -> None:
        now = (now or datetime.now(IST)).astimezone(IST)
        if not is_trading_day(now.date()):
            return
        clock = now.time()
        if clock >= _MORNING:
            self._check_token(now)
        if _OPEN <= clock <= options_close(now.date()):
            self._check_loss(now)
            await self._guarded(self._check_prices(now))
        if _OPEN <= clock <= _EVENING:
            await self._guarded(self._check_fills(now))
        if clock >= _EVENING:
            await self._guarded(self._day_summary(now))

    @staticmethod
    async def _guarded(step: Awaitable[None]) -> None:
        try:
            await step
        except (
            DhanBrokerError, DhanAuthError, httpx.HTTPError, SQLAlchemyError, duckdb.Error, OSError, ValueError,
        ) as exc:
            logger.warning("Watch step failed: %s", redact_secrets(str(exc)))

    # -------------------------------------------------------------- connection

    def _check_token(self, now: datetime) -> None:
        if not self.tokens.client_id:
            return  # Dhan was never connected here
        day = now.date()
        end = datetime.combine(day, options_close(day), IST)
        expires = self.tokens.expires_at
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        if now > end:
            return
        if self.tokens.token_expired or not self.tokens.access_token or (expires and expires <= now):
            self.notifier.notify(
                "CONNECTION",
                "Dhan is disconnected: the token has expired. Connect again before you trade today.",
                key=f"token-expired:{day}:{'late' if now.time() >= _OPEN else 'early'}",
            )
        elif expires is not None and expires < end:
            self.notifier.notify(
                "CONNECTION",
                f"Your Dhan token expires at {expires.astimezone(IST):%H:%M} today, before the market "
                "closes. Renew it now so your positions stay watched.",
                key=f"token-expiring:{day}",
            )

    # -------------------------------------------------------------------- risk

    def _check_loss(self, now: datetime) -> None:
        guard = self.guard
        broken = guard.breaker_error is not None
        if broken and not self._watch_broken:
            self.notifier.notify("RISK", f"⚠️ {guard.breaker_error}")
        elif self._watch_broken and not broken:
            self.notifier.notify("RISK", "Your loss limit is being watched again.")
        self._watch_broken = broken
        limit = guard.daily_max_loss_inr
        if not guard.live_armed or limit <= 0 or guard.daily_kill_switch_active:
            return
        for share in _LOSS_WARNINGS:
            if guard.last_net_mtm_inr <= -limit * share:
                self.notifier.notify(
                    "RISK",
                    f"⚠️ Today's loss is ₹{indian(-guard.last_net_mtm_inr)}, {share:.0%} of your "
                    f"₹{indian(limit)} limit. Everything is closed automatically at the limit.",
                    key=f"loss:{now.date()}:{share}",
                )
                return

    # ------------------------------------------------------------------- fills

    async def _check_fills(self, now: datetime) -> None:
        """Every execution in the account, including Dhan's own stops and orders placed elsewhere."""
        if not self.guard.live_armed or not self.tokens.has_live_credentials():
            return
        if self._trades_checked is not None and now - self._trades_checked < _TRADES_EVERY:
            return
        self._trades_checked = now
        async with self.sessions() as session:
            await self.book.sync(session)
            # Read them back: a rule check or the journal may have stored a fill before this did.
            recent = await session.scalars(
                select(BrokerTradeModel)
                .where(BrokerTradeModel.traded_at >= (now - _OLD_NEWS).astimezone(UTC))
                .order_by(BrokerTradeModel.traded_at, BrokerTradeModel.trade_id)
            )
            new = [t for t in recent if (t.order_id, t.trade_id) not in self._told]
        orders: dict[tuple[str, str, str], list[BrokerTradeModel]] = defaultdict(list)
        for trade in new:
            self._told.add((trade.order_id, trade.trade_id))
            orders[(trade.order_id, trade.contract_id, trade.side)].append(trade)
        for (order_id, contract_id, side), parts in orders.items():
            quantity = sum(p.quantity for p in parts)
            price = sum(p.price * p.quantity for p in parts) / quantity
            self.notifier.notify(
                "ORDERS",
                f"{'Bought' if side == 'BUY' else 'Sold'} {quantity} {contract_name(contract_id)} "
                f"at ₹{price:,.2f}",
                key=f"fill:{order_id}:{parts[0].trade_id}"[:120],
            )

    # ------------------------------------------------------------------ prices

    async def _check_prices(self, now: datetime) -> None:
        if not self.provider.token_manager.market_data_ready():
            return
        async with self.sessions() as session:
            alerts = (
                await session.scalars(
                    select(PriceAlertModel).where(PriceAlertModel.triggered_at.is_(None))
                )
            ).all()
            if not alerts:
                return
            wanted = {cid for alert in alerts for cid in alert.contract_ids}
            prices = await self.live_prices(wanted, now)
            for alert in alerts:
                parts = [prices.get(cid) for cid in alert.contract_ids]
                if any(p is None for p in parts):
                    continue
                price = round(sum(p for p in parts if p is not None), 2)
                alert.last_price = Decimal(str(price))
                level = float(alert.level)
                if price >= level if alert.direction == "ABOVE" else price <= level:
                    alert.triggered_at = now.astimezone(UTC)
                    names = " + ".join(contract_name(cid) for cid in alert.contract_ids)
                    note = f" ({alert.note})" if alert.note else ""
                    self.notifier.notify(
                        "PRICE",
                        f"{names} is {'above' if alert.direction == 'ABOVE' else 'below'} "
                        f"{level:,.2f}: now {price:,.2f}{note}",
                        key=f"price:{alert.id}",
                    )
            await session.commit()

    async def live_prices(self, contract_ids: set[str], now: datetime) -> dict[str, float]:
        """Current Dhan prices only. A stored or modelled price must never set off an alert."""
        prices: dict[str, float] = {}
        options = [cid for cid in contract_ids if not cid.endswith(":SPOT")]
        for cid, quote in (await self.provider.get_contract_quotes(options) if options else {}).items():
            if quote.is_live and quote.ltp > 0:
                prices[cid] = quote.ltp
        for cid in contract_ids - set(options):
            spot = await self._live_spot(parse_contract_id(cid).symbol, now)
            if spot is not None:
                prices[cid] = spot
        return prices

    async def _live_spot(self, symbol: str, now: datetime) -> float | None:
        tick = self.provider.ticks.get(build_spot_contract_id(symbol))
        fresh = tick is not None and tick.updated_at and now - tick.updated_at < timedelta(minutes=1)
        if tick is not None and fresh and tick.ltp > 0:
            return tick.ltp
        expiries = await self.provider.get_expiries(symbol, count=1)
        if not expiries:
            return None
        chain = await self.provider.live_option_chain(symbol, expiries[0].expiry_date)
        return chain.spot if chain is not None and chain.spot > 0 else None

    # ----------------------------------------------------------------- summary

    async def _day_summary(self, now: datetime) -> None:
        day = now.date()
        if not self.guard.live_armed or self._summed_up == day:
            return
        async with self.sessions() as session:
            if self.tokens.has_live_credentials():
                await self.book.sync(session)
            trades = await self.book.load(session, "LIVE")
            rules = (await load_rules(session, day)).rules
        message = day_summary(trades, day, rules.enabled)
        if message is not None:
            self.notifier.notify("SUMMARY", message, key=f"summary:{day}")
        self._summed_up = day


def day_summary(trades: list[Trade], day: date, rules_on: bool) -> str | None:
    opened = [t for t in trades if t.opened_at.date() == day]
    closed = [t for t in trades if t.closed_at is not None and t.closed_at.date() == day]
    still_open = sum(t.status == "OPEN" for t in trades)
    exits = [e for t in trades for e in t.exits_on(day)]
    expired = sum(
        any(leg.status == "UNKNOWN" and leg.expiry == day for leg in t.legs) for t in trades
    )
    if not opened and not exits and not expired:
        return None
    won, charges = sum(t.net > 0 for t in closed), sum(e.fees for e in exits)
    lines = [
        f"Today: {rupees(sum(e.net for e in exits))} after charges{', without what expired today' if expired else ''}.",
        f"{len(closed)} trade{'s' * (len(closed) != 1)} closed, {won} won. Charges ₹{indian(charges)}.",
    ]
    if expired:
        lines.append(f"{expired} held to expiry. The result is known once the closing price is published.")
    if still_open:
        lines.append(f"{still_open} still open overnight.")
    if not rules_on:
        lines.append("Your trading rules are off.")
    return "\n".join(lines)
