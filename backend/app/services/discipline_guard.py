"""Stores the trader's rules and checks every new order against them."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import IST, get_instrument_spec
from app.core.contracts import contract_name, parse_contract_id
from app.providers.dhan_broker import DhanBrokerError
from app.schemas.domain import BatchOrderRequest, DisciplineRules, DisciplineStateSchema
from app.services.app_settings import read_setting, write_setting
from app.services.approvals import ApprovalError, Approvals
from app.services.dhan_auth import DhanAuthError
from app.services.discipline import (
    NewTrade,
    Waiting,
    broken_rules,
    lots_after,
    only_covers,
    split_change,
)
from app.services.risk_guard import RiskLimitError
from app.services.trade_book import TradeBook

logger = logging.getLogger(__name__)

_SETTING = "discipline"


class DisciplineError(RiskLimitError):
    """The trader's own rules say no to this trade."""


async def load_rules(session: AsyncSession, today: date | None = None) -> DisciplineStateSchema:
    data = await read_setting(session, _SETTING)
    now = DisciplineRules.model_validate(data.get("now") or {})
    if data.get("next") is None:
        return DisciplineStateSchema(rules=now, from_tomorrow=None, starts_on=None)
    later = DisciplineRules.model_validate(data["next"])
    starts = date.fromisoformat(data["starts_on"])
    if (today or datetime.now(IST).date()) >= starts:
        return DisciplineStateSchema(rules=later, from_tomorrow=None, starts_on=None)
    return DisciplineStateSchema(rules=now, from_tomorrow=later, starts_on=starts)


async def save_rules(
    session: AsyncSession, wanted: DisciplineRules, today: date | None = None
) -> DisciplineStateSchema:
    today = today or datetime.now(IST).date()
    current = (await load_rules(session, today)).rules
    now, wait = split_change(current, wanted)
    starts = today + timedelta(days=1) if wait else None
    await write_setting(
        session,
        _SETTING,
        {
            "now": now.model_dump(mode="json"),
            "next": wanted.model_dump(mode="json") if wait else None,
            "starts_on": starts.isoformat() if starts else None,
        },
    )
    await session.commit()
    return await load_rules(session, today)


def _new_trades(req: BatchOrderRequest, at: datetime) -> list[NewTrade]:
    """The request as one new trade per index."""
    by_symbol: dict[str, list[tuple[str, str, int]]] = {}
    for leg in req.legs:
        contract = parse_contract_id(leg.contract_id)
        size = get_instrument_spec(contract.symbol, contract.expiry or at.date()).lot_size
        by_symbol.setdefault(contract.symbol, []).append(
            (leg.contract_id, leg.side, leg.lots * size)
        )
    return [NewTrade(at, symbol, 0, tuple(legs)) for symbol, legs in by_symbol.items()]


class DisciplineGuard:
    def __init__(self, book: TradeBook, approvals: Approvals) -> None:
        self.book = book
        self.approvals = approvals

    async def check(self, session: AsyncSession, req: BatchOrderRequest, live: bool) -> None:
        """Raise DisciplineError when this order opens a trade the rules don't allow."""
        rules = (await load_rules(session)).rules
        if not rules.enabled or not (live or rules.include_paper):
            return
        waiting: list[Waiting] = []
        if live:
            try:
                unread = (await self.book.sync(session)).unreadable_today
                waiting = await self.book.waiting()
            except (DhanBrokerError, DhanAuthError) as exc:
                raise DisciplineError(
                    f"Order not sent: today's trades could not be read from Dhan to check your rules ({exc})"
                ) from exc
            if unread:
                raise DisciplineError(
                    f"Order not sent: {unread} of today's trades at Dhan could not be identified, so your "
                    "rules can't be checked. Exits still work."
                )
        history = await self.book.load(session, "LIVE" if live else "PAPER")
        reasons: list[str] = []
        now = datetime.now(IST)
        news = [replace(n, lots=lots_after(history, waiting, n)) for n in _new_trades(req, now)]
        needs_approval = [n for n in news if not only_covers(history, waiting, n)]
        for new in news:
            reasons += [r for r in broken_rules(rules, history, new, waiting) if r not in reasons]
            waiting += [Waiting(*leg, now) for leg in new.legs]  # the next index comes after this one
        if reasons:
            raise DisciplineError(f"Your rules block this trade: {'; '.join(reasons)}.")
        lots = max((new.lots for new in needs_approval), default=0)
        if live and rules.approval_over_lots is not None and lots > rules.approval_over_lots:
            summary = "\n".join(f"{x.side} {x.lots} lots {contract_name(x.contract_id)}" for x in req.legs)
            try:
                await self.approvals.require(session, req, summary)
            except ApprovalError as exc:
                raise DisciplineError(f"Order not sent: {exc}.") from exc
