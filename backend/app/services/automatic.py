"""Whether the app may close or open something with real money by itself. Set in the Admin window."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.app_settings import read_setting, write_setting

_KEY = "automatic_real_v1"


async def automatic_real(session: AsyncSession) -> bool:
    return bool((await read_setting(session, _KEY)).get("on", False))


async def set_automatic_real(session: AsyncSession, on: bool) -> bool:
    await write_setting(session, _KEY, {"on": on})
    await session.commit()
    return on
