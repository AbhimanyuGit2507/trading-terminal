"""Keeps a free server awake while it has something to watch, and extends Dhan logins in time.

With nothing to watch it may sleep. The website wakes it every morning and evening
(frontend/vercel.json), which is when the day's prices are stored and logins are extended.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING

import httpx
from sqlalchemy import select

from app.core.calendar import IST
from app.core.security import redact_secrets
from app.db.models import (
    IntradayTradeModel,
    PaperRuleModel,
    PaperTradeModel,
    PriceAlertModel,
    StrategyRuleModel,
)
from app.db.session import AsyncSessionLocal
from app.services.market_schedule import MarketScheduleService, get_market_schedule

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.accounts import AccountHub
    from app.services.dhan_auth import DhanTokenManager
    from app.services.notifier import Notifier
    from app.services.risk_guard import RiskGuardService

logger = logging.getLogger(__name__)

_FROM, _UNTIL = time(7, 45), time(16, 5)  # the morning visit comes between 8:00 and 8:15
_SPARE = timedelta(minutes=15)  # a login should outlast the close by this much
_TRY_EVERY = timedelta(minutes=30)
# The longest time between two visits is from 18:30 to 8:15. A login must not end in between.
_NEXT_VISIT = timedelta(hours=15)


def should_stay_awake(now: datetime, schedule: MarketScheduleService, *, real_money: bool, to_watch: bool) -> bool:
    """On trading days while something is being watched, and never on free days.

    With real money it also stays up in the nights between two trading days: a missed morning
    visit must not leave a position without its loss limit.
    """
    today, day = now.date(), timedelta(days=1)
    if not schedule.is_trading_day(today):
        return False
    if now.time() < _FROM:
        return real_money and schedule.is_trading_day(today - day)
    if now.time() > _UNTIL:
        return real_money and schedule.is_trading_day(today + day)
    return real_money or to_watch


async def has_something_to_watch(session: AsyncSession) -> bool:
    """Open Intraday trades, paper trades and rules, strategies on paper, and price alerts."""
    for wanted in (
        select(IntradayTradeModel.id).where(IntradayTradeModel.status.not_in(("CLOSED", "FAILED"))),
        select(PaperTradeModel.id).where(PaperTradeModel.status == "OPEN"),
        select(PaperRuleModel.id).where(PaperRuleModel.active.is_(True)),
        select(PriceAlertModel.id).where(PriceAlertModel.triggered_at.is_(None)),
    ):
        if await session.scalar(wanted.limit(1)) is not None:
            return True
    strategies = await session.execute(select(StrategyRuleModel.paper, StrategyRuleModel.state_json))
    return any(paper or (state or {}).get("open") for paper, state in strategies)


async def needs_the_server(now: datetime, guards: list[RiskGuardService]) -> bool:
    schedule = get_market_schedule()
    if not should_stay_awake(now, schedule, real_money=True, to_watch=True):
        return False
    try:
        async with asyncio.timeout(20.0), AsyncSessionLocal() as session:
            real_money = any([await guard.refresh_live_armed(session) for guard in guards])
            to_watch = await has_something_to_watch(session)
    except Exception as exc:  # noqa: BLE001 - not knowing is no reason to stop watching
        logger.warning("Could not see what is open, staying awake: %s", redact_secrets(str(exc)))
        return True
    return should_stay_awake(now, schedule, real_money=real_money, to_watch=to_watch)


def should_renew(now: datetime, ends: datetime, schedule: MarketScheduleService) -> bool:
    """Whether a login that ends then would not last until the next visit, or through the next close.

    Never while the market is open: if Dhan's answer got lost, the old login would be gone while
    trades are open. Free days count too, or every Monday would need a new token.
    """
    if ends <= now or schedule.is_market_open_at(now)[0]:
        return False
    if ends - now < _NEXT_VISIT:
        return True
    for days in (0, 1):
        day = now.date() + timedelta(days=days)
        close = datetime.combine(day, schedule.close_time(day), IST)
        if schedule.is_trading_day(day) and now < close:
            return ends < close + _SPARE and close + _SPARE <= now + timedelta(hours=24)
    return False


async def renew_logins(
    now: datetime, tried: dict[str, datetime], main: DhanTokenManager, hub: AccountHub, notifier: Notifier
) -> None:
    schedule = get_market_schedule()
    for name, tokens in [("the main account", main)] + [(a.name, a.tokens) for a in hub.accounts.values()]:
        ends = tokens.expires_at
        if ends is None or not tokens.has_live_credentials() or now - tried.get(tokens.slot, datetime.min.replace(tzinfo=UTC)) < _TRY_EVERY:
            continue
        ends = (ends if ends.tzinfo else ends.replace(tzinfo=UTC)).astimezone(IST)
        if not should_renew(now, ends, schedule):
            continue
        tried[tokens.slot] = now
        try:
            async with AsyncSessionLocal() as session:
                await tokens.renew_active_token(session)
            logger.info("A Dhan login was extended")
        except Exception as exc:  # noqa: BLE001 - one account must not stop the others
            logger.warning("A Dhan login could not be extended: %s", redact_secrets(str(exc)))
            notifier.notify(
                "RISK",
                f"The Dhan login of {name} could not be extended. It ends {ends:%d %b, %I:%M %p}. "
                "Paste a new token before the market opens.",
                key=f"renew:{tokens.slot}:{ends:%Y%m%d%H%M}",
            )


async def stay_connected_loop(
    main: DhanTokenManager, guard: RiskGuardService, hub: AccountHub, notifier: Notifier
) -> None:
    address = os.environ.get("RENDER_EXTERNAL_URL", "")
    tried: dict[str, datetime] = {}
    while True:
        await asyncio.sleep(60.0)
        now = datetime.now(IST)
        try:
            if (
                address
                and now.minute % 10 == 0  # a free server sleeps after 15 minutes without a visitor
                and main.has_live_credentials()
                and await needs_the_server(now, [guard, *(a.guard for a in hub.accounts.values())])
            ):
                async with httpx.AsyncClient(timeout=20.0) as client:
                    await client.get(f"{address}/health")
            await renew_logins(now, tried, main, hub, notifier)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.warning("Staying connected failed: %s", redact_secrets(str(exc)))
