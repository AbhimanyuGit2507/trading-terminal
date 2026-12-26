"""Without a real price nothing is traded, settled or shown. It is said, never guessed."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.deps import get_historical_provider, get_market_provider
from app.core.calendar import IST
from app.core.contracts import build_option_contract_id
from app.db.base import Base
from app.db.session import get_db_session
from app.main import app
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.providers.virtual_broker import VirtualSimulatorBroker
from app.schemas.domain import BatchOrderRequest, OrderLegInstruction
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions

EXP = date(2026, 11, 23)
CID = build_option_contract_id("NSE_FNO", "NIFTY", EXP, 24350, "CE")


def _bar(at: datetime, strike: float = 24350.0, expiry: date = EXP) -> HistoricalOptionBar:
    return HistoricalOptionBar(at, "NIFTY", expiry, strike, "CE", 95, 96, 94, 95, 10, 10, 0.14, 24350.0, 0.0)


@pytest.fixture
async def sessions(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/n.db", poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _offline(tmp_path: Path) -> DhanLiveMarketProvider:
    return DhanLiveMarketProvider(
        DhanTokenManager(), DhanScripMaster(tmp_path / "s.csv"), None, ParquetHistoricalProvider(tmp_path / "p")
    )


async def test_nothing_stored_and_dhan_off_is_an_empty_chain(tmp_path: Path) -> None:
    chain, expiries = await _offline(tmp_path).get_option_chain("NIFTY")
    assert chain.rows == [] and expiries
    assert (chain.spot, chain.futures_price, chain.forward_price, chain.india_vix) == (0, 0, 0, 0)


async def test_newest_day_is_found_even_if_the_newest_file_has_no_real_price(tmp_path: Path) -> None:
    write_parquet_partitions(tmp_path / "p", [_bar(datetime(2026, 10, 5, 9, 20), expiry=date(2026, 10, 6))])
    provider = ParquetHistoricalProvider(tmp_path / "p")
    assert provider.latest_date("NIFTY") == date(2026, 10, 5) and provider.latest_date("SENSEX") is None
    model = HistoricalOptionBar(
        datetime(2026, 11, 20, 9, 20), "NIFTY", EXP, 24350.0, "CE", 9, 9, 9, 9, 0, 0, 0.1, 24350.0, 0.0, "model"
    )
    write_parquet_partitions(tmp_path / "p", [model])
    assert provider.latest_date("NIFTY") == date(2026, 10, 5)
    write_parquet_partitions(tmp_path / "p", [_bar(datetime(2026, 11, 19, 9, 20))])
    assert provider.latest_date("NIFTY") == date(2026, 11, 19)
    assert provider.get_available_dates("NIFTY") == [date(2026, 10, 5), date(2026, 11, 19)]


@pytest.mark.parametrize("mode", ["SIMULATOR", "PAPER_LIVE"])
async def test_paper_order_without_a_price_is_refused(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path, mode: str
) -> None:
    broker = VirtualSimulatorBroker(market_provider=_offline(tmp_path))
    leg = OrderLegInstruction(
        leg_id="a", contract_id=CID, side="SELL", lots=1, lot_size=65, entry_price=Decimal(95)
    )
    async with sessions() as session:
        for action in ("OPEN_LEGS", "SQUARE_OFF_ALL"):
            req = BatchOrderRequest(trading_mode=mode, action=action, legs=[leg])  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="No price is available for .*24350 CE"):
                await broker.execute_orders(session=session, req=req, idempotency_key=uuid.uuid4())
        typed = leg.model_copy(update={"limit_price": Decimal(80)})
        req = BatchOrderRequest(trading_mode=mode, action="SQUARE_OFF_ALL", legs=[typed])  # type: ignore[arg-type]
        res = await broker.execute_orders(session=session, req=req, idempotency_key=uuid.uuid4())
    assert res.fills[0].fill_price == Decimal("80.00")


def test_expired_leg_without_a_stored_close_stays_open(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    # The expiry day itself was never recorded.
    write_parquet_partitions(tmp_path / "p", [_bar(datetime(2026, 11, 25, 9, 15), expiry=date(2026, 12, 1))])

    async def _db() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db_session] = _db
    app.dependency_overrides[get_historical_provider] = lambda: ParquetHistoricalProvider(tmp_path / "p")
    app.dependency_overrides[get_market_provider] = lambda: _offline(tmp_path)
    leg = {
        "leg_id": "a", "contract_id": CID, "symbol": "NIFTY", "exchange": "NSE_FNO", "expiry": EXP.isoformat(),
        "strike": 24350.0, "option_type": "CE", "side": "SELL", "lots": 1, "lot_size": 65, "entry_price": 95.0,
        "entry_iv": 0.14, "enabled": True, "status": "OPEN",
    }
    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/simulator/jump",
                json={
                    "symbol": "NIFTY", "target_dt": datetime(2026, 11, 25, 9, 15, tzinfo=IST).isoformat(),
                    "active_contracts": [CID], "open_legs": [leg],
                },
            )
    finally:
        app.dependency_overrides.clear()
    assert res.status_code == 200, res.text
    assert res.json()["settled_legs"] == [] and res.json()["leg_quotes"] == {}
