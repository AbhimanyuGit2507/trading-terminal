"""Keep the last few days of recorded NIFTY option prices at hand, downloaded from Dhan."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx

from app.core.calendar import IST, is_trading_day
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.services.historical_ingestor import DhanRollingOptionIngestor
from app.services.market_schedule import until_market_closes

logger = logging.getLogger(__name__)
_one_at_a_time = asyncio.Lock()  # every login asks for this


def latest_trading_day(ref_date: date | None = None) -> date:
    d = ref_date or datetime.now(IST).date()
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


async def ensure_recent_nifty_parquet(
    parquet_dir: str | Path,
    client_id: str = "",
    access_token: str = "",
    days: int = 10,
    only_if_older_than_days: int = 0,
) -> int:
    """Download the recent NIFTY days that are not stored yet. Without Dhan nothing is stored."""
    if not (client_id and access_token):
        return 0
    async with _one_at_a_time:
        provider = ParquetHistoricalProvider(parquet_dir)
        missing = await asyncio.to_thread(_missing_days, provider, days, only_if_older_than_days)
        if missing and await asyncio.to_thread(provider.latest_date, "NIFTY"):
            await until_market_closes()  # with nothing stored at all, charts can't wait for that
            missing = await asyncio.to_thread(_missing_days, provider, days, only_if_older_than_days)
        return await _download(parquet_dir, client_id, access_token, *missing) if missing else 0


def _missing_days(
    provider: ParquetHistoricalProvider, days: int, only_if_older_than_days: int
) -> tuple[date, date] | None:
    newest = provider.latest_date("NIFTY")
    now = datetime.now(IST)
    # A day is complete only after the close.
    target_end = latest_trading_day(now.date() - timedelta(days=0 if now.time() >= time(15, 50) else 1))
    if newest and newest >= target_end - timedelta(days=only_if_older_than_days):
        return None
    from_date = target_end - timedelta(days=days)
    return max(from_date, newest + timedelta(days=1)) if newest else from_date, target_end


async def _download(
    parquet_dir: str | Path, client_id: str, access_token: str, from_date: date, target_end: date
) -> int:
    try:
        ingestor = DhanRollingOptionIngestor(
            client_id=client_id, access_token=access_token, parquet_dir=parquet_dir
        )
        stats = await ingestor.ingest_symbol(
            symbol="NIFTY",
            from_date=from_date,
            to_date=target_end,
            strikes_each_side=10,
            expiry_flag="ALL",
        )
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        logger.warning("Dhan recent NIFTY sync failed (%s)", exc)
        return 0
    logger.info(
        "Synced recent NIFTY history from DhanHQ: bars=%d files=%d", stats.bars_written, stats.files_written
    )
    return stats.bars_written
