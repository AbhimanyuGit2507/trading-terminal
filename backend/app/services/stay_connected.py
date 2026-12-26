"""Keeps a free server awake through the trading week, and extends Dhan logins before they end."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING

import httpx

from app.core.calendar import IST
from app.core.security import redact_secrets
from app.db.session import AsyncSessionLocal
from app.services.market_schedule import MarketScheduleService, get_market_schedule

if TYPE_CHECKING:
    from app.services.accounts import AccountHub
    from app.services.dhan_auth import DhanTokenManager
    from app.services.notifier import Notifier

logger = logging.getLogger(__name__)

_FROM, _UNTIL = time(8, 45), time(16, 5)
_SPARE = timedelta(minutes=15)  # a login should outlast the close by this much
_TRY_EVERY = timedelta(minutes=30)
_LAST_CALL = timedelta(hours=2)


def should_stay_awake(now: datetime, schedule: MarketScheduleService) -> bool:
    """From the morning of a trading day to the last close before a free day.

    The nights in between count, or the login would end while the server sleeps. Free days don't:
    a free server has only so many hours a month.
    """
    today, day = now.date(), timedelta(days=1)
    if now.time() < _FROM:
        return schedule.is_trading_day(today) and schedule.is_trading_day(today - day)
    if now.time() > _UNTIL:
        return schedule.is_trading_day(today) and schedule.is_trading_day(today + day)
    return schedule.is_trading_day(today)


def should_renew(now: datetime, ends: datetime, schedule: MarketScheduleService) -> bool:
    """Whether a login that ends then would not last through the next close.

    Never while the market is open: if Dhan's answer got lost, the old login would be gone while
    trades are open. Renewing gives 24 hours, so there is no use in it much earlier.
    """
    if ends <= now or schedule.is_market_open_at(now)[0]:
        return False
    if ends - now < _LAST_CALL:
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


async def stay_connected_loop(main: DhanTokenManager, hub: AccountHub, notifier: Notifier) -> None:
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
                and should_stay_awake(now, get_market_schedule())
            ):
                async with httpx.AsyncClient(timeout=20.0) as client:
                    await client.get(f"{address}/health")
            await renew_logins(now, tried, main, hub, notifier)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.warning("Staying connected failed: %s", redact_secrets(str(exc)))
