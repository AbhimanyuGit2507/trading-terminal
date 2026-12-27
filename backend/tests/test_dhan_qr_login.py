"""Logging in on Dhan's own page from a QR code: whose token, who may finish it, and what is kept."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import main as app_main
from app.api.deps import get_account_hub, get_qr_logins, get_token_manager
from app.api.v1 import dhan_login as api
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import SystemSettingModel
from app.db.session import get_db_session
from app.services import dhan_auth, dhan_login
from app.services.accounts import AccountError
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_login import DhanQrLogins

DAD, MUM = "1000000001", "1000000002"
KEY = {"client_id": DAD, "api_key": "key-dad-1", "api_secret": "secret-dad-1"}
PASS = {"X-Terminal-Key": "the-passcode"}
BASE = "/api/v1/dhan-login"


class Dhan:
    """Dhan's login service. `who` is the person who logs in on the phone."""

    def __init__(self) -> None:
        self.who = DAD
        self.used: set[str] = set()
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, query = request.url.path, dict(request.url.params)
        self.calls.append(f"{request.method} {path}")
        if path == "/v2/profile":
            client = request.headers["access-token"].removeprefix("token-")
            return httpx.Response(200, json={"dhanClientId": client, "dhanClientName": "X", "tokenValidity": ""})
        if request.headers.get("app_secret") != "secret-dad-1":
            return httpx.Response(401, json={"status": "error", "message": "Invalid App ID or Secret"})
        if (request.method, path) == ("POST", "/app/generate-consent"):
            assert query == {"client_id": DAD}
            return httpx.Response(200, json={"consentAppId": "consent-1", "status": "success"})
        if (request.method, path) == ("GET", "/app/consumeApp-consent"):
            if not query["tokenId"].startswith("good-code") or query["tokenId"] in self.used:
                return httpx.Response(400, json={"message": "Invalid Token ID"})
            self.used.add(query["tokenId"])
            return httpx.Response(200, json={"dhanClientId": self.who, "accessToken": f"token-{self.who}"})
        raise AssertionError(path)


class Hub:
    def __init__(self) -> None:
        self.mum = DhanTokenManager(slot="DHAN:mum1")

    def get(self, account_id: str) -> Any:
        if account_id != "mum1":
            raise AccountError("That account no longer exists.")
        return type("A", (), {"tokens": self.mum})()

    async def note_main_holdings(self, _: Any) -> None: ...


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db", poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    dhan, main, hub, logins = Dhan(), DhanTokenManager(), Hub(), DhanQrLogins()

    async def db() -> Any:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            yield session

    for module in (dhan_auth, dhan_login):
        monkeypatch.setattr(module, "create_dhan_httpx_client",
                            lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(dhan)))
    monkeypatch.setattr(api, "schedule_recent_nifty_sync", lambda _: None)
    monkeypatch.setattr(get_settings(), "terminal_access_key", "the-passcode")
    app_main.app.dependency_overrides = {
        get_db_session: db, get_account_hub: lambda: hub, get_token_manager: lambda: main,
        get_qr_logins: lambda: logins,
    }
    client = TestClient(app_main.app)  # not started: only these calls are under test

    async def stored() -> dict[str, str]:
        async with sessions() as session:
            return {r.key: r.value_json for r in (await session.execute(select(SystemSettingModel))).scalars()}

    yield type("W", (), {"dhan": dhan, "main": main, "hub": hub, "logins": logins, "http": client, "stored": staticmethod(stored)})
    app_main.app.dependency_overrides = {}


def come_back(world: Any, code: str = "good-code-1", account: str = "main") -> httpx.Response:
    return world.http.post(f"{BASE}/return", json={"account": account, "token_id": code})


async def test_scan_connects_the_account_and_keeps_the_key_secret(world: Any) -> None:
    http = world.http
    assert http.get(f"{BASE}/main", headers=PASS).json()["key_saved"] is False
    begun = http.post(f"{BASE}/main/start", json=KEY, headers=PASS)
    assert begun.json()["login_url"] == "https://auth.dhan.co/login/consentApp-login?consentAppId=consent-1"
    assert http.get(f"{BASE}/main", headers=PASS).json()["state"] == "WAITING"

    assert come_back(world).json() == {"connected": True}  # the phone has no passcode
    assert (world.main.client_id, world.main.access_token) == (DAD, f"token-{DAD}")
    status = http.get(f"{BASE}/main", headers=PASS).json()
    assert (status["state"], status["key_saved"], status["client_id_masked"]) == ("DONE", True, "10******01")
    assert come_back(world).status_code == 200  # the phone loads its page again
    assert come_back(world, "good-code-2").status_code == 400  # but nobody else can use the same request

    kept = str(await world.stored())
    assert "key-dad-1" not in kept and "secret-dad-1" not in kept
    assert http.post(f"{BASE}/main/start", json={}, headers=PASS).status_code == 200  # next day: no typing

    assert http.delete(f"{BASE}/main", headers=PASS).status_code == 204
    assert await world.stored() == {}
    assert http.post(f"{BASE}/main/start", json={}, headers=PASS).status_code == 400


def test_only_the_return_address_is_open(world: Any) -> None:
    assert world.http.post(f"{BASE}/main/start", json=KEY).status_code == 401
    assert world.http.get(f"{BASE}/main").status_code == 401
    assert world.http.delete(f"{BASE}/main").status_code == 401
    assert come_back(world).status_code == 400  # nothing was asked for
    assert come_back(world, account="nobody").status_code == 400
    assert world.dhan.calls == []


def test_a_wrong_key_is_not_saved(world: Any) -> None:
    bad = world.http.post(f"{BASE}/main/start", json=KEY | {"api_secret": "wrong"}, headers=PASS)
    assert (bad.status_code, bad.json()["detail"]) == (400, "Dhan refused: Invalid App ID or Secret")
    half = world.http.post(f"{BASE}/main/start", json={"client_id": DAD}, headers=PASS)
    assert half.status_code == 400
    assert world.http.get(f"{BASE}/main", headers=PASS).json() == {
        "key_saved": False, "client_id_masked": None, "state": "NONE", "problem": None}


def test_someone_elses_login_is_refused_and_can_be_repeated(world: Any) -> None:
    world.http.post(f"{BASE}/mum1/start", json=KEY, headers=PASS)
    world.dhan.who = MUM
    assert "different Dhan account" in come_back(world, account="mum1").json()["detail"]
    assert world.hub.mum.access_token is None
    status = world.http.get(f"{BASE}/mum1", headers=PASS).json()
    assert status["state"] == "WAITING" and "different" in status["problem"]
    world.dhan.who = DAD
    assert come_back(world, "good-code-2", "mum1").status_code == 200
    assert world.hub.mum.access_token and world.main.access_token is None


def test_a_request_ends_by_time_and_after_too_many_codes(world: Any) -> None:
    world.http.post(f"{BASE}/main/start", json=KEY, headers=PASS)
    for i in range(10):
        assert come_back(world, f"guess-number-{i}").status_code == 400
    assert "no longer open" in come_back(world).json()["detail"]
    assert world.http.get(f"{BASE}/main", headers=PASS).json()["state"] == "EXPIRED"
    world.http.post(f"{BASE}/main/start", json={}, headers=PASS)
    world.logins._open["DHAN"].until = datetime.now(UTC) - timedelta(seconds=1)
    assert "no longer open" in come_back(world).json()["detail"]
    assert world.main.access_token is None
    assert come_back(world, "bad code!").status_code == 422
