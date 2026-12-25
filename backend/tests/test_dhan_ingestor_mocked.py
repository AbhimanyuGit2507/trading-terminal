"""Tests for DhanHQ /charts/rollingoption mocked ingestion, chunking, and Parquet output."""

import json
from datetime import date, datetime
from pathlib import Path

import httpx
import pytest

from app.core.calendar import IST
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.services.historical_ingestor import (
    DhanRollingOptionIngestor,
    chunk_date_windows,
)


def test_chunk_date_windows_respects_30_day_limit() -> None:
    windows = chunk_date_windows(date(2026, 1, 1), date(2026, 3, 15), max_days=30)
    assert len(windows) == 3
    assert windows[0] == (date(2026, 1, 1), date(2026, 1, 30))
    assert windows[1] == (date(2026, 1, 31), date(2026, 3, 1))
    assert windows[2] == (date(2026, 3, 2), date(2026, 3, 15))


@pytest.mark.asyncio
async def test_dhan_ingestor_mocked_response_and_iv_backfill(tmp_path: Path) -> None:
    parquet_dir = tmp_path / "parquet"
    ts_epoch = int(datetime(2026, 11, 20, 10, 15, tzinfo=IST).timestamp())

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode("utf-8"))
        is_call = body["drvOptionType"] == "CALL"
        return httpx.Response(
            200,
            json={
                "data": {
                    "ce" if is_call else "pe": {
                        "timestamp": [ts_epoch],
                        "open": [140.0 if is_call else 120.0],
                        "high": [142.0 if is_call else 122.0],
                        "low": [139.0 if is_call else 119.0],
                        "close": [141.0 if is_call else 121.0],
                        "volume": [4500],
                        "oi": [185000],
                        "iv": [0.0],  # missing IV -> should back-solve via Black-76
                        "spot": [24350.0],
                        "strike": [24350.0],
                        "expiry": ["2026-11-23"],
                    }
                }
            },
        )

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        ingestor = DhanRollingOptionIngestor(
            client_id="demo-client",
            access_token="demo-token",
            parquet_dir=parquet_dir,
            max_req_per_sec=100.0,
            http_client=client,
        )
        stats = await ingestor.ingest_symbol(
            symbol="NIFTY",
            from_date=date(2026, 11, 20),
            to_date=date(2026, 11, 20),
            strikes_each_side=0,  # ATM only => 2 requests (CE + PE)
            expiry_flag="WEEK",
            expiry_codes=(1,),
        )

    assert stats.requests_made == 2
    assert stats.bars_written == 2
    assert stats.iv_backfilled == 2
    assert stats.files_written == 1

    provider = ParquetHistoricalProvider(parquet_dir)
    chain, _ = await provider.get_option_chain(
        "NIFTY",
        expiry=date(2026, 11, 23),
        as_of=datetime(2026, 11, 20, 10, 15, tzinfo=IST),
    )
    recorded = [r for r in chain.rows if not r.is_modelled]
    assert len(recorded) == 1
    assert recorded[0].ce_ltp == 141.0
    assert recorded[0].ce_iv > 5.0
    assert chain.data_quality == "PARTIAL"


async def test_dh905_multi_day_fallback_to_single_day_and_all_series(tmp_path: Path) -> None:
    seen_ranges: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert "strike" in body["requiredData"]
        seen_ranges.append((body["expiryFlag"], body["fromDate"], body["toDate"]))
        # Simulate Dhan DH-905 whenever fromDate != toDate
        if body["fromDate"] != body["toDate"]:
            return httpx.Response(
                400,
                json={"errorType": "Input_Exception", "errorCode": "DH-905", "errorMessage": "Bad range"},
            )
        side_key = "ce" if body["drvOptionType"] == "CALL" else "pe"
        ts = int(datetime(2026, 11, 20, 10, 15, tzinfo=IST).timestamp())
        return httpx.Response(
            200,
            json={
                "data": {
                    side_key: {
                        "timestamp": [ts],
                        "open": [120.0],
                        "high": [125.0],
                        "low": [119.0],
                        "close": [122.0],
                        "volume": [1000],
                        "oi": [50000],
                        "iv": [14.0],
                        "spot": [24000.0],
                        "strike": [24000.0],
                    }
                }
            },
        )

    parquet_dir = tmp_path / "parquet"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ingestor = DhanRollingOptionIngestor(
            client_id="demo-cid",
            access_token="demo-token",
            parquet_dir=parquet_dir,
            max_req_per_sec=200.0,
            http_client=client,
        )
        stats = await ingestor.ingest_symbol(
            symbol="NIFTY",
            from_date=date(2026, 11, 19),
            to_date=date(2026, 11, 20),
            strikes_each_side=0,
            expiry_flag="ALL",
            expiry_codes=(1,),
        )

    assert stats.bars_written == 8  # 2 days * 2 sides * 2 expiry flags (WEEK + MONTH)
    assert any(flag == "WEEK" and f == t for flag, f, t in seen_ranges)
    assert any(flag == "MONTH" and f == t for flag, f, t in seen_ranges)


async def test_parquet_postgres_backup_and_restore_roundtrip(tmp_path: Path) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db.base import Base
    from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions
    from app.services.parquet_persistence import restore_parquet_from_db, save_parquet_dir_to_db

    src_dir = tmp_path / "src_parquet"
    dst_dir = tmp_path / "dst_parquet"
    write_parquet_partitions(
        src_dir,
        [
            HistoricalOptionBar(
                timestamp_ist=datetime(2026, 11, 20, 9, 20),
                symbol="NIFTY",
                expiry=date(2026, 11, 26),
                strike=24000.0,
                option_type="CE",
                open=150.0,
                high=152.0,
                low=148.0,
                close=151.0,
                volume=1000,
                oi=50000,
                iv=0.14,
                spot_close=24005.0,
                futures_close=24020.0,
            )
        ],
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    async with SessionLocal() as session:
        saved = await save_parquet_dir_to_db(session, src_dir)
        assert saved == 1
        restored = await restore_parquet_from_db(session, dst_dir)
        assert restored == 1

    await engine.dispose()
    assert (dst_dir / "symbol=NIFTY" / "year=2026" / "month=11" / "data.parquet").exists()

