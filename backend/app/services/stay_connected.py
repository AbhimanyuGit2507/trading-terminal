"""Keeps a free server awake through the trading week, and extends Dhan logins in time.

It may sleep on weekends, until the evening before the next trading day, and while no Dhan login is live. Vercel and GitHub try to wake it every
morning and evening (frontend/vercel.json, .github/workflows/wake.yml), but don't always succeed.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, date, datetime, time, timedelta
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

_AFTER_CLOSE = timedelta(minutes=20)  # exits that are late, and the day's last prices
_EVENING = time(18)  # the evening visit comes from 18:30 on
_SPARE = timedelta(minutes=15)  # a login should outlast the close by this much
_TRY_EVERY = timedelta(minutes=30)
# The longest time between two visits is from 18:30 to 8:15. A login must not end in between.
_NEXT_VISIT = timedelta(hours=15)


def _until(day: date, schedule: MarketScheduleService) -> time:
    """Until a little after the closing time of the Admin window."""
    return (datetime.combine(day, schedule.close_time(day)) + _AFTER_CLOSE).time()


def should_stay_awake(now: datetime, schedule: MarketScheduleService) -> bool:
    """On every trading day of the Admin window until its closing time, and before that so that it is up when the
    market opens: through the nights of the trading week, a single holiday included. It sleeps on weekends.

    From Sunday evening it stays awake: that night has three visits to wake it, the morning alone
    can fail.

    It must not sleep in between: Render does not wake a free server for every visitor, and a
    server that misses the morning has no stops, no timed exits and soon no Dhan login.
    """
    today, day = now.date(), timedelta(days=1)
    over = now.time() > _until(today, schedule)
    if schedule.is_trading_day(today) and not over:
        return True
    if schedule.is_trading_day(today + day) and now.time() >= _EVENING:
        return True
    last = today if over else today - day
    following = last + day
    while not schedule.is_trading_day(last):
        last -= day
    while not schedule.is_trading_day(following):
        following += day
    return (following - last).days <= 2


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
            tokens.renew_problem = redact_secrets(str(exc)) or exc.__class__.__name__
            logger.warning("A Dhan login could not be extended: %s", tokens.renew_problem)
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
                and any(t.has_live_credentials() for t in (main, *(a.tokens for a in hub.accounts.values())))
                and should_stay_awake(now, get_market_schedule())
            ):
                async with httpx.AsyncClient(timeout=20.0) as client:
                    await client.get(f"{address}/health")
            await renew_logins(now, tried, main, hub, notifier)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.warning("Staying connected failed: %s", redact_secrets(str(exc)))
