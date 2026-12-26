"""Regression tests for reported bugs: valid token shown as expired, far expiries, live OI decoding."""

from __future__ import annotations

import struct
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.core.calendar import IST, get_expiries
from app.providers.dhan_ws import DhanLiveMarketProvider, decode_dhan_binary_packet
from app.providers.mock_static import MockStaticProvider
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions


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


async def test_far_expiry_stays_selected_and_is_labelled_modelled(tmp_path: Path) -> None:
    write_parquet_partitions(tmp_path, _bars(NEAR, range(25_200, 26_250, 50)))
    provider = ParquetHistoricalProvider(tmp_path)
    as_of = datetime(2026, 12, 2, 9, 17, tzinfo=IST)

    near, _ = await provider.get_option_chain("NIFTY", expiry=NEAR, as_of=as_of)
    assert near.data_quality == "REAL"

    far, expiries = await provider.get_option_chain("NIFTY", expiry=FAR, as_of=as_of)
    assert far.expiry == FAR
    assert FAR in [e.expiry_date for e in expiries]
    assert far.data_quality == "MODELLED"
    assert all(r.is_modelled for r in far.rows)
    near_atm = next(r for r in near.rows if r.strike == 25_700)
    far_atm = next(r for r in far.rows if r.strike == 25_700)
    assert far_atm.ce_ltp > near_atm.ce_ltp  # more time value further out


async def test_partly_recorded_expiry_is_completed_around_real_prices(tmp_path: Path) -> None:
    write_parquet_partitions(
        tmp_path,
        _bars(NEAR, range(25_200, 26_250, 50)) + _bars(FAR, range(25_550, 25_900, 50)),
    )
    provider = ParquetHistoricalProvider(tmp_path)
    chain, _ = await provider.get_option_chain(
        "NIFTY", expiry=FAR, as_of=datetime(2026, 12, 2, 9, 17, tzinfo=IST)
    )
    assert chain.data_quality == "PARTIAL"
    by_strike = {r.strike: r for r in chain.rows}
    assert by_strike[25_700.0].is_modelled is False
    assert by_strike[25_700.0].ce_ltp == 120.0
    assert by_strike[26_100.0].is_modelled is True


async def test_modelled_bars_never_replace_or_mix_with_real_ones(tmp_path: Path) -> None:
    as_of = datetime(2026, 12, 2, 9, 17, tzinfo=IST)
    write_parquet_partitions(tmp_path, _bars(NEAR, range(25_600, 25_850, 50), "model"))
    chain, _ = await ParquetHistoricalProvider(tmp_path).get_option_chain("NIFTY", NEAR, as_of)
    assert chain.data_quality == "MODELLED"

    write_parquet_partitions(tmp_path, _bars(NEAR, range(25_200, 26_250, 50), "dhan"))
    write_parquet_partitions(tmp_path, _bars(NEAR, range(25_200, 26_250, 50), "model"))
    chain, _ = await ParquetHistoricalProvider(tmp_path).get_option_chain("NIFTY", NEAR, as_of)
    assert chain.data_quality == "REAL"


@pytest.mark.asyncio
async def test_positions_and_chain_show_the_same_day_while_dhan_is_off(tmp_path: Path) -> None:
    day, expiry = datetime(2026, 12, 3, 15, 29), date(2026, 12, 8)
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
