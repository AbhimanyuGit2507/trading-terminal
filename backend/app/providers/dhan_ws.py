"""DhanHQ v2.5 Live REST Option Chain + Binary WebSocket MarketDataProvider."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import struct
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime
from datetime import time as clock_time
from typing import TYPE_CHECKING, Any

import httpx
import numpy as np
import websockets

from app.core.calendar import (
    IST,
    ExpiryInfo,
    InstrumentSpec,
    get_instrument_spec,
    round_to_tick,
    time_to_expiry_years,
    to_ist,
)
from app.core.calendar import (
    get_expiries as calendar_get_expiries,
)
from app.core.config import get_settings
from app.core.contracts import (
    build_future_contract_id,
    build_option_contract_id,
    build_spot_contract_id,
    parse_contract_id,
)
from app.core.network import create_dhan_httpx_client, get_egress_proxy_url
from app.quant.black76 import (
    compute_synthetic_forward,
    greeks_black76_scalar,
    greeks_black76_vectorized,
    implied_volatility_black76,
)
from app.quant.mock_chain import DEFAULT_VIX, MockChainData, MockOptionRow
from app.schemas.domain import (
    FeedStatus,
    IndexSymbol,
    LegQuoteSchema,
    OptionChainRowSchema,
    WsTickFrameSchema,
)
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_errors import DATA_PLAN_MESSAGE
from app.services.dhan_scrip_master import BINARY_SEG_CODE_TO_NAME, DhanScripMaster

if TYPE_CHECKING:
    from app.providers.mock_static import MockStaticProvider
    from app.providers.parquet_hist import ParquetHistoricalProvider

logger = logging.getLogger(__name__)

DHAN_FEED_WS_BASE = "wss://api-feed.dhan.co"
DHAN_OPTION_CHAIN_URL = "https://api.dhan.co/v2/optionchain"
DHAN_EXPIRY_LIST_URL = "https://api.dhan.co/v2/optionchain/expirylist"
DHAN_INTRADAY_CHART_URL = "https://api.dhan.co/v2/charts/intraday"

_UNDERLYING_SCRIP_ID: dict[str, int] = {
    "NIFTY": 13,
    "BANKNIFTY": 25,
    "FINNIFTY": 27,
    "SENSEX": 51,
}

# Dhan binary packet formats (little-endian)
_HEADER_FMT = "<BHBI"
_HEADER_SIZE = struct.calcsize(_HEADER_FMT)  # 8 bytes
_TICKER_BODY_FMT = "<fI"  # ltp, ltt
_OI_BODY_FMT = "<I"  # oi
_QUOTE_BODY_FMT = "<fHIfIIIffff"  # 42 bytes => 50 bytes total with 8-byte header
# Full packet: ltp..buy qty, then oi / day-high oi / day-low oi, then open/close/high/low, then depth
_FULL_BODY_FMT = "<fHIfIIIIIIffff"  # 54 bytes => depth starts at byte 62
_DEPTH_LEVEL_FMT = "<IIHHff"  # bid qty, ask qty, bid orders, ask orders, bid price, ask price

# Feed disconnect reasons (Annexure: Data API errors)
_WS_TOKEN_INVALID = frozenset({807, 808, 809, 810})
_WS_NO_DATA_PLAN = 806
_WS_TOO_MANY = 805
_WS_TOO_MANY_BACKOFF_S = 60.0
# A REST snapshot older than this must not be used to price a live order.
_LIVE_SNAPSHOT_MAX_AGE_S = 15.0


@dataclass(frozen=True, slots=True)
class DecodedDhanPacket:
    feed_code: int
    message_length: int
    exchange_segment: str
    security_id: str
    ltp: float | None = None
    ltq: int | None = None
    ltt: int | None = None
    avg_price: float | None = None
    volume: int | None = None
    total_sell_qty: int | None = None
    total_buy_qty: int | None = None
    open: float | None = None
    close: float | None = None
    high: float | None = None
    low: float | None = None
    oi: int | None = None
    best_bid: float | None = None
    best_ask: float | None = None
    disconnect_reason: int | None = None


def decode_dhan_binary_packet(packet: bytes) -> DecodedDhanPacket | None:
    """Decode DhanHQ v2 little-endian binary market feed packets."""
    if len(packet) < _HEADER_SIZE:
        return None

    feed_code, msg_len, seg_code, sec_id = struct.unpack(_HEADER_FMT, packet[:_HEADER_SIZE])
    seg_name = BINARY_SEG_CODE_TO_NAME.get(seg_code, str(seg_code))
    sec_str = str(sec_id)
    body = packet[_HEADER_SIZE:]

    if feed_code == 50 and len(body) >= 2:
        (reason,) = struct.unpack("<H", body[:2])
        return DecodedDhanPacket(
            feed_code=feed_code,
            message_length=msg_len,
            exchange_segment=seg_name,
            security_id=sec_str,
            disconnect_reason=reason,
        )

    if feed_code == 2 and len(body) >= struct.calcsize(_TICKER_BODY_FMT):
        ltp, ltt = struct.unpack(_TICKER_BODY_FMT, body[: struct.calcsize(_TICKER_BODY_FMT)])
        return DecodedDhanPacket(
            feed_code=feed_code,
            message_length=msg_len,
            exchange_segment=seg_name,
            security_id=sec_str,
            ltp=round(float(ltp), 2),
            ltt=int(ltt),
        )

    if feed_code == 5 and len(body) >= struct.calcsize(_OI_BODY_FMT):
        (oi_val,) = struct.unpack(_OI_BODY_FMT, body[: struct.calcsize(_OI_BODY_FMT)])
        return DecodedDhanPacket(
            feed_code=feed_code,
            message_length=msg_len,
            exchange_segment=seg_name,
            security_id=sec_str,
            oi=int(oi_val),
        )

    body_fmt = _FULL_BODY_FMT if feed_code == 8 else _QUOTE_BODY_FMT
    body_sz = struct.calcsize(body_fmt)
    if feed_code in (4, 8) and len(body) >= body_sz:
        fields = struct.unpack(body_fmt, body[:body_sz])
        ltp, ltq, ltt, avg_px, vol, tot_sell, tot_buy = fields[:7]
        open_px, close_px, high_px, low_px = fields[-4:]

        oi_val: int | None = None
        best_bid: float | None = None
        best_ask: float | None = None
        if feed_code == 8:
            oi_val = int(fields[7])
            depth = body[body_sz:]
            if len(depth) >= struct.calcsize(_DEPTH_LEVEL_FMT):
                *_, bid_f, ask_f = struct.unpack(_DEPTH_LEVEL_FMT, depth[:20])
                if bid_f > 0:
                    best_bid = round(float(bid_f), 2)
                if ask_f > 0:
                    best_ask = round(float(ask_f), 2)

        return DecodedDhanPacket(
            feed_code=feed_code,
            message_length=msg_len,
            exchange_segment=seg_name,
            security_id=sec_str,
            ltp=round(float(ltp), 2),
            ltq=int(ltq),
            ltt=int(ltt),
            avg_price=round(float(avg_px), 2),
            volume=int(vol),
            total_sell_qty=int(tot_sell),
            total_buy_qty=int(tot_buy),
            open=round(float(open_px), 2),
            close=round(float(close_px), 2),
            high=round(float(high_px), 2),
            low=round(float(low_px), 2),
            oi=oi_val,
            best_bid=best_bid,
            best_ask=best_ask,
        )

    return None


@dataclass
class LiveQuoteCacheEntry:
    ltp: float
    bid: float
    ask: float
    oi: int = 0
    volume: int = 0
    updated_at: datetime | None = None


class DhanLiveMarketProvider:
    """MarketDataProvider backed by DhanHQ v2 REST Option Chain + Binary WS + Parquet archive."""

    def __init__(
        self,
        token_manager: DhanTokenManager,
        scrip_master: DhanScripMaster,
        mock_fallback: MockStaticProvider | None = None,
        parquet_provider: ParquetHistoricalProvider | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.token_manager = token_manager
        self.scrip_master = scrip_master
        self.mock_fallback = mock_fallback
        self.parquet_provider = parquet_provider
        self._http_client = http_client

        self.ticks: dict[str, LiveQuoteCacheEntry] = {}
        self._subscribed_keys: set[tuple[str, str]] = set()
        self._desired_contracts: set[str] = set()
        self._ws: Any = None
        self._ws_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._connected_ws = False
        self._ws_retry_after_s = 0.0

        # Short TTL caches for Dhan REST calls so option chain & expiries stay fast & under rate limits
        self._expiry_cache: dict[str, tuple[float, list[ExpiryInfo]]] = {}
        self._rest_chain_cache: dict[tuple[str, date], tuple[float, MockChainData]] = {}
        self._rest_chain_cooldown_until: dict[tuple[str, date], float] = {}
        self._rest_chain_locks: dict[tuple[str, date], asyncio.Lock] = {}
        self._day_open_cache: dict[tuple[str, date], tuple[float, float]] = {}
        self._sub_diff_lock = asyncio.Lock()

        self.token_manager.register_reload_listener(self.hot_reload)

    @property
    def feed_status(self) -> FeedStatus:
        return self.token_manager.get_status().mode

    def _dhan_headers(self) -> dict[str, str] | None:
        if not self.token_manager.market_data_ready():
            return None
        return {
            "access-token": str(self.token_manager.access_token),
            "client-id": str(self.token_manager.client_id),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _post_dhan(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> httpx.Response:
        if self._http_client is not None:
            return await self._http_client.post(url, headers=headers, json=body)
        async with create_dhan_httpx_client(timeout=8.0) as client:
            return await client.post(url, headers=headers, json=body)

    async def hot_reload(
        self,
        client_id: str | None,
        access_token: str | None,
        active: bool,
    ) -> None:
        """Stop any existing Dhan WS loop and reconnect cleanly if credentials are active."""
        await self.stop()
        self._expiry_cache.clear()
        self._rest_chain_cache.clear()
        self._rest_chain_cooldown_until.clear()
        if active and client_id and access_token:
            await self.scrip_master.ensure_loaded()
            self._stop_event.clear()
            self._ws_task = asyncio.create_task(self._ws_loop(client_id, access_token))

    def _forget_feed_state(self) -> None:
        """After any disconnect: resubscribe from scratch and never show old ticks as live."""
        self._connected_ws = False
        self._subscribed_keys.clear()
        self.ticks.clear()

    async def stop(self) -> None:
        self._stop_event.set()
        self._forget_feed_state()
        if self._ws is not None:
            with suppress(websockets.WebSocketException, OSError):
                await self._ws.close()
            self._ws = None
        if self._ws_task is not None:
            self._ws_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._ws_task
            self._ws_task = None

    def compute_subscription_diff(
        self, desired_contracts: set[str]
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """Compute Dhan RequestCode 21 (sub) and 22 (unsub) instrument diffs."""
        desired_keys: set[tuple[str, str]] = set()
        for cid in desired_contracts:
            mapped = self.scrip_master.to_dhan(cid)
            if mapped is not None:
                desired_keys.add(mapped)

        to_add = [
            {"ExchangeSegment": seg, "SecurityId": sec_id}
            for seg, sec_id in sorted(desired_keys - self._subscribed_keys)
        ]
        to_remove = [
            {"ExchangeSegment": seg, "SecurityId": sec_id}
            for seg, sec_id in sorted(self._subscribed_keys - desired_keys)
        ]
        return to_add, to_remove

    async def _send_subscription_diff(self, ws: Any, desired_contracts: set[str]) -> None:
        async with self._sub_diff_lock:
            to_add, to_remove = self.compute_subscription_diff(desired_contracts)
            for batch_start in range(0, len(to_remove), 100):
                chunk = to_remove[batch_start : batch_start + 100]
                await ws.send(
                    json.dumps(
                        {
                            "RequestCode": 22,
                            "InstrumentCount": len(chunk),
                            "InstrumentList": chunk,
                        }
                    )
                )
                for item in chunk:
                    key = (item["ExchangeSegment"], item["SecurityId"])
                    self._subscribed_keys.discard(key)
                    stale_cid = self.scrip_master.to_contract(*key)
                    if stale_cid is not None:
                        self.ticks.pop(stale_cid, None)

            for batch_start in range(0, len(to_add), 100):
                chunk = to_add[batch_start : batch_start + 100]
                await ws.send(
                    json.dumps(
                        {
                            "RequestCode": 21,
                            "InstrumentCount": len(chunk),
                            "InstrumentList": chunk,
                        }
                    )
                )
                for item in chunk:
                    self._subscribed_keys.add((item["ExchangeSegment"], item["SecurityId"]))

    def _handle_feed_disconnect(self, reason: int | None) -> None:
        if reason in _WS_TOKEN_INVALID:
            self.token_manager.mark_token_expired(
                f"Dhan closed the live feed: access token invalid or expired (code {reason})."
            )
        elif reason == _WS_NO_DATA_PLAN:
            self.token_manager.mark_data_blocked(str(reason), DATA_PLAN_MESSAGE)
        elif reason == _WS_TOO_MANY:
            logger.warning("Dhan live feed: too many connections (805); waiting before reconnect")
            self._ws_retry_after_s = _WS_TOO_MANY_BACKOFF_S
        else:
            logger.warning("Dhan live feed closed by server (code %s)", reason)

    def process_binary_message(self, payload: bytes) -> None:
        from app.services.market_schedule import get_market_schedule

        pkt = decode_dhan_binary_packet(payload)
        if pkt is None:
            return
        if pkt.feed_code == 50:
            self._handle_feed_disconnect(pkt.disconnect_reason)
            return

        cid = self.scrip_master.to_contract(pkt.exchange_segment, pkt.security_id)
        if cid is None:
            return

        sched = get_market_schedule()
        if (
            sched.freeze_off_market_hours
            and not sched.is_market_open_at(datetime.now(IST))[0]
            and cid in self.ticks
        ):
            return

        prev = self.ticks.get(cid)
        def _finite_pos(val: float | None, fallback: float) -> float:
            if val is not None and math.isfinite(val) and val > 0:
                return float(val)
            return fallback

        ltp = _finite_pos(pkt.ltp, prev.ltp if prev else 0.0)
        bid = _finite_pos(pkt.best_bid, prev.bid if prev else ltp)
        ask = _finite_pos(pkt.best_ask, prev.ask if prev else ltp)
        oi = int(pkt.oi) if pkt.oi is not None else (prev.oi if prev else 0)
        vol = int(pkt.volume) if pkt.volume is not None else (prev.volume if prev else 0)
        self.ticks[cid] = LiveQuoteCacheEntry(
            ltp=ltp,
            bid=bid,
            ask=ask,
            oi=oi,
            volume=vol,
            updated_at=datetime.now(IST),
        )

    async def _ws_loop(self, client_id: str, access_token: str) -> None:
        backoff = 1.0
        ws_url = f"{DHAN_FEED_WS_BASE}?version=2&token={access_token}&clientId={client_id}&authType=2"
        while not self._stop_event.is_set() and self.token_manager.has_live_credentials():
            if not self.token_manager.market_data_ready():
                await asyncio.sleep(5.0)
                continue
            connected_at = time.monotonic()
            try:
                ws_proxy = (
                    get_egress_proxy_url() if get_settings().static_egress_proxy_for_ws else None
                )
                async with websockets.connect(
                    ws_url, ping_interval=20, ping_timeout=10, proxy=ws_proxy
                ) as ws:
                    self._ws = ws
                    self._connected_ws = True
                    await self._send_subscription_diff(ws, self._desired_contracts)
                    async for message in ws:
                        if isinstance(message, bytes):
                            self.process_binary_message(message)
                        if self._stop_event.is_set():
                            break
            except asyncio.CancelledError:
                raise
            except (websockets.WebSocketException, OSError, TimeoutError) as exc:
                logger.warning("Dhan live feed disconnected (%s)", exc.__class__.__name__)

            # Reached on errors AND on a clean close by the server.
            self._forget_feed_state()
            self._ws = None
            if self._stop_event.is_set():
                break
            if time.monotonic() - connected_at > 60.0:
                backoff = 1.0
            await asyncio.sleep(max(backoff, self._ws_retry_after_s))
            self._ws_retry_after_s = 0.0
            backoff = min(30.0, backoff * 2.0)

    def _update_desired_subscriptions(
        self, symbol: str, expiry: date, strikes: list[float], active_contracts: list[str]
    ) -> None:
        spec = get_instrument_spec(symbol, expiry)
        desired: set[str] = {
            build_spot_contract_id(symbol),
            "IDX_I:INDIAVIX:SPOT",
            build_future_contract_id(spec.exchange, symbol, expiry),
        }
        for k in strikes:
            desired.add(build_option_contract_id(spec.exchange, symbol, expiry, k, "CE"))
            desired.add(build_option_contract_id(spec.exchange, symbol, expiry, k, "PE"))
        desired.update(active_contracts)

        changed = desired != self._desired_contracts
        self._desired_contracts = desired
        if changed and self._ws is not None and self._connected_ws:
            asyncio.create_task(self._send_subscription_diff(self._ws, desired))

    async def _fetch_day_open_rest(self, symbol: str, today: date, spot_fallback: float) -> float:
        cached = self._day_open_cache.get((symbol, today))
        now_mono = time.monotonic()
        if cached and now_mono - cached[0] < 60.0:
            return cached[1]
        headers = self._dhan_headers()
        scrip_id = _UNDERLYING_SCRIP_ID.get(symbol)
        if not headers or not scrip_id:
            return spot_fallback
        try:
            resp = await self._post_dhan(
                DHAN_INTRADAY_CHART_URL,
                headers,
                {
                    "securityId": str(scrip_id),
                    "exchangeSegment": "IDX_I",
                    "instrument": "INDEX",
                    "interval": "1",
                    "oi": False,
                    "fromDate": f"{today.isoformat()} 09:15:00",
                    "toDate": f"{today.isoformat()} 15:30:00",
                },
            )
            if resp.status_code < 400:
                opens = resp.json().get("open") or []
                if isinstance(opens, list) and opens and float(opens[0]) > 0:
                    val = round(float(opens[0]), 2)
                    self._day_open_cache[(symbol, today)] = (now_mono, val)
                    return val
        except (httpx.HTTPError, ValueError):
            pass
        return spot_fallback

    async def _fetch_rest_option_chain(
        self, sym: str, chosen_expiry: date, now_ist: datetime
    ) -> MockChainData | None:
        from app.services.market_schedule import resolve_effective_as_of

        cache_key = (sym, chosen_expiry)
        lock = self._rest_chain_locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            now_mono = time.monotonic()
            cached = self._rest_chain_cache.get(cache_key)
            _, is_frozen = resolve_effective_as_of(None)
            if is_frozen and cached is not None:
                return cached[1]
            if cached and now_mono - cached[0] < 3.5:
                return cached[1]
            if now_mono < self._rest_chain_cooldown_until.get(cache_key, 0.0):
                return cached[1] if cached else None

            headers = self._dhan_headers()
            scrip_id = _UNDERLYING_SCRIP_ID.get(sym)
            if not headers or not scrip_id:
                return None

            try:
                resp = await self._post_dhan(
                    DHAN_OPTION_CHAIN_URL,
                    headers,
                    {
                        "UnderlyingScrip": scrip_id,
                        "UnderlyingSeg": "IDX_I",
                        "Expiry": chosen_expiry.isoformat(),
                    },
                )
            except httpx.HTTPError:
                return cached[1] if cached else None

            if resp.status_code >= 400:
                verdict = await self.token_manager.handle_rejection(
                    resp, data_api=True, http_client=self._http_client
                )
                if verdict in ("TOKEN_EXPIRED", "DATA_BLOCKED"):
                    return None
                self._rest_chain_cooldown_until[cache_key] = time.monotonic() + 5.0
                return cached[1] if cached else None
            self.token_manager.mark_data_ok()

            try:
                payload = resp.json()
            except ValueError:
                return cached[1] if cached else None
            data = payload.get("data", payload) if isinstance(payload, dict) else {}
            spot_val = float(data.get("last_price") or 0.0)
            oc_map = data.get("oc") or {}
            if not isinstance(oc_map, dict) or not oc_map or spot_val <= 0:
                return None

            spec = get_instrument_spec(sym, chosen_expiry)
            t_years = max(time_to_expiry_years(now_ist, chosen_expiry), 1.0 / (365.0 * 24.0))
            vix_cid = "IDX_I:INDIAVIX:SPOT"
            vix_val = (
                self.ticks[vix_cid].ltp
                if vix_cid in self.ticks and self.ticks[vix_cid].ltp > 0
                else DEFAULT_VIX
            )
            fut_cid = build_future_contract_id(spec.exchange, sym, chosen_expiry)
            fut_tick = self.ticks.get(fut_cid)
            fut_val = (
                fut_tick.ltp
                if fut_tick is not None and fut_tick.ltp > 0
                else round_to_tick(spot_val * math.exp(0.065 * t_years), spec.tick_size)
            )

            # Sort numeric strikes from Dhan /v2/optionchain and keep ATM ± 30 window
            parsed_entries: list[tuple[float, dict[str, Any]]] = []
            for k_str, node in oc_map.items():
                try:
                    k_f = float(k_str)
                except ValueError:
                    continue
                if isinstance(node, dict):
                    parsed_entries.append((k_f, node))
            parsed_entries.sort(key=lambda item: item[0])
            if not parsed_entries:
                return None

            atm_idx = min(range(len(parsed_entries)), key=lambda i: abs(parsed_entries[i][0] - spot_val))
            window = parsed_entries[max(0, atm_idx - 30) : min(len(parsed_entries), atm_idx + 31)]

            strikes = np.array([item[0] for item in window], dtype=np.float64)
            ce_ltps = np.array([float((item[1].get("ce") or {}).get("last_price") or 0.0) for item in window])
            pe_ltps = np.array([float((item[1].get("pe") or {}).get("last_price") or 0.0) for item in window])
            fwd_price, syn_atm = compute_synthetic_forward(
                strikes=strikes,
                call_ltps=ce_ltps,
                put_ltps=pe_ltps,
                spot_fallback=fut_val,
                r=0.0,
                t_years=t_years,
            )

            rows: list[MockOptionRow] = []
            for idx, (k_val, node) in enumerate(window):
                ce = node.get("ce") or {}
                pe = node.get("pe") or {}
                ce_g_raw = ce.get("greeks") or {}
                pe_g_raw = pe.get("greeks") or {}

                ce_ltp = float(ce_ltps[idx])
                pe_ltp = float(pe_ltps[idx])
                ce_iv_raw = float(ce.get("implied_volatility") or 0.0)
                pe_iv_raw = float(pe.get("implied_volatility") or 0.0)
                ce_iv_dec = ce_iv_raw / 100.0 if ce_iv_raw > 0 else implied_volatility_black76(
                    ce_ltp, fwd_price, k_val, t_years, "CE", 0.0
                )
                pe_iv_dec = pe_iv_raw / 100.0 if pe_iv_raw > 0 else implied_volatility_black76(
                    pe_ltp, fwd_price, k_val, t_years, "PE", 0.0
                )
                ce_calc = greeks_black76_scalar(fwd_price, k_val, t_years, max(ce_iv_dec, 0.05), "CE", r=0.0)
                pe_calc = greeks_black76_scalar(fwd_price, k_val, t_years, max(pe_iv_dec, 0.05), "PE", r=0.0)

                ce_oi = int(ce.get("oi") or 0)
                ce_prev_oi = int(ce.get("previous_oi") or ce_oi)
                pe_oi = int(pe.get("oi") or 0)
                pe_prev_oi = int(pe.get("previous_oi") or pe_oi)

                rows.append(
                    MockOptionRow(
                        strike=k_val,
                        ce_contract_id=build_option_contract_id(spec.exchange, sym, chosen_expiry, k_val, "CE"),
                        pe_contract_id=build_option_contract_id(spec.exchange, sym, chosen_expiry, k_val, "PE"),
                        ce_ltp=round(ce_ltp, 2),
                        ce_bid=round(float(ce.get("top_bid_price") or ce_ltp), 2),
                        ce_ask=round(float(ce.get("top_ask_price") or ce_ltp), 2),
                        ce_iv=round(ce_iv_dec * 100.0, 2),
                        ce_delta=round(float(ce_g_raw.get("delta") or ce_calc.delta), 4),
                        ce_gamma=round(float(ce_g_raw.get("gamma") or ce_calc.gamma), 6),
                        ce_theta=round(float(ce_g_raw.get("theta") or ce_calc.theta), 2),
                        ce_vega=round(float(ce_g_raw.get("vega") or ce_calc.vega), 2),
                        ce_oi=ce_oi,
                        ce_oi_change=ce_oi - ce_prev_oi,
                        pe_ltp=round(pe_ltp, 2),
                        pe_bid=round(float(pe.get("top_bid_price") or pe_ltp), 2),
                        pe_ask=round(float(pe.get("top_ask_price") or pe_ltp), 2),
                        pe_iv=round(pe_iv_dec * 100.0, 2),
                        pe_delta=round(float(pe_g_raw.get("delta") or pe_calc.delta), 4),
                        pe_gamma=round(float(pe_g_raw.get("gamma") or pe_calc.gamma), 6),
                        pe_theta=round(float(pe_g_raw.get("theta") or pe_calc.theta), 2),
                        pe_vega=round(float(pe_g_raw.get("vega") or pe_calc.vega), 2),
                        pe_oi=pe_oi,
                        pe_oi_change=pe_oi - pe_prev_oi,
                    )
                )

            day_open = await self._fetch_day_open_rest(sym, now_ist.date(), spot_val)
            chain_obj = MockChainData(
                symbol=sym,
                exchange=spec.exchange,
                expiry=chosen_expiry,
                as_of=now_ist,
                spot=round(spot_val, 2),
                futures_price=round(fut_val, 2),
                forward_price=round(fwd_price, 2),
                india_vix=round(vix_val, 2),
                atm_strike=syn_atm,
                lot_size=spec.lot_size,
                strike_step=spec.strike_step,
                futures_contract_id=fut_cid,
                rows=rows,
                day_open=day_open,
            )
            self._rest_chain_cache[cache_key] = (now_mono, chain_obj)
            return chain_obj

    async def get_instrument_spec(
        self, symbol: str, as_of: datetime | date | None = None
    ) -> InstrumentSpec:
        return get_instrument_spec(symbol, as_of)

    async def get_expiries(
        self, symbol: str, as_of: datetime | None = None, count: int = 8
    ) -> list[ExpiryInfo]:
        sym = symbol.upper()
        now_ist = to_ist(as_of) if as_of is not None else datetime.now(IST)
        headers = self._dhan_headers()
        scrip_id = _UNDERLYING_SCRIP_ID.get(sym)

        if headers and scrip_id:
            now_mono = time.monotonic()
            cached = self._expiry_cache.get(sym)
            if cached and now_mono - cached[0] < 60.0:
                return cached[1][:count]
            try:
                resp = await self._post_dhan(
                    DHAN_EXPIRY_LIST_URL,
                    headers,
                    {"UnderlyingScrip": scrip_id, "UnderlyingSeg": "IDX_I"},
                )
                if resp.status_code >= 400:
                    await self.token_manager.handle_rejection(
                        resp, data_api=True, http_client=self._http_client
                    )
                else:
                    raw_list = resp.json().get("data") or []
                    cal = {e.expiry_date: e for e in calendar_get_expiries(sym, now_ist, count=16)}
                    spec = get_instrument_spec(sym, now_ist)
                    today = now_ist.date()
                    out: list[ExpiryInfo] = []
                    for ds in raw_list:
                        try:
                            d = date.fromisoformat(str(ds)[:10])
                        except ValueError:
                            continue
                        if d < today:
                            continue
                        if d in cal:
                            out.append(cal[d])
                        else:
                            out.append(
                                ExpiryInfo(
                                    expiry_date=d,
                                    label=f"{d.strftime('%d %b %y')} ({'W' if spec.has_weekly else 'M'})",
                                    is_weekly=spec.has_weekly,
                                    is_monthly=not spec.has_weekly,
                                    dte=(d - today).days,
                                    lot_size=spec.lot_size,
                                )
                            )
                    if out:
                        self._expiry_cache[sym] = (now_mono, out)
                        return out[:count]
            except (httpx.HTTPError, ValueError):
                pass

        return calendar_get_expiries(sym, now_ist, count=count)

    async def _last_stored_moment(self, symbol: str) -> datetime | None:
        """The close of the newest stored day, which stands in for live prices while Dhan is off."""
        if self.parquet_provider is None:
            return None
        days = await asyncio.to_thread(self.parquet_provider.get_available_dates, symbol)
        return datetime.combine(days[-1], clock_time(15, 29, 59, 999999), tzinfo=IST) if days else None

    async def get_option_chain(
        self, symbol: str, expiry: date | None = None, as_of: datetime | None = None
    ) -> tuple[MockChainData, list[ExpiryInfo]]:
        from app.services.market_schedule import resolve_effective_as_of

        sym = symbol.upper()
        now_ist, _ = resolve_effective_as_of(as_of)
        expiries = await self.get_expiries(sym, as_of=now_ist)
        if expiry is not None and expiry < now_ist.date():
            expiry = None  # already expired: move on to the nearest live expiry
        chosen_expiry = expiry or expiries[0].expiry_date
        spec = get_instrument_spec(sym, chosen_expiry)

        # 1. Offline mode (no live Dhan data): use real ingested Parquet -> else explicit test mock -> else honest empty DISCONNECTED
        if not self.token_manager.market_data_ready():
            latest_dt = await self._last_stored_moment(sym)
            if self.parquet_provider is not None and latest_dt is not None:
                try:
                    return await self.parquet_provider.get_option_chain(sym, expiry=expiry, as_of=latest_dt)
                except (FileNotFoundError, ValueError):
                    pass
            if self.mock_fallback is not None:
                return await self.mock_fallback.get_option_chain(sym, expiry=expiry, as_of=as_of)

            return (
                MockChainData(
                    symbol=sym,
                    exchange=spec.exchange,
                    expiry=chosen_expiry,
                    as_of=now_ist,
                    spot=0.0,
                    futures_price=0.0,
                    forward_price=0.0,
                    india_vix=0.0,
                    atm_strike=0.0,
                    lot_size=spec.lot_size,
                    strike_step=spec.strike_step,
                    futures_contract_id=build_future_contract_id(spec.exchange, sym, chosen_expiry),
                    rows=[],
                    day_open=0.0,
                ),
                expiries,
            )

        # 2. Live DhanHQ credentials active: fetch real REST Option Chain + overlay live WS ticks!
        spot_cid = build_spot_contract_id(sym)
        fut_cid = build_future_contract_id(spec.exchange, sym, chosen_expiry)
        vix_cid = "IDX_I:INDIAVIX:SPOT"
        spot_tick = self.ticks.get(spot_cid)

        rest_chain = await self._fetch_rest_option_chain(sym, chosen_expiry, now_ist)
        if rest_chain is not None and (spot_tick is None or spot_tick.ltp <= 0):
            self._update_desired_subscriptions(
                sym, chosen_expiry, [r.strike for r in rest_chain.rows], []
            )
            return rest_chain, expiries

        if spot_tick is None or spot_tick.ltp <= 0:
            if self.mock_fallback is not None:
                base_chain, base_expiries = await self.mock_fallback.get_option_chain(
                    sym, expiry=chosen_expiry, as_of=now_ist
                )
                self._update_desired_subscriptions(
                    sym, chosen_expiry, [r.strike for r in base_chain.rows], []
                )
                return base_chain, base_expiries
            return (
                MockChainData(
                    symbol=sym,
                    exchange=spec.exchange,
                    expiry=chosen_expiry,
                    as_of=now_ist,
                    spot=0.0,
                    futures_price=0.0,
                    forward_price=0.0,
                    india_vix=0.0,
                    atm_strike=0.0,
                    lot_size=spec.lot_size,
                    strike_step=spec.strike_step,
                    futures_contract_id=fut_cid,
                    rows=[],
                    day_open=0.0,
                ),
                expiries,
            )

        # Live WS ticks active -> build live chain from WS cache + Black-76 Greeks/IV
        spot_val = spot_tick.ltp
        vix_val = self.ticks[vix_cid].ltp if vix_cid in self.ticks and self.ticks[vix_cid].ltp > 0 else DEFAULT_VIX
        t_years = max(time_to_expiry_years(now_ist, chosen_expiry), 1.0 / (365.0 * 24.0))
        fut_tick = self.ticks.get(fut_cid)
        fut_val = (
            fut_tick.ltp
            if fut_tick is not None and fut_tick.ltp > 0
            else (rest_chain.futures_price if rest_chain else round_to_tick(spot_val * math.exp(0.065 * t_years), spec.tick_size))
        )

        atm_strike = float(round(spot_val / spec.strike_step) * spec.strike_step)
        strikes = [atm_strike + i * spec.strike_step for i in range(-20, 21)]
        self._update_desired_subscriptions(sym, chosen_expiry, strikes, [])

        rest_by_k = {r.strike: r for r in rest_chain.rows} if rest_chain else {}
        ce_ltps = np.zeros(len(strikes), dtype=np.float64)
        pe_ltps = np.zeros(len(strikes), dtype=np.float64)
        ce_bids = np.zeros(len(strikes), dtype=np.float64)
        ce_asks = np.zeros(len(strikes), dtype=np.float64)
        pe_bids = np.zeros(len(strikes), dtype=np.float64)
        pe_asks = np.zeros(len(strikes), dtype=np.float64)
        ce_ois = np.zeros(len(strikes), dtype=np.int64)
        pe_ois = np.zeros(len(strikes), dtype=np.int64)
        ce_oi_chgs = np.zeros(len(strikes), dtype=np.int64)
        pe_oi_chgs = np.zeros(len(strikes), dtype=np.int64)

        default_iv = max(vix_val / 100.0, 0.08)
        modelled: set[float] = set()  # strikes with no live tick and no REST price
        for i, k in enumerate(strikes):
            ce_cid = build_option_contract_id(spec.exchange, sym, chosen_expiry, k, "CE")
            pe_cid = build_option_contract_id(spec.exchange, sym, chosen_expiry, k, "PE")
            ce_t = self.ticks.get(ce_cid)
            pe_t = self.ticks.get(pe_cid)
            rr = rest_by_k.get(float(k))

            if ce_t and ce_t.ltp > 0:
                ce_ltps[i], ce_bids[i], ce_asks[i], ce_ois[i] = ce_t.ltp, ce_t.bid, ce_t.ask, ce_t.oi or (rr.ce_oi if rr else 0)
                ce_oi_chgs[i] = rr.ce_oi_change if rr else 0
            elif rr is not None:
                ce_ltps[i], ce_bids[i], ce_asks[i], ce_ois[i], ce_oi_chgs[i] = rr.ce_ltp, rr.ce_bid, rr.ce_ask, rr.ce_oi, rr.ce_oi_change
            else:
                modelled.add(float(k))
                g = greeks_black76_scalar(fut_val, k, t_years, default_iv, "CE", r=0.0)
                px = round_to_tick(g.price, spec.tick_size)
                ce_ltps[i] = ce_bids[i] = ce_asks[i] = px

            if pe_t and pe_t.ltp > 0:
                pe_ltps[i], pe_bids[i], pe_asks[i], pe_ois[i] = pe_t.ltp, pe_t.bid, pe_t.ask, pe_t.oi or (rr.pe_oi if rr else 0)
                pe_oi_chgs[i] = rr.pe_oi_change if rr else 0
            elif rr is not None:
                pe_ltps[i], pe_bids[i], pe_asks[i], pe_ois[i], pe_oi_chgs[i] = rr.pe_ltp, rr.pe_bid, rr.pe_ask, rr.pe_oi, rr.pe_oi_change
            else:
                modelled.add(float(k))
                g = greeks_black76_scalar(fut_val, k, t_years, default_iv, "PE", r=0.0)
                px = round_to_tick(g.price, spec.tick_size)
                pe_ltps[i] = pe_bids[i] = pe_asks[i] = px

        strikes_arr = np.asarray(strikes, dtype=np.float64)
        fwd_price, syn_atm = compute_synthetic_forward(
            strikes_arr, ce_ltps, pe_ltps, fut_val, r=0.0, t_years=t_years
        )
        ce_ivs = np.array(
            [implied_volatility_black76(float(ce_ltps[i]), fwd_price, float(k), t_years, "CE", r=0.0) for i, k in enumerate(strikes)],
            dtype=np.float64,
        )
        pe_ivs = np.array(
            [implied_volatility_black76(float(pe_ltps[i]), fwd_price, float(k), t_years, "PE", r=0.0) for i, k in enumerate(strikes)],
            dtype=np.float64,
        )
        ce_g = greeks_black76_vectorized(fwd_price, strikes_arr, t_years, ce_ivs, True, r=0.0)
        pe_g = greeks_black76_vectorized(fwd_price, strikes_arr, t_years, pe_ivs, False, r=0.0)

        rows: list[MockOptionRow] = []
        for i, k in enumerate(strikes):
            rows.append(
                MockOptionRow(
                    strike=float(k),
                    ce_contract_id=build_option_contract_id(spec.exchange, sym, chosen_expiry, k, "CE"),
                    pe_contract_id=build_option_contract_id(spec.exchange, sym, chosen_expiry, k, "PE"),
                    ce_ltp=float(ce_ltps[i]),
                    ce_bid=float(ce_bids[i]),
                    ce_ask=float(ce_asks[i]),
                    ce_iv=round(float(ce_ivs[i]) * 100.0, 2),
                    ce_delta=round(float(ce_g["delta"][i]), 4),
                    ce_gamma=round(float(ce_g["gamma"][i]), 6),
                    ce_theta=round(float(ce_g["theta"][i]), 2),
                    ce_vega=round(float(ce_g["vega"][i]), 2),
                    ce_oi=int(ce_ois[i]),
                    ce_oi_change=int(ce_oi_chgs[i]),
                    pe_ltp=float(pe_ltps[i]),
                    pe_bid=float(pe_bids[i]),
                    pe_ask=float(pe_asks[i]),
                    pe_iv=round(float(pe_ivs[i]) * 100.0, 2),
                    pe_delta=round(float(pe_g["delta"][i]), 4),
                    pe_gamma=round(float(pe_g["gamma"][i]), 6),
                    pe_theta=round(float(pe_g["theta"][i]), 2),
                    pe_vega=round(float(pe_g["vega"][i]), 2),
                    pe_oi=int(pe_ois[i]),
                    pe_oi_change=int(pe_oi_chgs[i]),
                    is_modelled=float(k) in modelled,
                )
            )

        day_open = await self._fetch_day_open_rest(sym, now_ist.date(), rest_chain.day_open if rest_chain else spot_val)
        return (
            MockChainData(
                symbol=sym,
                exchange=spec.exchange,
                expiry=chosen_expiry,
                as_of=now_ist,
                spot=round(spot_val, 2),
                futures_price=round(fut_val, 2),
                forward_price=round(fwd_price, 2),
                india_vix=round(vix_val, 2),
                atm_strike=syn_atm,
                lot_size=spec.lot_size,
                strike_step=spec.strike_step,
                futures_contract_id=fut_cid,
                rows=rows,
                day_open=day_open,
                data_quality="PARTIAL" if modelled else "REAL",
            ),
            expiries,
        )

    async def live_option_chain(self, symbol: str, expiry: date) -> MockChainData | None:
        """Dhan's own current prices, or None. Never stored, modelled or test prices."""
        if not self.token_manager.market_data_ready():
            return None
        now = datetime.now(IST)
        chain = await self._fetch_rest_option_chain(symbol.upper(), expiry, now)
        if chain is None or (now - chain.as_of).total_seconds() > _LIVE_SNAPSHOT_MAX_AGE_S:
            return None
        return chain

    def live_vix(self) -> float | None:
        tick = self.ticks.get("IDX_I:INDIAVIX:SPOT")
        return tick.ltp if tick is not None and tick.ltp > 0 else None

    async def get_contract_quotes(
        self, contract_ids: list[str], as_of: datetime | None = None
    ) -> dict[str, LegQuoteSchema]:
        from app.services.market_schedule import resolve_effective_as_of

        now_ist, _ = resolve_effective_as_of(as_of)
        if not self.token_manager.market_data_ready():
            # Price positions at the same stored moment as the chain on screen, never at another one.
            by_symbol: dict[str, list[str]] = {}
            for cid in contract_ids:
                by_symbol.setdefault(parse_contract_id(cid).symbol, []).append(cid)
            stored: dict[str, LegQuoteSchema] = {}
            for sym, cids in by_symbol.items():
                latest_dt = await self._last_stored_moment(sym)
                if self.parquet_provider is not None and latest_dt is not None:
                    try:
                        stored |= await self.parquet_provider.get_contract_quotes(cids, as_of=latest_dt)
                        continue
                    except (FileNotFoundError, ValueError):
                        pass
                if self.mock_fallback is not None:
                    stored |= await self.mock_fallback.get_contract_quotes(cids, as_of=as_of)
            return stored

        now_real = datetime.now(IST)
        quotes: dict[str, LegQuoteSchema] = {}
        if self.mock_fallback is not None:
            quotes = await self.mock_fallback.get_contract_quotes(contract_ids, as_of=now_ist)
        else:
            # Populate quotes from REST Option Chain grouped by (symbol, expiry)
            grouped: dict[tuple[str, date], list[str]] = {}
            for cid in contract_ids:
                parsed = parse_contract_id(cid)
                if parsed.expiry is None or parsed.kind == "SPOT":
                    continue
                grouped.setdefault((parsed.symbol, parsed.expiry), []).append(cid)
            for (sym, exp_date), cids in grouped.items():
                chain, _ = await self.get_option_chain(sym, expiry=exp_date, as_of=now_ist)
                by_strike = {r.strike: r for r in chain.rows}
                fresh = (now_real - chain.as_of).total_seconds() <= _LIVE_SNAPSHOT_MAX_AGE_S
                for cid in cids:
                    p = parse_contract_id(cid)
                    if p.kind == "FUT":
                        quotes[cid] = LegQuoteSchema(
                            contract_id=cid,
                            expiry=exp_date,
                            strike=None,
                            option_type="FUT",
                            ltp=chain.futures_price,
                            bid=chain.futures_price,
                            ask=chain.futures_price,
                            iv=0.0,
                            delta=1.0,
                            gamma=0.0,
                            theta=0.0,
                            vega=0.0,
                            forward_price=chain.forward_price,
                            updated_at=now_ist,
                        )
                    elif p.strike is not None and p.strike in by_strike:
                        r = by_strike[p.strike]
                        is_ce = p.kind == "CE"
                        quotes[cid] = LegQuoteSchema(
                            contract_id=cid,
                            expiry=exp_date,
                            strike=r.strike,
                            option_type="CE" if is_ce else "PE",
                            ltp=r.ce_ltp if is_ce else r.pe_ltp,
                            bid=r.ce_bid if is_ce else r.pe_bid,
                            ask=r.ce_ask if is_ce else r.pe_ask,
                            iv=r.ce_iv if is_ce else r.pe_iv,
                            delta=r.ce_delta if is_ce else r.pe_delta,
                            gamma=r.ce_gamma if is_ce else r.pe_gamma,
                            theta=r.ce_theta if is_ce else r.pe_theta,
                            vega=r.ce_vega if is_ce else r.pe_vega,
                            forward_price=chain.forward_price,
                            updated_at=chain.as_of,
                            is_live=fresh and not r.is_modelled,
                        )

        # Overlay live Dhan WS ticks wherever present
        for cid in contract_ids:
            tick = self.ticks.get(cid)
            if tick is None or tick.ltp <= 0:
                continue
            parsed = parse_contract_id(cid)
            if parsed.expiry is None or parsed.kind == "SPOT":
                continue
            base_q = quotes.get(cid)
            if base_q is None:
                continue
            if parsed.kind == "FUT":
                quotes[cid] = base_q.model_copy(
                    update={
                        "ltp": tick.ltp,
                        "bid": tick.bid,
                        "ask": tick.ask,
                        "updated_at": tick.updated_at or now_ist,
                        "is_live": self._connected_ws,
                    }
                )
            else:
                t_years = max(time_to_expiry_years(now_ist, parsed.expiry), 1.0 / (365.0 * 24.0))
                fwd = base_q.forward_price or tick.ltp
                iv_dec = implied_volatility_black76(
                    tick.ltp, fwd, float(parsed.strike or fwd), t_years, parsed.kind, r=0.0
                )
                g = greeks_black76_scalar(
                    fwd, float(parsed.strike or fwd), t_years, iv_dec, parsed.kind, r=0.0
                )
                quotes[cid] = base_q.model_copy(
                    update={
                        "ltp": tick.ltp,
                        "bid": tick.bid,
                        "ask": tick.ask,
                        "iv": round(iv_dec * 100.0, 2),
                        "delta": round(g.delta, 4),
                        "gamma": round(g.gamma, 6),
                        "theta": round(g.theta, 2),
                        "vega": round(g.vega, 2),
                        "updated_at": tick.updated_at or now_ist,
                        "is_live": self._connected_ws,
                    }
                )
        return quotes

    async def build_tick_frame(
        self,
        symbol: IndexSymbol,
        chain_expiry: date | None,
        active_contracts: list[str],
        as_of: datetime | None = None,
    ) -> WsTickFrameSchema:
        from app.services.market_schedule import resolve_effective_as_of

        now_ist, _ = resolve_effective_as_of(as_of)
        chain, _ = await self.get_option_chain(symbol, expiry=chain_expiry, as_of=now_ist)
        if self.token_manager.market_data_ready() and chain.rows:
            self._update_desired_subscriptions(
                symbol, chain.expiry, [r.strike for r in chain.rows], active_contracts
            )
        leg_quotes = (
            await self.get_contract_quotes(active_contracts, as_of=now_ist)
            if active_contracts
            else {}
        )
        return WsTickFrameSchema(
            type="tick",
            feed_status=self.feed_status,
            symbol=symbol,
            chain_expiry=chain.expiry,
            as_of=chain.as_of,
            spot=chain.spot,
            futures_price=chain.futures_price,
            forward_price=chain.forward_price,
            india_vix=chain.india_vix,
            atm_strike=chain.atm_strike,
            chain_deltas=[
                OptionChainRowSchema.model_validate(r, from_attributes=True)
                for r in chain.rows
            ],
            leg_quotes=leg_quotes,
            data_quality=chain.data_quality,  # type: ignore[arg-type]
        )
