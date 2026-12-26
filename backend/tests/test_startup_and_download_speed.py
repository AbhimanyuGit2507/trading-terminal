"""The live server has a tenth of a CPU: connecting, starting and downloading must not waste it."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import simulator
from app.db.base import Base
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.services import historical_ingestor, recent_nifty_sync
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.historical_ingestor import (
    DhanRollingOptionIngestor,
    HistoricalOptionBar,
    IngestionStats,
    write_parquet_partitions,
)
from app.services.parquet_persistence import restore_parquet_from_db, save_parquet_dir_to_db


def _bar(day: date, close: float = 100.0) -> HistoricalOptionBar:
    return HistoricalOptionBar(
        timestamp_ist=datetime(day.year, day.month, day.day, 9, 20),
        symbol="NIFTY", expiry=date(2026, 12, 29), strike=26000.0, option_type="CE",
        open=close - 1, high=close + 2, low=close - 2, close=close, volume=10, oi=10, iv=0.14,
        spot_close=26000.0, futures_close=26010.0,
    )


async def test_connecting_dhan_does_not_wait_for_the_instrument_list(tmp_path: Path) -> None:
    tokens = DhanTokenManager()
    tokens.client_id, tokens.access_token = "1000000001", "token"
    scrip = DhanScripMaster(tmp_path / "scrip.csv")
    asked = asyncio.Event()

    async def never(*_: Any, **__: Any) -> int:
        asked.set()
        await asyncio.Event().wait()
        return 0

    scrip.ensure_loaded = never  # type: ignore[method-assign]
    provider = DhanLiveMarketProvider(token_manager=tokens, scrip_master=scrip)
    await asyncio.wait_for(provider.hot_reload("1000000001", "token", True), timeout=1)
    await asyncio.wait_for(asked.wait(), timeout=1)  # but it does start loading
    await provider.stop()


def test_instrument_list_filter_keeps_every_index_contract(tmp_path: Path) -> None:
    head = (
        "SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,"
        "SEM_CUSTOM_SYMBOL,SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_OPTION_TYPE,SEM_LOT_UNITS\n"
    )
    rows = (
        "NSE,I,13,INDEX,Nifty 50,Nifty 50,,,,\n"
        "NSE,I,21,INDEX,INDIA VIX,India VIX,,,,\n"
        "NSE,E,2885,EQUITY,RELIANCE,Reliance,,,,\n"
        "NSE,D,45001,OPTIDX,BANKNIFTY-Dec2026-60000-CE,BANKNIFTY 29 DEC 60000 CALL,2026-12-29,60000,CE,30\n"
        "BSE,D,89001,OPTIDX,SENSEX-Dec2026-85000-PE,SENSEX 31 DEC 85000 PUT,2026-12-31,85000,PE,20\n"
    )
    path = tmp_path / "scrip.csv"
    path.write_text(head + rows)
    whole, filtered = DhanScripMaster(tmp_path / "x.csv"), DhanScripMaster(path)
    assert whole.load_from_csv_text(head + rows) == filtered._load_from_file_sync() == 4
    assert whole.contract_to_dhan == filtered.contract_to_dhan
    assert whole.listed_lots == filtered.listed_lots


async def test_download_saves_in_batches_and_keeps_what_it_has_when_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes: list[int] = []

    def count(_dir: Path, bars: list[HistoricalOptionBar]) -> int:
        writes.append(len(bars))
        return 1

    monkeypatch.setattr(historical_ingestor, "write_parquet_partitions", count)
    ingestor = DhanRollingOptionIngestor("1000000001", "token", tmp_path)
    fetched = 0
    stop_after: int | None = None

    async def one_day_at_a_time(*args: Any) -> tuple[list[HistoricalOptionBar], int, int]:
        nonlocal fetched
        start, end = args[-2:]
        if start != end:
            return [], 0, 1  # like Dhan: only single days return data
        if fetched == stop_after:
            raise asyncio.CancelledError
        fetched += 1
        return [_bar(start)], 0, 1

    monkeypatch.setattr(ingestor, "_fetch_series", one_day_at_a_time)
    week = {"symbol": "NIFTY", "from_date": date(2026, 12, 7), "to_date": date(2026, 12, 11)}
    stats = await ingestor.ingest_symbol(**week, strikes_each_side=0, expiry_codes=(1,))
    assert (writes, stats.bars_written) == ([10], 10)  # five days, calls and puts, one write

    writes.clear()
    fetched, stop_after = 0, 3
    with pytest.raises(asyncio.CancelledError):
        await ingestor.ingest_symbol(**week, strikes_each_side=0, expiry_codes=(1,))
    assert writes == [3]


async def test_stopping_the_server_saves_a_running_download(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[str] = []

    async def persist(symbol: str, _dir: str) -> None:
        saved.append(symbol)

    async def endless(*_: Any, **__: Any) -> IngestionStats:
        await asyncio.Event().wait()
        raise AssertionError

    class Tokens:
        client_id, access_token = "1000000001", "token"

        def has_live_credentials(self) -> bool:
            return True

    class History:
        def get_available_dates(self, _symbol: str) -> list[date]:
            return []

    monkeypatch.setattr(simulator, "_persist_symbol_partitions", persist)
    monkeypatch.setattr(DhanRollingOptionIngestor, "ingest_symbol", endless)
    monkeypatch.setattr(simulator, "_ingest_job", dict(simulator._ingest_job))
    req = simulator.HistoryIngestRequest(symbol="NIFTY", from_date=date(2026, 12, 7), to_date=date(2026, 12, 8))
    await simulator.start_ingest_job(req, Tokens(), History())  # type: ignore[arg-type]
    await asyncio.sleep(0)
    await simulator.stop_ingest_job()
    assert saved == ["NIFTY"]
    assert simulator._ingest_job["status"] == "cancelled"


async def test_backup_sends_only_months_that_changed(tmp_path: Path) -> None:
    store, fresh = tmp_path / "store", tmp_path / "fresh"
    write_parquet_partitions(store, [_bar(date(2026, 11, 20)), _bar(date(2026, 12, 7))])
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        assert await save_parquet_dir_to_db(session, store) == 2
        assert await save_parquet_dir_to_db(session, store) == 0
        write_parquet_partitions(store, [_bar(date(2026, 12, 8))])
        assert await save_parquet_dir_to_db(session, store) == 1
        assert await restore_parquet_from_db(session, fresh) == 2
        assert await save_parquet_dir_to_db(session, fresh) == 0  # it just came from there
    await engine.dispose()
    december = "symbol=NIFTY/year=2026/month=12/data.parquet"
    assert (fresh / december).read_bytes() == (store / december).read_bytes()


async def test_connecting_again_downloads_only_missing_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[date, date]] = []

    async def ingest(_self: Any, **kwargs: Any) -> IngestionStats:
        asked.append((kwargs["from_date"], kwargs["to_date"]))
        return IngestionStats("NIFTY", 0, 0, 0, 0)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return datetime(2026, 12, 9, 10, 0, tzinfo=tz)  # Wednesday, market open

    monkeypatch.setattr(DhanRollingOptionIngestor, "ingest_symbol", ingest)
    monkeypatch.setattr(recent_nifty_sync, "datetime", Clock)
    sync = recent_nifty_sync.ensure_recent_nifty_parquet
    tuesday = date(2026, 12, 8)
    await sync(tmp_path, "1000000001", "token")
    write_parquet_partitions(tmp_path, [_bar(date(2026, 12, 4))])
    await sync(tmp_path, "1000000001", "token")
    await sync(tmp_path, "1000000001", "token", only_if_older_than_days=5)
    write_parquet_partitions(tmp_path, [_bar(tuesday)])
    await sync(tmp_path, "1000000001", "token")
    assert asked == [(tuesday - timedelta(days=10), tuesday), (date(2026, 12, 5), tuesday)]
