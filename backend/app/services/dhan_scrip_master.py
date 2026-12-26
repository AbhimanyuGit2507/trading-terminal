"""DhanHQ Security Master CSV cache and O(1) ContractId <-> (ExchangeSegment, SecurityId) mapper."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import time
from collections.abc import Iterable, Iterator
from datetime import date, datetime
from itertools import islice
from pathlib import Path
from typing import Any

import httpx

from app.core.calendar import IST, register_listed_contracts, to_ist
from app.core.contracts import (
    build_future_contract_id,
    build_option_contract_id,
    build_spot_contract_id,
)
from app.core.network import create_dhan_httpx_client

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


def _index_lines(lines: Iterable[str]) -> Iterator[str]:
    """The header and every line that can name one of our indices: about one in twenty."""
    rows = iter(lines)
    yield from islice(rows, 1)
    for line in rows:
        upper = line.upper()
        if "NIFTY" in upper or "SENSEX" in upper or "VIX" in upper:
            yield line


class DhanScripMaster:
    """Bidirectional O(1) lookup between canonical ContractId and Dhan (ExchangeSegment, SecurityId)."""

    def __init__(self, cache_path: str | Path) -> None:
        self.cache_path = Path(cache_path)
        self.contract_to_dhan: dict[str, tuple[str, str]] = dict(DEFAULT_INDEX_SECURITY_IDS)
        self.dhan_to_contract: dict[tuple[str, str], str] = {
            v: k for k, v in DEFAULT_INDEX_SECURITY_IDS.items()
        }
        self.loaded_at: datetime | None = None
        self.listed_lots: dict[str, dict[date, int]] = {}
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
        self.loaded_at = datetime.now(IST)
        return count

    def load_from_csv_text(self, csv_text: str) -> int:
        return self.load_from_csv_iter(io.StringIO(csv_text))

    def _load_from_file_sync(self) -> int:
        with self.cache_path.open("r", encoding="utf-8", errors="ignore") as fh:
            count = self.load_from_csv_iter(_index_lines(fh))
        self.loaded_at = datetime.fromtimestamp(self.cache_path.stat().st_mtime, tz=IST)
        file_day = self.loaded_at.date()
        # Only a full download is authoritative; ignore truncated or partial files.
        if len(self.listed_lots) == len(_SUPPORTED_UNDERLYINGS):
            register_listed_contracts(self.listed_lots, file_day)
        return count

    def _take_download(self, tmp_path: Path) -> int:
        with tmp_path.open("r", encoding="utf-8", errors="ignore") as fh:
            self.load_from_csv_iter(_index_lines(fh), keep_if_worse=True)
        tmp_path.replace(self.cache_path)
        if len(self.listed_lots) == len(_SUPPORTED_UNDERLYINGS):  # only a full list is authoritative
            register_listed_contracts(self.listed_lots, datetime.now(IST).date())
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
        return self.contract_to_dhan.get(contract_id)

    def to_contract(self, exchange_segment: str | int, security_id: str | int) -> str | None:
        seg = (
            BINARY_SEG_CODE_TO_NAME.get(exchange_segment, str(exchange_segment))
            if isinstance(exchange_segment, int)
            else str(exchange_segment)
        )
        return self.dhan_to_contract.get((seg, str(security_id)))
