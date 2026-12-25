"""The automation endpoints: what the page can and can't do."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.deps import get_eod_history, get_market_provider
from app.db.base import Base
from app.db.session import get_db_session
from app.main import app
from app.providers.mock_static import MockStaticProvider
from app.services.eod_history import EodHistoryService
from tests.test_condor_automation import _store

URL = "/api/v1/automation"


@pytest.fixture
async def _db(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/api.db", poolclass=NullPool)
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(db, expire_on_commit=False)
    await db.dispose()


@pytest.fixture
def client(tmp_path: Path, _db: async_sessionmaker[AsyncSession]) -> Iterator[TestClient]:
    async def session() -> AsyncIterator[AsyncSession]:
        async with _db() as s:
            yield s

    async def back_up() -> None: ...

    history = EodHistoryService(tmp_path / "prices", back_up)
    app.dependency_overrides[get_db_session] = session
    app.dependency_overrides[get_eod_history] = lambda: history
    app.dependency_overrides[get_market_provider] = lambda: MockStaticProvider(deterministic=True)
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_without_prices_everything_says_so(client: TestClient) -> None:
    assert client.get(f"{URL}/history").json()["days"] == 0
    assert client.get(f"{URL}/sell-check").status_code == 404
    test = client.post(f"{URL}/condor/test", json={})
    assert test.status_code == 400 and "Download" in test.json()["detail"]
    assert client.post(f"{URL}/paper", json={"name": "Condor"}).status_code == 400


def test_test_check_and_paper_rule(client: TestClient, tmp_path: Path) -> None:
    _store(tmp_path / "prices")
    status = client.get(f"{URL}/history").json()
    assert status["last_day"] == date(2026, 12, 1).isoformat() and not status["running"]

    result = client.post(f"{URL}/condor/test", json={"rule": {"wing_points": 300}}).json()
    assert result["overall"]["trades"] == 5
    assert client.post(f"{URL}/condor/test", json={"rule": {"wing_points": 75}}).status_code == 422

    check = client.get(f"{URL}/sell-check").json()
    assert check["source"] == "nse_close"
    assert check["edge"] == pytest.approx(check["implied_vol"] - check["realised_vol"], abs=0.02)

    rule = client.post(f"{URL}/paper", json={"name": "Condor"}).json()
    assert rule["active"] and rule["trades"] == [] and rule["trading_days"] == 0
    paused = client.patch(f"{URL}/paper/{rule['id']}", json={"active": False}).json()
    assert not paused["active"]
    assert client.delete(f"{URL}/paper/{rule['id']}").status_code == 204
    assert client.get(f"{URL}/paper").json() == []
    assert client.delete(f"{URL}/paper/{rule['id']}").status_code == 404
