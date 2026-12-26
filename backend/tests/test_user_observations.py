"""Regression tests for reported bugs: valid token shown as expired, far expiries, live OI decoding."""

from __future__ import annotations

import struct
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.calendar import IST, future_contract_for, get_expiries, shift_to_previous_trading_day
from app.core.config import Settings
from app.core.contracts import build_option_contract_id
from app.db.models import Base
from app.providers.dhan_ws import (
    DhanLiveMarketProvider,
    LiveQuoteCacheEntry,
    decode_dhan_binary_packet,
)
from app.providers.mock_static import MockStaticProvider
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.historical_ingestor import (
    HistoricalOptionBar,
    drop_estimated_bars,
    write_parquet_partitions,
)
from app.services.parquet_persistence import (
    remove_estimated_prices,
    restore_parquet_from_db,
    save_parquet_dir_to_db,
)


def _manager() -> DhanTokenManager:
    mgr = DhanTokenManager()
    mgr.client_id = "1100000019"
    mgr.access_token = "valid-token"
    mgr.expires_at = datetime.now(UTC) + timedelta(hours=23, minutes=54)
    return mgr


def _near_expiry() -> date:
    return get_expiries("NIFTY", datetime.now(IST))[0].expiry_date


async def _load_chain(mgr: DhanTokenManager, tmp_path: Path, handler) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DhanLiveMarketProvider(
            mgr, DhanScripMaster(tmp_path / "scrip.csv"), None, None, http_client=client
        )
        await provider.get_option_chain("NIFTY", expiry=_near_expiry())


# --- OBS6: "I have added valid token from dhan still this error" -------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"errorType": "Invalid_Access", "errorCode": "DH-902", "errorMessage": "Not subscribed"},
        {"data": {"806": "Data APIs not Subscribed"}, "status": "failed"},
    ],
)
async def test_missing_data_subscription_is_not_reported_as_expired(tmp_path: Path, body) -> None:
    mgr = _manager()
    await _load_chain(mgr, tmp_path, lambda _r: httpx.Response(401, json=body))
    status = mgr.get_status()
    assert status.mode == "DATA_API_BLOCKED"
    assert status.trading_ready is True
    assert "Data API" in (status.message or "")
    assert mgr.token_expired is False
    assert mgr.has_live_credentials() is True
    assert mgr.market_data_ready() is False


async def test_unexplained_401_is_checked_against_profile_before_expiring(tmp_path: Path) -> None:
    def token_is_fine(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v2/profile":
            return httpx.Response(200, json={"dhanClientId": "1100000019", "dataPlan": "Active"})
        return httpx.Response(401, json={})

    mgr = _manager()
    await _load_chain(mgr, tmp_path, token_is_fine)
    assert mgr.token_expired is False

    mgr2 = _manager()
    await _load_chain(mgr2, tmp_path, lambda _r: httpx.Response(401, json={}))
    assert mgr2.get_status().mode == "TOKEN_EXPIRED"
    assert mgr2.get_status().seconds_remaining == 0


async def test_really_expired_token_is_still_reported(tmp_path: Path) -> None:
    mgr = _manager()
    await _load_chain(
        mgr, tmp_path, lambda _r: httpx.Response(401, json={"errorCode": "DH-901"})
    )
    assert mgr.get_status().mode == "TOKEN_EXPIRED"


@pytest.mark.parametrize(
    ("reason", "mode"),
    [(805, "LIVE_DHAN"), (806, "DATA_API_BLOCKED"), (807, "TOKEN_EXPIRED"), (809, "TOKEN_EXPIRED")],
)
def test_feed_disconnect_codes_follow_dhan_annexure(tmp_path: Path, reason: int, mode: str) -> None:
    mgr = _manager()
    provider = DhanLiveMarketProvider(mgr, DhanScripMaster(tmp_path / "s.csv"))
    provider.process_binary_message(struct.pack("<BHBIH", 50, 10, 2, 0, reason))
    assert mgr.get_status().mode == mode


async def test_data_block_clears_once_dhan_answers_again() -> None:
    mgr = _manager()
    mgr.mark_data_blocked("806", "Data APIs not subscribed")
    assert mgr.market_data_ready() is False
    mgr.mark_data_ok()
    assert mgr.market_data_ready() is True
    assert mgr.get_status().mode == "LIVE_DHAN"


# --- Live feed "Full" packet: byte offsets from Dhan's Live Market Feed documentation ----------


def test_full_packet_uses_documented_offsets() -> None:
    header = struct.pack("<BHBI", 8, 162, 2, 45001)
    body = struct.pack(
        "<fHIfIIIIIIffff",
        152.35, 65, 1_793_072_700, 150.1, 1_000_000, 5_000, 6_000,
        4_200_000, 4_500_000, 4_000_000, 140.0, 145.0, 160.0, 138.0,
    )
    depth = struct.pack("<IIHHff", 650, 1300, 3, 5, 152.30, 152.45) * 5
    raw = header + body + depth
    assert len(raw) == 162
    pkt = decode_dhan_binary_packet(raw)
    assert pkt is not None
    assert pkt.ltp == 152.35
    assert pkt.oi == 4_200_000
    assert (pkt.open, pkt.close, pkt.high, pkt.low) == (140.0, 145.0, 160.0, 138.0)
    assert (pkt.best_bid, pkt.best_ask) == (152.30, 152.45)


# --- OBS7: "Expiries other than the nearest can not be selected" -------------------------------

DAY = date(2026, 12, 2)
NEAR = date(2026, 12, 8)
FAR = date(2026, 12, 22)


def _bars(expiry: date, strikes: range, source: str = "dhan") -> list[HistoricalOptionBar]:
    out = []
    for minute in (15, 16, 17):
        ts = datetime(2026, 12, 2, 9, minute)
        for k in strikes:
            for opt in ("CE", "PE"):
                intrinsic = max(25_700 - k, 0) if opt == "CE" else max(k - 25_700, 0)
                px = intrinsic + 120.0
                out.append(
                    HistoricalOptionBar(
                        ts, "NIFTY", expiry, float(k), opt, px, px + 2, px - 2, px, 100, 5000,
                        0.14, 25_700.0, 25_725.0, source,
                    )
                )
    return out


AS_OF = datetime(2026, 12, 2, 9, 17, tzinfo=IST)


async def test_far_expiry_stays_selected_and_shows_no_price_when_none_was_recorded(tmp_path: Path) -> None:
    write_parquet_partitions(tmp_path, _bars(NEAR, range(25_200, 26_250, 50)))
    provider = ParquetHistoricalProvider(tmp_path)
    near, _ = await provider.get_option_chain("NIFTY", expiry=NEAR, as_of=AS_OF)
    assert len(near.rows) == 21

    far, expiries = await provider.get_option_chain("NIFTY", expiry=FAR, as_of=AS_OF)
    assert far.expiry == FAR and FAR in [e.expiry_date for e in expiries]
    assert far.rows == [] and far.spot == 25_700.0
    cid = build_option_contract_id("NSE_FNO", "NIFTY", FAR, 25_700, "CE")
    assert await provider.get_contract_quotes([cid], as_of=AS_OF) == {}


async def test_only_recorded_strikes_and_sides_have_a_price(tmp_path: Path) -> None:
    bars = [b for b in _bars(NEAR, range(25_550, 25_900, 50)) if (b.strike, b.option_type) != (25_850.0, "PE")]
    write_parquet_partitions(tmp_path, bars)
    provider = ParquetHistoricalProvider(tmp_path)
    chain, _ = await provider.get_option_chain("NIFTY", as_of=AS_OF)
    assert [r.strike for r in chain.rows] == [float(k) for k in range(25_550, 25_900, 50)]
    last = chain.rows[-1]
    assert last.ce_ltp == 120.0 and last.ce_iv > 0
    assert (last.pe_ltp, last.pe_iv, last.pe_delta) == (0, 0, 0)
    # Nobody recorded these, so they are not shown as if somebody had.
    assert (chain.futures_price, chain.india_vix, last.ce_bid, last.ce_ask) == (0, 0, 0, 0)
    assert chain.forward_price == 25_700.0  # worked out from the real call and put
    quotes = await provider.get_contract_quotes([last.ce_contract_id, last.pe_contract_id], as_of=AS_OF)
    assert list(quotes) == [last.ce_contract_id]


async def test_calculated_prices_of_older_versions_are_ignored_and_removed(tmp_path: Path) -> None:
    write_parquet_partitions(tmp_path, _bars(NEAR, range(25_600, 25_850, 50), "model"))
    provider = ParquetHistoricalProvider(tmp_path)
    assert provider.get_available_dates("NIFTY") == []
    with pytest.raises(FileNotFoundError):
        await provider.get_option_chain("NIFTY", NEAR, AS_OF)

    write_parquet_partitions(tmp_path, _bars(FAR, range(25_200, 26_250, 50)))
    assert provider.get_available_dates("NIFTY") == [DAY]
    chain, _ = await provider.get_option_chain("NIFTY", as_of=AS_OF)
    assert chain.expiry == FAR and len(chain.rows) == 21

    changed = drop_estimated_bars(tmp_path)
    assert len(changed) == 1 and drop_estimated_bars(tmp_path) == []
    with duckdb.connect() as con:
        left = con.execute(f"SELECT source, count(*) FROM '{changed[0]}' GROUP BY 1").fetchall()
    assert left == [("dhan", 3 * 21 * 2)]


async def test_calculated_prices_are_removed_from_the_backup_too(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/p.db", poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    store, fresh = tmp_path / "a", tmp_path / "b"
    write_parquet_partitions(store, _bars(NEAR, range(25_600, 25_850, 50), "model"))
    write_parquet_partitions(store, _bars(FAR, range(25_600, 25_850, 50)))
    old = [replace(b, symbol="SENSEX") for b in _bars(NEAR, range(25_600, 25_850, 50), "model")]
    write_parquet_partitions(store, old)
    async with async_sessionmaker(engine)() as session:
        assert await save_parquet_dir_to_db(session, store) == 2
        assert await remove_estimated_prices(session, store) == 2
        assert await remove_estimated_prices(session, store) == 0
        assert await restore_parquet_from_db(session, fresh) == 1
    await engine.dispose()
    provider = ParquetHistoricalProvider(fresh)
    assert provider.get_available_dates("NIFTY") == [DAY] and provider.get_available_dates("SENSEX") == []
    assert drop_estimated_bars(fresh) == []


def test_futures_shown_are_the_monthly_contract_that_really_trades() -> None:
    assert future_contract_for("NIFTY", NEAR) == "NSE_FNO:NIFTY:2026-12-29:FUT"
    assert future_contract_for("NIFTY", date(2026, 12, 29)) == "NSE_FNO:NIFTY:2026-12-29:FUT"


def test_production_refuses_made_up_prices() -> None:
    kw = {"market_data_source": "mock", "_env_file": None}
    assert Settings(environment="production", **kw).market_data_source == "auto"  # type: ignore[arg-type]
    assert Settings(environment="development", **kw).market_data_source == "mock"  # type: ignore[arg-type]


async def test_live_chain_holds_only_what_dhan_sent(tmp_path: Path) -> None:
    """Ticks and Dhan's chain are used as they are; nothing fills a gap, not even VIX or futures."""
    tokens = DhanTokenManager()
    tokens.client_id, tokens.access_token = "1", "t"
    tokens.expires_at = datetime.now(UTC) + timedelta(hours=5)
    expiry = get_expiries("NIFTY")[0].expiry_date

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("expirylist"):
            return httpx.Response(200, json={"data": [expiry.isoformat()]})
        if request.url.path.endswith("optionchain"):
            side = {"last_price": 100.0, "top_bid_price": 99.0, "top_ask_price": 101.0, "oi": 10, "previous_oi": 4}
            none = {"last_price": 0, "top_bid_price": 0, "top_ask_price": 0, "oi": 0}
            return httpx.Response(200, json={"data": {"last_price": 25_000.0, "oc": {
                "25000": {"ce": side, "pe": side}, "25050": {"ce": side, "pe": none}, "25100": {"ce": none, "pe": none},
            }}})
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        provider = DhanLiveMarketProvider(tokens, DhanScripMaster(tmp_path / "s.csv"), http_client=client)
        for ticking in (False, True):
            if ticking:
                provider.ticks["IDX_I:NIFTY:SPOT"] = LiveQuoteCacheEntry(25_010.0, 0, 0)
            chain, _ = await provider.get_option_chain("NIFTY", expiry=expiry)
            assert [(r.strike, r.ce_ltp, r.pe_ltp) for r in chain.rows] == [(25_000.0, 100, 100), (25_050.0, 100, 0)]
            assert (chain.rows[0].ce_bid, chain.rows[0].ce_ask, chain.rows[0].ce_oi_change) == (99, 101, 6)
            assert (chain.futures_price, chain.india_vix, chain.day_open) == (0, 0, 0)
        ids = [chain.rows[1].ce_contract_id, chain.rows[1].pe_contract_id, chain.futures_contract_id]
        assert list(await provider.get_contract_quotes(ids)) == ids[:1]
        provider.ticks[ids[2]] = LiveQuoteCacheEntry(25_060.0, 25_059.0, 25_061.0)
        assert (await provider.get_contract_quotes(ids))[ids[2]].ltp == 25_060.0


@pytest.mark.asyncio
async def test_positions_and_chain_show_the_same_day_while_dhan_is_off(tmp_path: Path) -> None:
    last_day = shift_to_previous_trading_day(datetime.now(IST).date() - timedelta(days=1))
    day, expiry = datetime(last_day.year, last_day.month, last_day.day, 15, 29), _near_expiry()
    bars = [
        HistoricalOptionBar(day, "NIFTY", expiry, 25300.0, kind, px, px, px, px, 100, 100, 0.13, 25260.0, 25280.0)
        for kind, px in (("CE", 142.5), ("PE", 156.3))
    ]
    write_parquet_partitions(tmp_path / "parquet", bars)
    provider = DhanLiveMarketProvider(
        DhanTokenManager(),
        DhanScripMaster(tmp_path / "s.csv"),
        mock_fallback=MockStaticProvider(),
        parquet_provider=ParquetHistoricalProvider(parquet_dir=tmp_path / "parquet"),
    )
    chain, _ = await provider.get_option_chain("NIFTY", expiry=expiry)
    row = next(r for r in chain.rows if r.strike == 25300.0)
    quotes = await provider.get_contract_quotes([row.ce_contract_id, row.pe_contract_id])

    assert [q.ltp for q in quotes.values()] == [row.ce_ltp, row.pe_ltp] == [142.5, 156.3]
    assert not any(q.is_live for q in quotes.values())


@pytest.mark.asyncio
async def test_a_past_moment_is_never_answered_with_live_prices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    last_day = shift_to_previous_trading_day(datetime.now(IST).date() - timedelta(days=1))
    moment, expiry = datetime(last_day.year, last_day.month, last_day.day, 10, 0), _near_expiry()
    bars = [
        HistoricalOptionBar(moment, "NIFTY", expiry, 25300.0, kind, px, px, px, px, 100, 100, 0.13, 25260.0, 25280.0)
        for kind, px in (("CE", 142.5), ("PE", 156.3))
    ]
    write_parquet_partitions(tmp_path / "parquet", bars)
    provider = DhanLiveMarketProvider(
        DhanTokenManager(),
        DhanScripMaster(tmp_path / "s.csv"),
        mock_fallback=None,
        parquet_provider=ParquetHistoricalProvider(parquet_dir=tmp_path / "parquet"),
    )
    call = f"NSE_FNO:NIFTY:{expiry.isoformat()}:25300:CE"
    monkeypatch.setattr(provider.token_manager, "market_data_ready", lambda: True)
    provider.ticks["IDX_I:NIFTY:SPOT"] = LiveQuoteCacheEntry(26_000.0, 25_999.0, 26_001.0)
    provider.ticks[call] = LiveQuoteCacheEntry(700.0, 699.0, 701.0)

    then = moment.replace(tzinfo=IST)
    chain, _ = await provider.get_option_chain("NIFTY", expiry=expiry, as_of=then)
    assert (chain.spot, chain.rows[0].ce_ltp) == (25260.0, 142.5)
    assert (await provider.get_contract_quotes([call], as_of=then))[call].ltp == 142.5
    unknown, _ = await provider.get_option_chain("NIFTY", as_of=then - timedelta(days=60))
    assert unknown.spot == 0 and not any(r.ce_ltp for r in unknown.rows)
