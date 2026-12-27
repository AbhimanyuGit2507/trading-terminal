"""DhanHQ Security Master CSV cache and O(1) ContractId <-> (ExchangeSegment, SecurityId) mapper."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
import time
from array import array
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx

from app.core.calendar import IST, register_listed_contracts, to_ist
from app.core.contracts import (
    build_future_contract_id,
    build_option_contract_id,
    build_spot_contract_id,
    parse_contract_id,
)
from app.core.network import create_dhan_httpx_client
from app.core.stocks import Stock, find_stock, register_listed_stocks

DHAN_SCRIP_MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"

# Fallback canonical Spot/Index security IDs on Dhan IDX_I
DEFAULT_INDEX_SECURITY_IDS: dict[str, tuple[str, str]] = {
    "IDX_I:NIFTY:SPOT": ("IDX_I", "13"),
    "IDX_I:BANKNIFTY:SPOT": ("IDX_I", "25"),
    "IDX_I:FINNIFTY:SPOT": ("IDX_I", "27"),
    "IDX_I:SENSEX:SPOT": ("IDX_I", "51"),
    "IDX_I:INDIAVIX:SPOT": ("IDX_I", "21"),
}

logger = logging.getLogger(__name__)

_RETRY_S = 120.0
_SUPPORTED_UNDERLYINGS = frozenset({"NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"})

# Dhan numeric ExchangeSegment codes in binary WS packets -> string segment
BINARY_SEG_CODE_TO_NAME: dict[int, str] = {
    0: "IDX_I",
    1: "NSE_EQ",
    2: "NSE_FNO",
    3: "NSE_CURRENCY",
    4: "BSE_EQ",
    5: "MCX_COMM",
    7: "BSE_CURRENCY",
    8: "BSE_FNO",
}


def _normalize_segment(exch: str, seg: str) -> str:
    e = exch.strip().upper()
    s = seg.strip().upper()
    if s in ("I", "IDX_I", "INDEX"):
        return "IDX_I"
    if e == "NSE" and s in ("D", "FNO", "NSE_FNO"):
        return "NSE_FNO"
    if e == "BSE" and s in ("D", "FNO", "BSE_FNO"):
        return "BSE_FNO"
    if e == "NSE" and s in ("E", "EQ", "NSE_EQ"):
        return "NSE_EQ"
    return f"{e}_{s}" if s else e


_INDEX_EXACT_ALIASES: dict[str, str] = {
    "NIFTY": "NIFTY",
    "NIFTY50": "NIFTY",
    "NIFTY 50": "NIFTY",
    "BANKNIFTY": "BANKNIFTY",
    "NIFTYBANK": "BANKNIFTY",
    "NIFTY BANK": "BANKNIFTY",
    "FINNIFTY": "FINNIFTY",
    "NIFTYFINSERVICE": "FINNIFTY",
    "NIFTY FIN SERVICE": "FINNIFTY",
    "SENSEX": "SENSEX",
    "BSESENSEX": "SENSEX",
    "BSE SENSEX": "SENSEX",
}


def _parse_underlying(trading_sym: str, custom_sym: str) -> str | None:
    for raw in (trading_sym, custom_sym):
        up = raw.strip().upper()
        for sym in ("BANKNIFTY", "FINNIFTY", "NIFTY", "SENSEX"):
            if up == sym or up.startswith((f"{sym}-", f"{sym} ")):
                return sym
    return None


def _parse_exact_index(trading_sym: str, custom_sym: str) -> str | None:
    for raw in (trading_sym, custom_sym):
        up = " ".join(raw.strip().upper().split())
        if up in _INDEX_EXACT_ALIASES:
            return _INDEX_EXACT_ALIASES[up]
        compact = up.replace(" ", "")
        if compact in _INDEX_EXACT_ALIASES:
            return _INDEX_EXACT_ALIASES[compact]
    return None


_TERM = re.compile(r"-[A-Z][a-z]{2}\d{4}(?:-|$)")  # RELIANCE-Dec2026-1200-CE
_FEWEST_STOCKS = 100  # NSE lists over 200; fewer means that the list was cut short


@dataclass(slots=True)
class StockContracts:
    """One stock's options of one expiry. Tens of thousands exist, so they are kept as plain numbers."""

    strikes: array[float] = field(default_factory=lambda: array("d"))
    calls: array[int] = field(default_factory=lambda: array("Q"))  # Dhan's id of each strike, 0 if none
    puts: array[int] = field(default_factory=lambda: array("Q"))
    future: int = 0

    def id_of(self, strike: float, kind: str) -> int:
        at = bisect_left(self.strikes, strike)
        if at == len(self.strikes) or self.strikes[at] != strike:
            return 0
        return (self.calls if kind == "CE" else self.puts)[at]


class StockListing:
    """Reads the stock lines of Dhan's list while the index lines are read by someone else."""

    def __init__(self) -> None:
        self.stocks: dict[str, Stock] = {}
        self.contracts: dict[str, dict[date, StockContracts]] = {}
        self._shares: dict[str, tuple[str, str]] = {}  # symbol -> (Dhan's id, company name)
        self._found: dict[tuple[str, str], dict[float, list[int]]] = {}
        self._futures: dict[tuple[str, str], tuple[int, float]] = {}
        self._terms: dict[tuple[str, str], tuple[int, float]] = {}  # (lot, tick)
        self._at: dict[str, int] = {}

    def header(self, line: str) -> None:
        self._at = {name: i for i, name in enumerate(line.strip().split(","))}

    def offer(self, line: str) -> None:
        """Take in a line if it is about a share on NSE or its contracts."""
        if not line.startswith("NSE,") or self._at.get("SEM_EXM_EXCH_ID") != 0:
            return
        cells = next(csv.reader([line])) if '"' in line else line.rstrip("\r\n").split(",")
        if len(cells) < len(self._at):
            return

        def cell(name: str) -> str:
            at = self._at.get(name)
            return cells[at].strip() if at is not None else ""

        kind, symbol, number = cell("SEM_INSTRUMENT_NAME"), cell("SEM_TRADING_SYMBOL"), cell("SEM_SMST_SECURITY_ID")
        if not number.isdigit():
            return
        if kind == "EQUITY":
            if cell("SEM_SERIES") == "EQ":
                self._shares[symbol] = (number, cell("SEM_CUSTOM_SYMBOL") or symbol)
            return
        named = _TERM.search(symbol)
        if kind not in ("OPTSTK", "FUTSTK") or named is None:
            return
        key = (symbol[: named.start()], cell("SEM_EXPIRY_DATE")[:10])
        try:
            tick = float(cell("SEM_TICK_SIZE") or 5) / 100
            if kind == "FUTSTK":
                self._futures[key] = (int(number), tick)
                return
            strike, lot = float(cell("SEM_STRIKE_PRICE")), int(float(cell("SEM_LOT_UNITS")))
        except ValueError:
            return
        side = {"CE": 0, "PE": 1}.get(cell("SEM_OPTION_TYPE"))
        if side is None or lot <= 0 or strike <= 0:
            return
        self._terms[key] = (lot, tick)
        self._found.setdefault(key, {}).setdefault(strike, [0, 0])[side] = int(number)

    def finish(self) -> None:
        """Turn what was found into the compact form. The working copy is dropped as it is used up."""
        while self._found:
            key, by_strike = self._found.popitem()
            symbol, day = key
            share = self._shares.get(symbol)
            try:
                expiry = date.fromisoformat(day)
            except ValueError:
                continue
            if share is None:
                continue
            (lot, tick), (future, future_tick) = self._terms[key], self._futures.get(key, (0, 0.05))
            strikes = sorted(by_strike)
            self.contracts.setdefault(symbol, {})[expiry] = StockContracts(
                strikes=array("d", strikes),
                calls=array("Q", (by_strike[k][0] for k in strikes)),
                puts=array("Q", (by_strike[k][1] for k in strikes)),
                future=future,
            )
            stock = self.stocks.setdefault(
                symbol, Stock(symbol, share[1], "", share[0], tick, future_tick, freeze_qty=0)
            )
            stock.lots[expiry] = lot
        for symbol, stock in self.stocks.items():
            nearest = self.contracts[symbol][min(self.contracts[symbol])].strikes
            gaps = Counter(round(b - a, 2) for a, b in pairwise(nearest))
            stock.strike_step = min(gaps, key=lambda g: (-gaps[g], g)) if gaps else 0.0


def _wanted_lines(lines: Iterable[str], stocks: StockListing) -> Iterator[str]:
    """The header and every line that can name one of our indices: about one in twenty.

    The stock lines go to `stocks` on the way, so that the long file is read only once.
    """
    rows = iter(lines)
    for head in rows:
        stocks.header(head)
        yield head
        break
    for line in rows:
        if "STK," in line or ",EQUITY," in line:
            stocks.offer(line)
            continue
        upper = line.upper()
        if "NIFTY" in upper or "SENSEX" in upper or "VIX" in upper:
            yield line


class DhanScripMaster:
    """Bidirectional O(1) lookup between canonical ContractId and Dhan (ExchangeSegment, SecurityId)."""

    fewest_stocks = _FEWEST_STOCKS

    def __init__(self, cache_path: str | Path) -> None:
        self.cache_path = Path(cache_path)
        self.contract_to_dhan: dict[str, tuple[str, str]] = dict(DEFAULT_INDEX_SECURITY_IDS)
        self.dhan_to_contract: dict[tuple[str, str], str] = {
            v: k for k, v in DEFAULT_INDEX_SECURITY_IDS.items()
        }
        self.loaded_at: datetime | None = None
        self.listed_lots: dict[str, dict[date, int]] = {}
        self._future_ticks: dict[str, float] = {}
        self._stocks: dict[str, dict[date, StockContracts]] = {}
        self._load_lock = asyncio.Lock()
        self._try_again_at = 0.0

    def is_fresh_today(self) -> bool:
        if not self.cache_path.exists():
            return False
        mtime_ist = datetime.fromtimestamp(self.cache_path.stat().st_mtime, tz=IST)
        today_ist = datetime.now(IST).date()
        return mtime_ist.date() == today_ist and len(self.contract_to_dhan) > len(
            DEFAULT_INDEX_SECURITY_IDS
        )

    def learn(self, contract_id: str, segment: str, security_id: str) -> None:
        """A contract this app has traded before, so that leaving it never waits for the full list."""
        self.contract_to_dhan.setdefault(contract_id, (segment, security_id))
        self.dhan_to_contract.setdefault((segment, security_id), contract_id)

    def load_from_csv_iter(self, lines: Any, keep_if_worse: bool = False) -> int:
        c2d: dict[str, tuple[str, str]] = dict(DEFAULT_INDEX_SECURITY_IDS)
        d2c: dict[tuple[str, str], str] = {
            v: k for k, v in DEFAULT_INDEX_SECURITY_IDS.items()
        }

        lots: dict[str, dict[date, int]] = {}
        future_ticks: dict[str, float] = {}
        reader = csv.DictReader(lines)
        count = 0
        for row in reader:
            exch = (row.get("SEM_EXM_EXCH_ID") or row.get("EXCH_ID") or "").strip().upper()
            seg = (row.get("SEM_SEGMENT") or row.get("SEGMENT") or "").strip().upper()
            sec_id = (row.get("SEM_SMST_SECURITY_ID") or row.get("SECURITY_ID") or "").strip()
            instr = (row.get("SEM_INSTRUMENT_NAME") or row.get("INSTRUMENT") or "").strip().upper()
            t_sym = (row.get("SEM_TRADING_SYMBOL") or row.get("UNDERLYING_SYMBOL") or "").strip()
            c_sym = (row.get("SEM_CUSTOM_SYMBOL") or row.get("SYMBOL_NAME") or "").strip()
            exp_raw = (row.get("SEM_EXPIRY_DATE") or row.get("SM_EXPIRY_DATE") or "").strip()
            strike_raw = (row.get("SEM_STRIKE_PRICE") or row.get("STRIKE_PRICE") or "").strip()
            opt_raw = (row.get("SEM_OPTION_TYPE") or row.get("OPTION_TYPE") or "").strip().upper()

            if not sec_id:
                continue

            norm_seg = _normalize_segment(exch, seg)
            if norm_seg == "IDX_I" or instr == "INDEX":
                up_sym = t_sym.upper().replace(" ", "")
                if up_sym in ("INDIAVIX", "INDIAVIXINDEX"):
                    cid = "IDX_I:INDIAVIX:SPOT"
                else:
                    sym = _parse_exact_index(t_sym, c_sym)
                    if sym is None:
                        continue
                    cid = build_spot_contract_id(sym)
                key = ("IDX_I", sec_id)
                c2d[cid] = key
                d2c[key] = cid
                count += 1
                continue

            if norm_seg not in ("NSE_FNO", "BSE_FNO") or instr not in ("FUTIDX", "OPTIDX"):
                continue

            underlying = _parse_underlying(t_sym, c_sym)
            if underlying not in _SUPPORTED_UNDERLYINGS or not exp_raw:
                continue

            try:
                exp_date = date.fromisoformat(exp_raw[:10])
            except ValueError:
                continue

            exch_seg = "NSE_FNO" if norm_seg == "NSE_FNO" else "BSE_FNO"
            if instr == "FUTIDX":
                cid = build_future_contract_id(exch_seg, underlying, exp_date)  # type: ignore[arg-type]
                with suppress(ValueError):
                    if (tick := float(row.get("SEM_TICK_SIZE") or 0) / 100) > 0:
                        future_ticks[underlying] = tick
            else:
                if opt_raw not in ("CE", "PE"):
                    continue
                try:
                    strike_val = float(strike_raw)
                except ValueError:
                    continue
                cid = build_option_contract_id(
                    exch_seg, underlying, exp_date, strike_val, opt_raw  # type: ignore[arg-type]
                )
                try:
                    lot = int(float(row.get("SEM_LOT_UNITS") or row.get("LOT_SIZE") or 0))
                except ValueError:
                    lot = 0
                if lot > 0:
                    lots.setdefault(underlying, {})[exp_date] = lot

            key = (exch_seg, sec_id)
            c2d[cid] = key
            d2c[key] = cid
            count += 1

        fewest = max(len(DEFAULT_INDEX_SECURITY_IDS) + 1, len(self.contract_to_dhan) // 2)
        if keep_if_worse and len(c2d) < fewest:
            # An error page or half a file must not replace a list that works.
            raise ValueError("Dhan's instrument list is incomplete.")
        self.contract_to_dhan = c2d
        self.dhan_to_contract = d2c
        self.listed_lots = lots
        self._future_ticks = future_ticks
        self.loaded_at = datetime.now(IST)
        return count

    def load_from_csv_text(self, csv_text: str) -> int:
        return self.load_from_csv_iter(io.StringIO(csv_text))

    def _load_from_file_sync(self) -> int:
        stocks = StockListing()
        with self.cache_path.open("r", encoding="utf-8", errors="ignore") as fh:
            count = self.load_from_csv_iter(_wanted_lines(fh, stocks))
        self.loaded_at = datetime.fromtimestamp(self.cache_path.stat().st_mtime, tz=IST)
        self._publish(stocks, self.loaded_at.date())
        return count

    def _publish(self, stocks: StockListing, day: date) -> None:
        """Tell the rest of the app. Only a full download is authoritative, never a cut-off file."""
        stocks.finish()
        lots = dict(self.listed_lots) if len(self.listed_lots) == len(_SUPPORTED_UNDERLYINGS) else {}
        if len(stocks.stocks) >= self.fewest_stocks:
            self._stocks = stocks.contracts
            register_listed_stocks(stocks.stocks)
            lots |= {symbol: stock.lots for symbol, stock in stocks.stocks.items()}
        if lots:
            register_listed_contracts(lots, day, self._future_ticks)

    def _take_download(self, tmp_path: Path) -> int:
        stocks = StockListing()
        with tmp_path.open("r", encoding="utf-8", errors="ignore") as fh:
            self.load_from_csv_iter(_wanted_lines(fh, stocks), keep_if_worse=True)
        tmp_path.replace(self.cache_path)
        self._publish(stocks, datetime.now(IST).date())
        return len(self.contract_to_dhan)

    async def ensure_loaded(
        self,
        force_refresh: bool = False,
        http_client: httpx.AsyncClient | None = None,
    ) -> int:
        """Load cached CSV if fresh today; otherwise download from Dhan and cache locally."""
        async with self._load_lock:
            today_ist = datetime.now(IST).date()
            if (
                not force_refresh
                and self.loaded_at is not None
                and self.loaded_at.date() == today_ist
                and len(self.contract_to_dhan) > len(DEFAULT_INDEX_SECURITY_IDS)
            ):
                return len(self.contract_to_dhan)

            if not force_refresh and self.cache_path.exists():
                mtime_ist = to_ist(datetime.fromtimestamp(self.cache_path.stat().st_mtime, tz=IST))
                if mtime_ist.date() == today_ist:
                    return await asyncio.to_thread(self._load_from_file_sync)

            if not force_refresh and time.monotonic() < self._try_again_at:
                return len(self.contract_to_dhan)
            try:
                if http_client is not None:
                    resp = await http_client.get(DHAN_SCRIP_MASTER_URL)
                    resp.raise_for_status()
                    def _write_and_parse(txt: str) -> int:
                        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                        tmp_path = self.cache_path.with_suffix(".tmp")
                        tmp_path.write_text(txt, encoding="utf-8")
                        return self._take_download(tmp_path)
                    return await asyncio.to_thread(_write_and_parse, resp.text)
                async with create_dhan_httpx_client(timeout=45.0, follow_redirects=True) as client:
                    self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp_path = self.cache_path.with_suffix(".tmp")
                    async with client.stream("GET", DHAN_SCRIP_MASTER_URL) as resp:
                        resp.raise_for_status()
                        with tmp_path.open("wb") as out_fh:
                            async for chunk in resp.aiter_bytes(chunk_size=65536):
                                out_fh.write(chunk)
                return await asyncio.to_thread(self._take_download, tmp_path)
            except (httpx.HTTPError, OSError, ValueError) as exc:
                logger.warning("Dhan's instrument list could not be loaded: %s", exc)
                self._try_again_at = time.monotonic() + _RETRY_S
                if self.cache_path.exists() and self.loaded_at is None:
                    return await asyncio.to_thread(self._load_from_file_sync)
                return len(self.contract_to_dhan)

    def to_dhan(self, contract_id: str) -> tuple[str, str] | None:
        known = self.contract_to_dhan.get(contract_id)
        if known is None and (known := self._stock_to_dhan(contract_id)) is not None:
            self.learn(contract_id, *known)  # the price feed names contracts by number only
        return known

    def _stock_to_dhan(self, contract_id: str) -> tuple[str, str] | None:
        try:
            contract = parse_contract_id(contract_id)
        except ValueError:
            return None
        if contract.kind == "SPOT":
            stock = find_stock(contract.symbol)
            return ("NSE_EQ", stock.security_id) if stock is not None else None
        listed = self._stocks.get(contract.symbol, {}).get(contract.expiry)  # type: ignore[arg-type]
        if listed is None or contract.exchange != "NSE_FNO":
            return None
        number = listed.future if contract.kind == "FUT" else listed.id_of(contract.strike or 0.0, contract.kind)
        return ("NSE_FNO", str(number)) if number else None

    def stock_contracts(self) -> list[tuple[str, dict[date, StockContracts]]]:
        return list(self._stocks.items())

    def strikes(self, symbol: str, expiry: date) -> list[float]:
        """Every strike the exchange lists for a stock. Their gaps differ within one expiry."""
        listed = self._stocks.get(symbol, {}).get(expiry)
        return list(listed.strikes) if listed is not None else []

    def to_contract(self, exchange_segment: str | int, security_id: str | int) -> str | None:
        seg = (
            BINARY_SEG_CODE_TO_NAME.get(exchange_segment, str(exchange_segment))
            if isinstance(exchange_segment, int)
            else str(exchange_segment)
        )
        known = self.dhan_to_contract.get((seg, str(security_id)))
        if known is None and seg == "NSE_FNO" and (known := self._stock_contract(str(security_id))) is not None:
            self.learn(known, seg, str(security_id))
        return known

    def _stock_contract(self, security_id: str) -> str | None:
        if not security_id.isdigit():
            return None
        number = int(security_id)
        for symbol, expiries in self._stocks.items():
            for expiry, listed in expiries.items():
                if number and number == listed.future:
                    return build_future_contract_id("NSE_FNO", symbol, expiry)
                for kind, numbers in (("CE", listed.calls), ("PE", listed.puts)):
                    if number and number in numbers:
                        strike = listed.strikes[numbers.index(number)]
                        return build_option_contract_id("NSE_FNO", symbol, expiry, strike, kind)  # type: ignore[arg-type]
        return None
