"""DhanHQ v2.5 Live REST Option Chain + Binary WebSocket MarketDataProvider."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import struct
import time
from bisect import bisect_left
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import duckdb
import httpx
import websockets

from app.core.calendar import (
    IST,
    ExpiryInfo,
    InstrumentSpec,
    future_contract_for,
    get_instrument_spec,
    has_expired,
    last_bar,
    time_to_expiry_years,
    to_ist,
)
from app.core.calendar import (
    get_expiries as calendar_get_expiries,
)
from app.core.config import get_settings
from app.core.contracts import (
    build_option_contract_id,
    build_spot_contract_id,
    is_index,
    parse_contract_id,
)
from app.core.network import (
    create_dhan_httpx_client,
    get_egress_proxy_url,
    proxy_failed,
    proxy_is_down,
)
from app.core.stocks import find_stock
from app.quant.black76 import (
    SIGMA_FLOOR,
    greeks_black76_scalar,
    implied_volatility_black76,
    nearest_strike,
)
from app.quant.mock_chain import MockChainData, MockOptionRow
from app.quant.option_rows import Side, SideQuote, chain_quotes, forward_from_prices, option_row
from app.schemas.domain import (
    FeedStatus,
    LegQuoteSchema,
    MinuteCandleSchema,
    OptionChainRowSchema,
    Symbol,
    WsTickFrameSchema,
)
from app.services.candles import Bar, SecondBars, spot_symbol
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_errors import DATA_PLAN_MESSAGE, parse_dhan_error
from app.services.dhan_scrip_master import BINARY_SEG_CODE_TO_NAME, DhanScripMaster
from app.services.stock_days import ClosingChain

if TYPE_CHECKING:
    from app.providers.mock_static import MockStaticProvider
    from app.providers.parquet_hist import ParquetHistoricalProvider

logger = logging.getLogger(__name__)

DHAN_FEED_WS_BASE = "wss://api-feed.dhan.co"
DHAN_OPTION_CHAIN_URL = "https://api.dhan.co/v2/optionchain"
DHAN_EXPIRY_LIST_URL = "https://api.dhan.co/v2/optionchain/expirylist"
DHAN_QUOTE_URL = "https://api.dhan.co/v2/marketfeed/quote"
DHAN_INTRADAY_CHART_URL = "https://api.dhan.co/v2/charts/intraday"

_UNDERLYING_SCRIP_ID: dict[str, int] = {
    "NIFTY": 13,
    "BANKNIFTY": 25,
    "FINNIFTY": 27,
    "SENSEX": 51,
}
# Where Dhan files the option chain of a stock. It documents the first; the second is what some
# working programs use. Whichever answers is remembered.
_STOCK_CHAIN_SEGMENTS = ("NSE_EQ", "NSE_FNO")

_SCREEN_GONE_AFTER_S = 5.0  # an open screen asks several times a second
_LAST_CLOSE_KEPT_S = 60.0
_CHARTS_KEPT = 10
_LIVE_CHAIN_KEPT_S = 0.45  # working out every strike's Greeks is most of what an open screen costs


def underlying_scrip_id(symbol: str) -> int | None:
    """Dhan's number for the index or the share."""
    stock = find_stock(symbol)
    return int(stock.security_id) if stock is not None else _UNDERLYING_SCRIP_ID.get(symbol)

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
_CHAIN_GAP_S = 3.1  # Dhan refuses the same option chain when asked twice within 3 seconds
_STILL_NOW = timedelta(minutes=5)  # a screen asks for the moment of its last price, which is a little old
_WS_TOKEN_INVALID = frozenset({807, 808, 809, 810})
_WS_NO_DATA_PLAN = 806
_WS_TOO_MANY = 805
_WS_TOO_MANY_BACKOFF_S = 60.0
_WS_SILENT_AFTER_S = 20.0  # an open market moves the index every second
# A REST snapshot older than this must not be used to price a live order.
_LIVE_SNAPSHOT_MAX_AGE_S = 15.0
_SPOT_FRESH = timedelta(seconds=30)
_VIX_CID = "IDX_I:INDIAVIX:SPOT"
# Request codes to (start, stop) a contract. Dhan accepts "full" for an index but then never sends
# anything, because an index has no order book. It does send it as a "quote".
_ASK_FULL = (21, 22)
_ASK_QUOTE = (17, 18)


def _request_codes(exchange_segment: str) -> tuple[int, int]:
    return _ASK_QUOTE if exchange_segment == "IDX_I" else _ASK_FULL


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


def _strikes_around(spot: float, spec: InstrumentSpec, listed: list[float]) -> list[float]:
    """The strikes near the price. Those of a stock are uneven, so only its listed ones count."""
    if not is_index(spec.symbol):
        at = bisect_left(listed, spot)
        return listed[max(0, at - 20) : at + 21]
    atm = float(round(spot / spec.strike_step) * spec.strike_step)
    return [atm + i * spec.strike_step for i in range(-20, 21)]


def _rest_side(node: Any) -> SideQuote | None:
    """One side of a strike in Dhan's option chain. Dhan sends 0 for what it does not have."""
    if not isinstance(node, dict):
        return None
    oi = int(node.get("oi") or 0)
    return SideQuote(
        ltp=float(node.get("last_price") or 0.0),
        bid=float(node.get("top_bid_price") or 0.0),
        ask=float(node.get("top_ask_price") or 0.0),
        iv=float(node.get("implied_volatility") or 0.0) / 100.0,
        oi=oi,
        oi_change=oi - int(node.get("previous_oi") or oi),
        greeks=node.get("greeks") or None,
    )


@dataclass
class LiveQuoteCacheEntry:
    ltp: float
    bid: float
    ask: float
    oi: int = 0
    volume: int = 0
    updated_at: datetime | None = None
    buy_qty: int = 0  # everything that is wanted, and everything that is offered
    sell_qty: int = 0


@dataclass(slots=True)
class MinuteCandle:
    """The current one-minute candle, built from every price Dhan sends."""

    start: datetime
    open: float
    high: float
    low: float
    last: float
    whole: bool  # False when the feed began during this minute, so the true open is not known


class DhanLiveMarketProvider:
    """MarketDataProvider backed by DhanHQ v2 REST Option Chain + Binary WS + Parquet archive."""

    def __init__(
        self,
        token_manager: DhanTokenManager,
        scrip_master: DhanScripMaster,
        mock_fallback: MockStaticProvider | None = None,
        parquet_provider: ParquetHistoricalProvider | None = None,
        http_client: httpx.AsyncClient | None = None,
        closing_chain: Callable[[str, date], ClosingChain | None] | None = None,
    ) -> None:
        self._closing_chain = closing_chain  # NSE's prices of the last day, for stocks
        self._stock_segment: str | None = None
        self._last_closes: dict[tuple[str, date], tuple[float, MockChainData | None]] = {}
        self._live_chains: dict[tuple[str, date], tuple[float, MockChainData]] = {}
        self.token_manager = token_manager
        self.scrip_master = scrip_master
        self.mock_fallback = mock_fallback
        self.parquet_provider = parquet_provider
        self._http_client = http_client

        self.ticks: dict[str, LiveQuoteCacheEntry] = {}
        self.candles: dict[str, MinuteCandle] = {}
        self.seconds = SecondBars()
        self._subscribed_keys: set[tuple[str, str]] = set()
        self._desired_contracts: set[str] = set()
        # What each open screen looks at, and when it last asked. They must not take the feed from each other.
        self._screens: dict[tuple[str, date, tuple[str, ...]], tuple[float, set[str]]] = {}
        self._pinned: set[str] = set()  # streamed whatever is on screen
        self._charted: list[str] = []  # the same for the last few live charts, so their candles have no holes
        self._ws: Any = None
        self._ws_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._connected_ws = False
        self._ws_retry_after_s = 0.0

        # Short TTL caches for Dhan REST calls so option chain & expiries stay fast & under rate limits
        self._expiry_cache: dict[str, tuple[float, list[date]]] = {}
        self._rest_chain_cache: dict[tuple[str, date], tuple[float, MockChainData]] = {}
        self._rest_chain_cooldown_until: dict[tuple[str, date], float] = {}
        self._rest_chain_locks: dict[tuple[str, date], asyncio.Lock] = {}
        self._rest_chain_asked: dict[tuple[str, date], float] = {}
        self._rest_chain_problem: dict[str, str] = {}
        self._day_open_cache: dict[tuple[str, date], tuple[float, float]] = {}
        self._future_close: dict[tuple[str, date], float] = {}
        self._future_asked: dict[tuple[str, date], float] = {}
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

    async def market_quotes(self, wanted: dict[str, list[int]]) -> dict[str, dict[str, Any]]:
        """Dhan's quotes of up to 1000 contracts: segment -> id -> quote. At most one request a second."""
        for wait_s in (3.0, 8.0, 0.0):
            headers = self._dhan_headers()
            if headers is None:
                raise RuntimeError("Dhan is not connected.")
            resp = await self._post_dhan(DHAN_QUOTE_URL, headers, wanted)
            if resp.status_code == 200:
                data = resp.json().get("data")
                return data if isinstance(data, dict) else {}
            if resp.status_code != 429 and resp.status_code < 500:
                break
            await asyncio.sleep(wait_s)
        raise RuntimeError(f"Dhan answered HTTP {resp.status_code} to a request for quotes.")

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
            self._stop_event.clear()
            self._ws_task = asyncio.create_task(self._ws_loop(client_id, access_token))

    def _forget_feed_state(self) -> None:
        """After any disconnect: resubscribe from scratch and never show old ticks as live."""
        self._connected_ws = False
        self._subscribed_keys.clear()
        self.ticks.clear()
        self.candles.clear()
        self._live_chains.clear()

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
        """What to start and what to stop, as Dhan names it."""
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
            await self._request(ws, to_remove, start=False)
            for item in to_remove:
                key = (item["ExchangeSegment"], item["SecurityId"])
                self._subscribed_keys.discard(key)
                stale_cid = self.scrip_master.to_contract(*key)
                if stale_cid is not None:
                    self.ticks.pop(stale_cid, None)
                    self.candles.pop(stale_cid, None)
            await self._request(ws, to_add, start=True)

    async def _request(self, ws: Any, items: list[dict[str, str]], *, start: bool) -> None:
        """Ask Dhan to start or stop these, at most 100 in one message and one kind per message."""
        for codes in (_ASK_QUOTE, _ASK_FULL):
            kind = [i for i in items if _request_codes(i["ExchangeSegment"]) == codes]
            for first in range(0, len(kind), 100):
                chunk = kind[first : first + 100]
                await ws.send(
                    json.dumps(
                        {
                            "RequestCode": codes[0] if start else codes[1],
                            "InstrumentCount": len(chunk),
                            "InstrumentList": chunk,
                        }
                    )
                )
                if start:
                    self._subscribed_keys.update((i["ExchangeSegment"], i["SecurityId"]) for i in chunk)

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
        if cid is None or (self._connected_ws and self.scrip_master.to_dhan(cid) not in self._subscribed_keys):
            return  # sent just before Dhan heard that we no longer want it: it would never change again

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
        bid = _finite_pos(pkt.best_bid, prev.bid if prev else 0.0)
        ask = _finite_pos(pkt.best_ask, prev.ask if prev else 0.0)
        oi = int(pkt.oi) if pkt.oi is not None else (prev.oi if prev else 0)
        vol = int(pkt.volume) if pkt.volume is not None else (prev.volume if prev else 0)
        now = datetime.now(IST)
        # A changed bid or ask alone is not a trade, so it must not start a candle. An index has no volume.
        no_volume = pkt.exchange_segment == "IDX_I"
        if pkt.ltp is not None and ltp > 0 and (prev is None or pkt.volume is None or no_volume or vol != prev.volume):
            self._add_to_candle(cid, ltp, now, watched=prev is not None)
            # The first price after subscribing may be an old one.
            if prev is not None and (symbol := spot_symbol(cid)) and sched.is_market_open_at(now)[0]:
                self.seconds.add(symbol, ltp, now)
        self.ticks[cid] = LiveQuoteCacheEntry(
            ltp=ltp,
            bid=bid,
            ask=ask,
            oi=oi,
            volume=vol,
            updated_at=now,
            buy_qty=pkt.total_buy_qty if pkt.total_buy_qty is not None else (prev.buy_qty if prev else 0),
            sell_qty=pkt.total_sell_qty if pkt.total_sell_qty is not None else (prev.sell_qty if prev else 0),
        )

    def _add_to_candle(self, cid: str, price: float, now: datetime, watched: bool) -> None:
        start = now.replace(second=0, microsecond=0)
        candle = self.candles.get(cid)
        if candle is None or candle.start != start:
            self.candles[cid] = MinuteCandle(start, price, price, price, price, whole=watched)
            return
        candle.high, candle.low, candle.last = max(candle.high, price), min(candle.low, price), price

    def current_candles(self, contract_ids: list[str]) -> dict[str, MinuteCandle]:
        """This minute's candle of each contract that has traded in it."""
        start = datetime.now(IST).replace(second=0, microsecond=0)
        return {c: k for c in contract_ids if (k := self.candles.get(c)) is not None and k.start == start}

    async def _ws_loop(self, client_id: str, access_token: str) -> None:
        # Here, not in hot_reload: the list is 29 MB, and connecting must not wait for it.
        await self.scrip_master.ensure_loaded()
        backoff = 1.0
        ws_url = f"{DHAN_FEED_WS_BASE}?version=2&token={access_token}&clientId={client_id}&authType=2"
        while not self._stop_event.is_set() and self.token_manager.has_live_credentials():
            if not self.token_manager.market_data_ready():
                await asyncio.sleep(5.0)
                continue
            connected_at = time.monotonic()
            try:
                through = get_settings().static_egress_proxy_for_ws and not proxy_is_down()
                ws_proxy = get_egress_proxy_url() if through else None
                reached = False
                async with websockets.connect(
                    ws_url, ping_interval=20, ping_timeout=10, proxy=ws_proxy
                ) as ws:
                    reached = True
                    self._ws = ws
                    self._connected_ws = True
                    await self._send_subscription_diff(ws, self._desired_contracts)
                    await self._read(ws)
            except asyncio.CancelledError:
                raise
            except (websockets.WebSocketException, OSError, TimeoutError) as exc:
                logger.warning("Dhan live feed disconnected (%s)", exc.__class__.__name__)
                # Dhan's own refusal comes as an HTTP answer. Anything else means that the way there is broken.
                if ws_proxy and not reached and not isinstance(exc, websockets.InvalidStatus):
                    proxy_failed(exc.__class__.__name__)
                    backoff = 1.0
                    continue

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

    @staticmethod
    def _market_open() -> bool:
        from app.services.market_schedule import get_market_schedule

        return get_market_schedule().is_market_open_at(datetime.now(IST))[0]

    async def _read(self, ws: Any) -> None:
        """Take in prices until the feed ends, or stays silent while the market is open."""
        while not self._stop_event.is_set():
            try:
                message = await asyncio.wait_for(ws.recv(), _WS_SILENT_AFTER_S)
            except TimeoutError:
                if self._subscribed_keys and self._market_open():
                    # The connection answers, but its prices stand still: they must not pass for live.
                    logger.warning("Dhan live feed sent nothing for %.0f s; connecting again", _WS_SILENT_AFTER_S)
                    return
                continue
            if isinstance(message, bytes):
                self.process_binary_message(message)

    def _update_desired_subscriptions(
        self, symbol: str, expiry: date, strikes: list[float], active_contracts: list[str]
    ) -> None:
        spec = get_instrument_spec(symbol, expiry)
        desired: set[str] = {
            build_spot_contract_id(symbol),
            _VIX_CID,
            future_contract_for(symbol, expiry),
        }
        for k in strikes:
            desired.add(build_option_contract_id(spec.exchange, symbol, expiry, k, "CE"))
            desired.add(build_option_contract_id(spec.exchange, symbol, expiry, k, "PE"))
        desired.update(active_contracts)
        now = time.monotonic()
        self._screens[symbol, expiry, tuple(sorted(active_contracts))] = (now, desired)
        self._screens = {k: v for k, v in self._screens.items() if now - v[0] < _SCREEN_GONE_AFTER_S}
        self._stream(self._pinned.union(self._charted, *(contracts for _, contracts in self._screens.values())))

    def keep_streaming(self, contract_ids: set[str]) -> None:
        """Contracts whose price is watched on the server, also when no screen is open."""
        pinned = contract_ids | {build_spot_contract_id(parse_contract_id(c).symbol) for c in contract_ids}
        if pinned != self._pinned:
            self._pinned = pinned
            self._stream(self._desired_contracts | pinned)

    def stream_for_chart(self, symbol: str) -> None:
        spot = build_spot_contract_id(symbol)
        if spot not in self._charted:
            self._charted = [*self._charted[1 - _CHARTS_KEPT :], spot]
            self._stream(self._desired_contracts | {spot})

    def is_streamed(self, contract_ids: list[str]) -> bool:
        """Whether Dhan's feed has sent a price for each of these since they were asked for."""
        return self._connected_ws and all(self._live_price(c) > 0 for c in contract_ids)

    def _stream(self, desired: set[str]) -> None:
        changed = desired != self._desired_contracts
        self._desired_contracts = desired
        if changed and self._ws is not None and self._connected_ws:
            asyncio.create_task(self._send_subscription_diff(self._ws, desired))

    async def _fetch_day_open_rest(self, symbol: str, today: date) -> float:
        """Today's opening price of the index or share, or 0 while it is not known."""
        cached = self._day_open_cache.get((symbol, today))
        now_mono = time.monotonic()
        if cached and now_mono - cached[0] < 60.0:
            return cached[1]
        with suppress(httpx.HTTPError, ValueError):
            opens = (await self._spot_minutes(symbol, today, today)).get("open") or []
            if isinstance(opens, list) and opens and float(opens[0]) > 0:
                val = round(float(opens[0]), 2)
                self._day_open_cache[(symbol, today)] = (now_mono, val)
                return val
        return 0.0

    async def _spot_minutes(self, symbol: str, first: date, last: date) -> dict[str, Any]:
        """Dhan's answer with the 1-minute candles of the index or share, or nothing."""
        headers = self._dhan_headers()
        scrip_id = underlying_scrip_id(symbol)
        if not headers or not scrip_id:
            return {}
        resp = await self._post_dhan(
            DHAN_INTRADAY_CHART_URL,
            headers,
            {
                "securityId": str(scrip_id),
                "exchangeSegment": "IDX_I" if is_index(symbol) else "NSE_EQ",
                "instrument": "INDEX" if is_index(symbol) else "EQUITY",
                "interval": "1",
                "oi": False,
                "fromDate": f"{first.isoformat()} 09:15:00",
                "toDate": f"{last.isoformat()} 15:45:00",
            },
        )
        answer = resp.json() if resp.status_code < 400 else {}
        return answer if isinstance(answer, dict) else {}

    async def minute_bars(self, symbol: str, first: date, last: date) -> list[Bar] | None:
        """Dhan's 1-minute candles of the index or share, or None when it gave none."""
        try:
            got = await self._spot_minutes(symbol, first, last)
            columns = [got.get(name) or [] for name in ("timestamp", "open", "high", "low", "close")]
            bars = {
                int(float(row[0])): [round(float(p), 2) for p in row[1:]]
                for row in zip(*columns, strict=False)
                if all(p is not None and math.isfinite(float(p)) and float(p) > 0 for p in row)
            }
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            logger.warning("Dhan sent no 1-minute candles for %s (%s)", symbol, type(exc).__name__)
            return None
        return [[t, *bars[t]] for t in sorted(bars)] or None

    async def _ask_for_chain(
        self, sym: str, scrip_id: int, expiry: date, headers: dict[str, str]
    ) -> httpx.Response:
        async def ask(segment: str) -> httpx.Response:
            body = {"UnderlyingScrip": scrip_id, "UnderlyingSeg": segment, "Expiry": expiry.isoformat()}
            return await self._post_dhan(DHAN_OPTION_CHAIN_URL, headers, body)

        if is_index(sym):
            return await ask("IDX_I")
        if self._stock_segment is not None:
            return await ask(self._stock_segment)
        first: httpx.Response | None = None
        for segment in _STOCK_CHAIN_SEGMENTS:
            resp = await ask(segment)
            with suppress(ValueError, AttributeError):
                if resp.status_code < 400 and (resp.json().get("data") or {}).get("oc"):
                    self._stock_segment = segment
                    return resp
            first = first or resp
            if resp.status_code in (401, 403, 429) or resp.status_code >= 500:
                break  # not about the segment
        assert first is not None
        return first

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
            scrip_id = underlying_scrip_id(sym)
            if not headers or not scrip_id:
                return None

            # A new login empties the cache, but Dhan still remembers when it was last asked.
            await asyncio.sleep(max(0.0, self._rest_chain_asked.get(cache_key, 0.0) + _CHAIN_GAP_S - now_mono))
            now_mono = self._rest_chain_asked[cache_key] = time.monotonic()
            try:
                resp = await self._ask_for_chain(sym, scrip_id, chosen_expiry, headers)
            except httpx.HTTPError as exc:
                self._note_no_chain(cache_key, exc.__class__.__name__)
                return cached[1] if cached else None

            if resp.status_code >= 400:
                self._note_no_chain(cache_key, f"HTTP {resp.status_code} {parse_dhan_error(resp).code}")
                verdict = await self.token_manager.handle_rejection(
                    resp, data_api=True, http_client=self._http_client
                )
                if verdict in ("TOKEN_EXPIRED", "DATA_BLOCKED"):
                    return None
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
                count = len(oc_map) if isinstance(oc_map, dict) else 0
                self._note_no_chain(cache_key, f"{count} strikes, price {spot_val:g}")
                return None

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

            calls = {k: _rest_side(node.get("ce")) for k, node in window}
            puts = {k: _rest_side(node.get("pe")) for k, node in window}
            chain_obj = self._chain_from_quotes(
                sym,
                chosen_expiry,
                now_ist,
                spot_val,
                calls,
                puts,
                day_open=await self._fetch_day_open_rest(sym, now_ist.date()),
            )
            self._rest_chain_cache[cache_key] = (now_mono, chain_obj)
            self._rest_chain_problem.pop(sym, None)
            return chain_obj

    def _note_no_chain(self, key: tuple[str, date], why: str) -> None:
        """Say once in the log why Dhan gave no option chain, and wait a little before asking again.

        While the market is closed nothing new is missed, so pages don't wait for Dhan every time.
        """
        from app.services.market_schedule import get_market_schedule

        trading_soon, _ = get_market_schedule().is_market_open_at(datetime.now(IST) + timedelta(minutes=1))
        self._rest_chain_cooldown_until[key] = time.monotonic() + (5.0 if trading_soon else 60.0)
        if self._rest_chain_problem.get(key[0]) != why:
            self._rest_chain_problem[key[0]] = why
            logger.warning("Dhan sent no option chain for %s %s (%s)", key[0], key[1], why)

    async def get_instrument_spec(
        self, symbol: str, as_of: datetime | date | None = None
    ) -> InstrumentSpec:
        return get_instrument_spec(symbol, as_of)

    async def _fetch_expiry_dates(self, sym: str) -> list[date]:
        """Every expiry Dhan lists for the index, or nothing when Dhan can't be asked."""
        if not is_index(sym):
            return []  # the instrument list has them: no need to ask for each of 200 stocks
        headers = self._dhan_headers()
        scrip_id = underlying_scrip_id(sym)
        if not headers or not scrip_id:
            return []
        now_mono = time.monotonic()
        cached = self._expiry_cache.get(sym)
        if cached and now_mono - cached[0] < 60.0:
            return cached[1]
        try:
            resp = await self._post_dhan(
                DHAN_EXPIRY_LIST_URL,
                headers,
                {"UnderlyingScrip": scrip_id, "UnderlyingSeg": "IDX_I"},
            )
            if resp.status_code >= 400:
                await self.token_manager.handle_rejection(resp, data_api=True, http_client=self._http_client)
                return []
            raw_list = resp.json().get("data") or []
        except (httpx.HTTPError, ValueError):
            return []
        dates: list[date] = []
        for ds in raw_list:
            try:
                dates.append(date.fromisoformat(str(ds)[:10]))
            except ValueError:
                continue
        if dates:
            self._expiry_cache[sym] = (now_mono, dates)
        return dates

    async def get_expiries(
        self, symbol: str, as_of: datetime | None = None, count: int = 8
    ) -> list[ExpiryInfo]:
        sym = symbol.upper()
        now_ist = to_ist(as_of) if as_of is not None else datetime.now(IST)
        listed = [d for d in await self._fetch_expiry_dates(sym) if not has_expired(d, now_ist, sym)]
        if listed:
            cal = {e.expiry_date: e for e in calendar_get_expiries(sym, now_ist, count=16)}
            spec = get_instrument_spec(sym, now_ist)
            return [
                cal.get(d)
                or ExpiryInfo(
                    expiry_date=d,
                    label=f"{d.strftime('%d %b %y')} ({'W' if spec.has_weekly else 'M'})",
                    is_weekly=spec.has_weekly,
                    is_monthly=not spec.has_weekly,
                    dte=(d - now_ist.date()).days,
                    lot_size=spec.lot_size,
                )
                for d in listed[:count]
            ]
        return calendar_get_expiries(sym, now_ist, count=count)

    async def _last_stored_moment(self, symbol: str, expiry: date | None = None) -> datetime | None:
        """The close of the newest stored day, which stands in for live prices while Dhan is off."""
        if self.parquet_provider is None:
            return None
        day = await asyncio.to_thread(self.parquet_provider.latest_date, symbol)
        return last_bar(day, expiry, symbol).replace(second=59, microsecond=999999, tzinfo=IST) if day else None

    def _looks_back(self, as_of: datetime | None) -> bool:
        """A moment that is over, as in the Simulator. Live prices must never answer for it."""
        from app.services.market_schedule import resolve_effective_as_of

        if as_of is None or self.parquet_provider is None:
            return False
        return resolve_effective_as_of(None)[0] - resolve_effective_as_of(as_of)[0] > _STILL_NOW

    async def _last_future_price(self, contract_id: str, at: datetime) -> float:
        """What the future last traded at in the session that is over, or 0 if Dhan can't tell."""
        key = (contract_id, at.date())
        if key in self._future_close:
            return self._future_close[key]
        headers, mapped = self._dhan_headers(), self.scrip_master.to_dhan(contract_id)
        if headers is None or mapped is None or time.monotonic() < self._future_asked.get(key, 0.0):
            return 0.0
        self._future_asked[key] = time.monotonic() + 300.0  # a failing Dhan must not slow down every page
        with suppress(httpx.HTTPError, ValueError, TypeError):
            resp = await self._post_dhan(
                DHAN_INTRADAY_CHART_URL,
                headers,
                {
                    "securityId": mapped[1],
                    "exchangeSegment": mapped[0],
                    "instrument": "FUTIDX" if is_index(parse_contract_id(contract_id).symbol) else "FUTSTK",
                    "interval": "1",
                    "oi": False,
                    "fromDate": f"{key[1].isoformat()} 09:15:00",
                    "toDate": f"{key[1].isoformat()} 15:45:00",
                },
            )
            closes = resp.json().get("close") if resp.status_code < 400 else None
            if closes and float(closes[-1]) > 0:
                self._future_close[key] = round(float(closes[-1]), 2)
        return self._future_close.get(key, 0.0)

    async def get_option_chain(
        self, symbol: str, expiry: date | None = None, as_of: datetime | None = None
    ) -> tuple[MockChainData, list[ExpiryInfo]]:
        from app.services.market_schedule import resolve_effective_as_of

        chain, expiries = await self._read_option_chain(symbol, expiry, as_of)
        known = chain.futures_price > 0 and not is_index(chain.symbol)  # the daily file of stocks has it
        if as_of is None and chain.rows and not known and resolve_effective_as_of(None)[1]:
            # No future ticks while the market is closed, and stored days hold options only.
            price = await self._last_future_price(chain.futures_contract_id, chain.as_of)
            if price > 0:
                chain = replace(chain, futures_price=price)
        return chain, expiries

    def _last_close(self, sym: str, expiry: date) -> MockChainData | None:
        """A stock's prices at the end of the last day, from the exchange's daily file."""
        if self._closing_chain is None or is_index(sym):
            return None
        kept = self._last_closes.get((sym, expiry))
        if kept is not None and time.monotonic() - kept[0] < _LAST_CLOSE_KEPT_S:
            return kept[1]
        closing, chain = self._closing_chain(sym, expiry), None
        if closing is not None:
            chain = replace(
                self._chain_from_quotes(
                    sym, expiry, closing.as_of, closing.spot, dict(closing.calls), dict(closing.puts), 0.0
                ),
                futures_price=closing.future,
            )
        if len(self._last_closes) > 50:
            self._last_closes.clear()
        self._last_closes[sym, expiry] = (time.monotonic(), chain)
        return chain

    async def _close_since(self, sym: str, expiry: date, day: date | None) -> MockChainData | None:
        """The closing prices if they are of this day or newer. They have every strike; stored minutes do not."""
        chain = await asyncio.to_thread(self._last_close, sym, expiry)
        return chain if chain is not None and (day is None or chain.as_of.date() >= day) else None

    async def _read_option_chain(
        self, symbol: str, expiry: date | None, as_of: datetime | None
    ) -> tuple[MockChainData, list[ExpiryInfo]]:
        from app.services.market_schedule import resolve_effective_as_of

        sym = symbol.upper()
        now_ist, _ = resolve_effective_as_of(as_of)
        # Off hours the prices are the last session's, but its expiry may be over by now.
        listed_at = now_ist if as_of is not None else datetime.now(IST)
        expiries = await self.get_expiries(sym, as_of=listed_at)
        if expiry is not None and expiry < listed_at.date():
            expiry = None  # already expired: move on to the nearest live expiry
        chosen_expiry = expiry or expiries[0].expiry_date
        spec = get_instrument_spec(sym, chosen_expiry)

        if self.parquet_provider is not None and self._looks_back(as_of):
            with suppress(FileNotFoundError, ValueError, duckdb.Error):
                return await self.parquet_provider.get_option_chain(sym, expiry=expiry, as_of=now_ist)
            if now_ist.date() < datetime.now(IST).date():
                return self._no_prices(sym, chosen_expiry, now_ist), expiries

        # 1. No live Dhan data: the last recorded day, else (tests only) the mock, else an empty chain
        if not self.token_manager.market_data_ready():
            latest_dt = await self._last_stored_moment(sym, expiry if as_of is not None else chosen_expiry)
            if latest_dt is not None and as_of is not None and now_ist.date() == latest_dt.date():
                latest_dt = min(latest_dt, now_ist)
            closed = await self._close_since(sym, chosen_expiry, latest_dt.date() if latest_dt else None)
            if closed is not None and not self._looks_back(as_of):
                return closed, expiries
            if self.parquet_provider is not None and latest_dt is not None:
                try:
                    if as_of is not None:
                        return await self.parquet_provider.get_option_chain(sym, expiry=expiry, as_of=latest_dt)
                    chain, _ = await self.parquet_provider.get_option_chain(
                        sym, expiry=chosen_expiry, as_of=latest_dt
                    )
                    return chain, expiries
                except (FileNotFoundError, ValueError):
                    pass
            if self.mock_fallback is not None:
                chain, _ = await self.mock_fallback.get_option_chain(sym, expiry=chosen_expiry, as_of=as_of)
                return chain, expiries

            return self._no_prices(sym, chosen_expiry, now_ist), expiries

        # 2. Live DhanHQ credentials active: fetch real REST Option Chain + overlay live WS ticks!
        spot_tick = self.ticks.get(build_spot_contract_id(sym))

        rest_chain = await self._fetch_rest_option_chain(sym, chosen_expiry, now_ist)
        if rest_chain is not None and (spot_tick is None or spot_tick.ltp <= 0):
            return rest_chain, expiries

        market_closed = resolve_effective_as_of(None)[1]
        if (
            rest_chain is None
            and market_closed
            and (closed := await self._close_since(sym, chosen_expiry, now_ist.date())) is not None
        ):
            return closed, expiries  # the few options that ticked are less than the whole closing list

        if spot_tick is None or spot_tick.ltp <= 0:
            if market_closed:  # the last session's recorded prices are the newest
                latest_dt = await self._last_stored_moment(sym, chosen_expiry)
                closed = await self._close_since(sym, chosen_expiry, latest_dt.date() if latest_dt else None)
                if closed is not None:
                    return closed, expiries
                if self.parquet_provider is not None and latest_dt is not None:
                    with suppress(FileNotFoundError, ValueError, duckdb.Error):
                        stored, _ = await self.parquet_provider.get_option_chain(
                            sym, expiry=chosen_expiry, as_of=latest_dt
                        )
                        return stored, expiries
            if self.mock_fallback is not None:
                chain, _ = await self.mock_fallback.get_option_chain(sym, expiry=chosen_expiry, as_of=now_ist)
                return chain, expiries
            return self._no_prices(sym, chosen_expiry, now_ist), expiries

        kept = self._live_chains.get((sym, chosen_expiry))
        if kept is not None and time.monotonic() - kept[0] < _LIVE_CHAIN_KEPT_S:
            return kept[1], expiries

        # Live ticks lead; Dhan's option chain covers the strikes that have not ticked yet.
        spot_val = spot_tick.ltp
        rest_by_k = {r.strike: r for r in rest_chain.rows} if rest_chain else {}
        near = _strikes_around(spot_val, spec, self.scrip_master.strikes(sym, chosen_expiry) or sorted(rest_by_k))
        strikes = sorted({*near, *rest_by_k})
        calls = {k: self._best_known(spec, sym, chosen_expiry, k, "CE", rest_by_k.get(k)) for k in strikes}
        puts = {k: self._best_known(spec, sym, chosen_expiry, k, "PE", rest_by_k.get(k)) for k in strikes}
        day_open = await self._fetch_day_open_rest(sym, now_ist.date())
        chain = self._chain_from_quotes(sym, chosen_expiry, now_ist, spot_val, calls, puts, day_open)
        self._live_chains = {k: v for k, v in self._live_chains.items() if time.monotonic() - v[0] < _LIVE_CHAIN_KEPT_S}
        self._live_chains[sym, chosen_expiry] = (time.monotonic(), chain)
        return chain, expiries

    def _best_known(
        self, spec: InstrumentSpec, sym: str, expiry: date, strike: float, opt: Side, rest: MockOptionRow | None
    ) -> SideQuote | None:
        """The newest price Dhan sent for this option, or None if it sent none."""
        tick = self.ticks.get(build_option_contract_id(spec.exchange, sym, expiry, strike, opt))
        side = opt.lower()
        oi = int(getattr(rest, f"{side}_oi", 0))
        oi_change = int(getattr(rest, f"{side}_oi_change", 0))
        if tick is not None and tick.ltp > 0:
            return SideQuote(ltp=tick.ltp, bid=tick.bid, ask=tick.ask, oi=tick.oi or oi, oi_change=oi_change)
        if rest is None:
            return None
        return SideQuote(
            ltp=getattr(rest, f"{side}_ltp"),
            bid=getattr(rest, f"{side}_bid"),
            ask=getattr(rest, f"{side}_ask"),
            oi=oi,
            oi_change=oi_change,
        )

    def _live_price(self, contract_id: str) -> float:
        tick = self.ticks.get(contract_id)
        return tick.ltp if tick is not None and tick.ltp > 0 else 0.0

    def _chain_from_quotes(
        self,
        sym: str,
        expiry: date,
        as_of: datetime,
        spot: float,
        calls: dict[float, SideQuote | None],
        puts: dict[float, SideQuote | None],
        day_open: float,
    ) -> MockChainData:
        """A chain of exactly what Dhan sent. Strikes without any price are left out."""
        spec = get_instrument_spec(sym, expiry)
        t_years = max(time_to_expiry_years(as_of, expiry), 1.0 / (365.0 * 24.0))
        call_px = {k: q.ltp for k, q in calls.items() if q is not None and q.ltp > 0}
        put_px = {k: q.ltp for k, q in puts.items() if q is not None and q.ltp > 0}
        priced = sorted(call_px.keys() | put_px.keys())
        future_id = future_contract_for(sym, expiry)
        synthetic = forward_from_prices(call_px, put_px)
        return MockChainData(
            symbol=sym,
            exchange=spec.exchange,
            expiry=expiry,
            as_of=as_of,
            spot=round(spot, 2),
            futures_price=round(self._live_price(future_id), 2),
            forward_price=round(synthetic[0], 2) if synthetic else 0.0,
            india_vix=round(self._live_price(_VIX_CID), 2),
            atm_strike=nearest_strike(priced, spot),
            lot_size=spec.lot_size,
            strike_step=spec.strike_step,
            futures_contract_id=future_id,
            rows=[
                option_row(
                    spec, sym, expiry, k, calls.get(k), puts.get(k), synthetic[0] if synthetic else spot, t_years
                )
                for k in priced
            ],
            day_open=day_open,
        )

    def _no_prices(self, sym: str, expiry: date, as_of: datetime) -> MockChainData:
        """Nothing to show: every price is 0, which the screens present as "not available"."""
        return replace(
            self._chain_from_quotes(sym, expiry, as_of, 0.0, {}, {}, 0.0), futures_price=0.0, india_vix=0.0
        )

    async def live_option_chain(self, symbol: str, expiry: date) -> MockChainData | None:
        """Dhan's own current prices, or None. Never stored or test prices."""
        if not self.token_manager.market_data_ready():
            return None
        now = datetime.now(IST)
        chain = await self._fetch_rest_option_chain(symbol.upper(), expiry, now)
        if chain is None or (now - chain.as_of).total_seconds() > _LIVE_SNAPSHOT_MAX_AGE_S:
            return None
        return chain

    def spot_now(self, symbol: str) -> float | None:
        tick = self.ticks.get(build_spot_contract_id(symbol))
        fresh = tick is not None and tick.updated_at and datetime.now(IST) - tick.updated_at < _SPOT_FRESH
        return tick.ltp if tick is not None and fresh and tick.ltp > 0 else None

    def sizes(self, contract_id: str) -> tuple[int, int] | None:
        tick = self.ticks.get(contract_id)
        return (tick.buy_qty, tick.sell_qty) if tick is not None and tick.buy_qty + tick.sell_qty > 0 else None

    async def live_spot(self, symbol: str, now: datetime, within: timedelta = timedelta(minutes=1)) -> float | None:
        """The current price of an index or share from Dhan, or None. Never a stored one."""
        tick = self.ticks.get(build_spot_contract_id(symbol))
        if tick is not None and tick.updated_at and now - tick.updated_at < within and tick.ltp > 0:
            return tick.ltp
        expiries = await self.get_expiries(symbol, count=1)
        if not expiries:
            return None
        chain = await self.live_option_chain(symbol, expiries[0].expiry_date)
        return chain.spot if chain is not None and chain.spot > 0 else None

    def live_vix(self) -> float | None:
        return self._live_price(_VIX_CID) or None

    def _closing_quotes(self, contract_ids: list[str]) -> dict[str, LegQuoteSchema]:
        by_chain: dict[tuple[str, date], list[str]] = {}
        for cid in contract_ids:
            parsed = parse_contract_id(cid)
            if parsed.expiry is not None:
                by_chain.setdefault((parsed.symbol, parsed.expiry), []).append(cid)
        quotes: dict[str, LegQuoteSchema] = {}
        for (sym, expiry), cids in by_chain.items():
            if (chain := self._last_close(sym, expiry)) is not None:
                quotes |= chain_quotes(chain, cids, chain.as_of)
        return quotes

    async def get_contract_quotes(
        self, contract_ids: list[str], as_of: datetime | None = None
    ) -> dict[str, LegQuoteSchema]:
        from app.services.market_schedule import resolve_effective_as_of

        now_ist, _ = resolve_effective_as_of(as_of)
        if self.parquet_provider is not None and self._looks_back(as_of):
            recorded = await self.parquet_provider.get_contract_quotes(contract_ids, as_of=now_ist)
            if recorded or now_ist.date() < datetime.now(IST).date():
                return recorded
        if not self.token_manager.market_data_ready():
            # Price positions at the same stored moment as the chain on screen, never at another one.
            by_symbol: dict[str, list[str]] = {}
            for cid in contract_ids:
                by_symbol.setdefault(parse_contract_id(cid).symbol, []).append(cid)
            stored: dict[str, LegQuoteSchema] = {}
            for sym, cids in by_symbol.items():
                latest_dt = await self._last_stored_moment(sym)
                closing = await asyncio.to_thread(self._closing_quotes, cids)
                stored |= {
                    cid: q for cid, q in closing.items() if latest_dt is None or q.updated_at.date() >= latest_dt.date()
                }
                cids = [cid for cid in cids if cid not in stored]
                if not cids:
                    continue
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
                if parsed.expiry is None or parsed.kind not in ("CE", "PE"):
                    continue
                grouped.setdefault((parsed.symbol, parsed.expiry), []).append(cid)
            for (sym, exp_date), cids in grouped.items():
                chain, _ = await self.get_option_chain(sym, expiry=exp_date, as_of=now_ist)
                if chain.expiry != exp_date:
                    continue
                fresh = (now_real - chain.as_of).total_seconds() <= _LIVE_SNAPSHOT_MAX_AGE_S
                quotes |= chain_quotes(chain, cids, chain.as_of, is_live=fresh)

        # Overlay live Dhan WS ticks wherever present
        for cid in contract_ids:
            tick = self.ticks.get(cid)
            if tick is None or tick.ltp <= 0:
                continue
            parsed = parse_contract_id(cid)
            if parsed.expiry is None or parsed.kind == "SPOT":
                continue
            if parsed.kind == "FUT":
                quotes[cid] = LegQuoteSchema(
                    contract_id=cid,
                    expiry=parsed.expiry,
                    strike=None,
                    option_type="FUT",
                    ltp=tick.ltp,
                    bid=tick.bid,
                    ask=tick.ask,
                    iv=0.0,
                    delta=1.0,
                    gamma=0.0,
                    theta=0.0,
                    vega=0.0,
                    forward_price=tick.ltp,
                    updated_at=tick.updated_at or now_ist,
                    is_live=self._connected_ws,
                )
                continue
            base_q = quotes.get(cid)
            forward = (base_q.forward_price if base_q else 0.0) or self._live_price(
                build_spot_contract_id(parsed.symbol)
            )
            if forward <= 0 or parsed.strike is None:
                continue
            t_years = max(time_to_expiry_years(now_ist, parsed.expiry), 1.0 / (365.0 * 24.0))
            iv = implied_volatility_black76(tick.ltp, forward, parsed.strike, t_years, parsed.kind, r=0.0)
            if iv <= SIGMA_FLOOR:  # no time value in the price: the chain knows it from the other side
                iv = base_q.iv / 100.0 if base_q else 0.0
            g = greeks_black76_scalar(forward, parsed.strike, t_years, iv, parsed.kind, r=0.0)
            quotes[cid] = LegQuoteSchema(
                contract_id=cid,
                expiry=parsed.expiry,
                strike=parsed.strike,
                option_type=parsed.kind,
                ltp=tick.ltp,
                bid=tick.bid,
                ask=tick.ask,
                iv=round(iv * 100.0, 2),
                delta=round(g.delta, 4),
                gamma=round(g.gamma, 6),
                theta=round(g.theta, 2),
                vega=round(g.vega, 2),
                forward_price=forward,
                updated_at=tick.updated_at or now_ist,
                is_live=self._connected_ws,
            )
        return quotes

    async def build_tick_frame(
        self,
        symbol: Symbol,
        chain_expiry: date | None,
        active_contracts: list[str],
        as_of: datetime | None = None,
    ) -> WsTickFrameSchema:
        from app.services.market_schedule import resolve_effective_as_of

        now_ist, _ = resolve_effective_as_of(as_of)
        chain, _ = await self.get_option_chain(symbol, expiry=chain_expiry, as_of=as_of)
        if self.token_manager.market_data_ready() and chain.rows:
            # The one place that decides what to stream. Doing it for every chain that is read would
            # drop the open legs' own prices each time, and get them back only a moment later.
            near = _strikes_around(
                chain.spot,
                get_instrument_spec(symbol, chain.expiry),
                self.scrip_master.strikes(symbol, chain.expiry),
            )
            self._update_desired_subscriptions(
                symbol, chain.expiry, sorted({*near, *(r.strike for r in chain.rows)}), active_contracts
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
            candles={
                cid: MinuteCandleSchema.model_validate(candle, from_attributes=True)
                for cid, candle in self.current_candles(
                    [build_spot_contract_id(symbol), *active_contracts]
                ).items()
            },
        )
