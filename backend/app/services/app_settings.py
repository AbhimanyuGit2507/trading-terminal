"""Small JSON settings kept in the system_settings table."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import SystemSettingModel


async def read_setting(session: AsyncSession, key: str) -> dict[str, Any]:
    row = await session.get(SystemSettingModel, key)
    if row is None:
        return {}
    try:
        data = json.loads(row.value_json)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def write_setting(session: AsyncSession, key: str, data: dict[str, Any]) -> None:
    """Saved together with whatever else the caller commits."""
    row = await session.get(SystemSettingModel, key)
    if row is None:
        session.add(SystemSettingModel(key=key, value_json=json.dumps(data)))
    else:
        row.value_json = json.dumps(data)
