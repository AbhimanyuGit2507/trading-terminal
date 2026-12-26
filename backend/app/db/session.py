"""Async SQLAlchemy engine and session factory."""

import sys
from collections.abc import AsyncIterator

from sqlalchemy import pool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

_settings = get_settings()
_db_url, _db_ssl = _settings.normalized_database_url()
_connect_args: dict = {"ssl": "require"} if _db_ssl else {}
if "asyncpg" in _db_url:  # a database that accepts a connection and never answers must not hang everything
    _connect_args |= {"timeout": 15, "command_timeout": 60}
_engine_kwargs: dict = {"echo": False, "pool_pre_ping": True, "hide_parameters": True, "connect_args": _connect_args}
if "pytest" in sys.modules:
    _engine_kwargs["poolclass"] = pool.NullPool
engine = create_async_engine(_db_url, **_engine_kwargs)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_db_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session

