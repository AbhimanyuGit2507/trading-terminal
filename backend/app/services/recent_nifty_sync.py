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

logger = logging.getLogger(__name__)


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
    provider = ParquetHistoricalProvider(parquet_dir)
    avail = await asyncio.to_thread(provider.get_available_dates, "NIFTY")
    now = datetime.now(IST)
    # A day is complete only after the close.
    target_end = latest_trading_day(now.date() - timedelta(days=0 if now.time() >= time(15, 50) else 1))
    if avail and avail[-1] >= target_end - timedelta(days=only_if_older_than_days):
        return 0
    from_date = target_end - timedelta(days=days)
    if avail:
        from_date = max(from_date, avail[-1] + timedelta(days=1))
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
