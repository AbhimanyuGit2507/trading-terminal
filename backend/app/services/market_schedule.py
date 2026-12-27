"""Configurable Market Hours, Trading Holidays, and Daily Auto-Ingest Schedule."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import options_close
from app.core.contracts import INDICES, is_index
from app.core.stocks import find_stock

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
_SETTINGS_KEY = "market_schedule_v1"
DEFAULT_CLOSE = "15:45"
_OLD_DEFAULT_CLOSE = "15:30"  # shipped before the exchanges extended the session

DEFAULT_HOLIDAYS: tuple[str, ...] = (
    # 2021
    "2021-01-26", "2021-03-11", "2021-03-29", "2021-04-02", "2021-04-14", "2021-04-21",
    "2021-05-13", "2021-07-21", "2021-08-19", "2021-09-10", "2021-10-15", "2021-11-04",
    "2021-11-05", "2021-11-19",
    # 2022
    "2022-01-26", "2022-03-01", "2022-03-18", "2022-04-14", "2022-04-15", "2022-05-03",
    "2022-08-09", "2022-08-15", "2022-08-31", "2022-10-05", "2022-10-24", "2022-10-26",
    "2022-11-08",
    # 2023
    "2023-01-26", "2023-03-07", "2023-03-30", "2023-04-04", "2023-04-07", "2023-04-14",
    "2023-05-01", "2023-06-29", "2023-08-15", "2023-09-19", "2023-10-02", "2023-10-24",
    "2023-11-14", "2023-11-27", "2023-12-25",
    # 2024
    "2024-01-22", "2024-01-26", "2024-03-08", "2024-03-25", "2024-03-29", "2024-04-11",
    "2024-04-17", "2024-05-01", "2024-05-20", "2024-06-17", "2024-07-17", "2024-08-15",
    "2024-10-02", "2024-11-01", "2024-11-15", "2024-11-20", "2024-12-25",
    # 2025
    "2025-02-26",
    "2025-03-14",
    "2025-03-31",
    "2025-04-10",
    "2025-04-14",
    "2025-04-18",
    "2025-05-01",
    "2025-08-15",
    "2025-08-27",
    "2025-10-02",
    "2025-10-21",
    "2025-10-22",
    "2025-11-05",
    "2025-12-25",
    # 2026
    "2026-01-15",  # announced late: Maharashtra civic elections; NSE published no files
    "2026-01-26",
    "2026-03-03",
    "2026-03-26",
    "2026-03-31",
    "2026-04-03",
    "2026-04-14",
    "2026-05-01",
    "2026-05-28",
    "2026-06-26",
    "2026-09-14",
    "2026-10-02",
    "2026-10-20",
    "2026-11-10",
    "2026-11-24",
    "2026-12-25",
    # 2027: NSE circular NSE/FAOP/78112, 22 Dec 2026
    "2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14", "2027-04-15",
    "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29",
)

# Saves made before the shipped list was stored alongside contained exactly these years.
_LEGACY_DEFAULT_YEARS = ("2025", "2026")


def _parse_hhmm(val: str, fallback: time) -> time:
    try:
        parts = val.strip().split(":")
        return time(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError):
        return fallback


@dataclass
class MarketScheduleService:
    market_open_ist: str = "09:15"
    market_close_ist: str = DEFAULT_CLOSE
    trading_weekdays: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])
    holidays: set[date] = field(
        default_factory=lambda: {date.fromisoformat(d) for d in DEFAULT_HOLIDAYS}
    )
    freeze_off_market_hours: bool = True
    auto_ingest_enabled: bool = True
    auto_ingest_time_ist: str = "17:00"
    last_auto_ingest_date: str | None = None
    last_auto_ingest_status: str | None = None

    def open_time(self) -> time:
        return _parse_hhmm(self.market_open_ist, time(9, 15))

    def close_time(self, day: date | None = None) -> time:
        """The user's own closing time, or else the exchange's for that day."""
        if self.market_close_ist == DEFAULT_CLOSE and day is not None:
            return options_close(day)
        return _parse_hhmm(self.market_close_ist, time(15, 45))

    def auto_ingest_time(self) -> time:
        return _parse_hhmm(self.auto_ingest_time_ist, time(17, 0))

    def is_trading_day(self, d: date) -> bool:
        return d.weekday() in self.trading_weekdays and d not in self.holidays

    def is_market_open_at(self, dt_ist: datetime) -> tuple[bool, str]:
        local = dt_ist.astimezone(IST) if dt_ist.tzinfo else dt_ist.replace(tzinfo=IST)
        d = local.date()
        if d.weekday() not in self.trading_weekdays:
            return False, "WEEKEND"
        if d in self.holidays:
            return False, "HOLIDAY"
        t = local.time()
        if t < self.open_time() or t > self.close_time(d):
            return False, "OFF_HOURS"
        return True, "OPEN"

    def last_session_close_at(self, dt_ist: datetime) -> datetime:
        local = dt_ist.astimezone(IST) if dt_ist.tzinfo else dt_ist.replace(tzinfo=IST)
        d = local.date()
        if self.is_trading_day(d) and local.time() >= self.open_time():
            if local.time() <= self.close_time(d):
                return local
            return datetime.combine(d, self.close_time(d), tzinfo=IST)
        cur = d - timedelta(days=1)
        for _ in range(30):
            if self.is_trading_day(cur):
                return datetime.combine(cur, self.close_time(cur), tzinfo=IST)
            cur -= timedelta(days=1)
        return datetime.combine(d, self.close_time(d), tzinfo=IST)

    def to_dict(self) -> dict[str, object]:
        now_ist = datetime.now(IST)
        is_open, reason = self.is_market_open_at(now_ist)
        return {
            "market_open_ist": self.market_open_ist,
            "market_close_ist": self.market_close_ist,
            "trading_weekdays": sorted(set(self.trading_weekdays)),
            "holidays": sorted(d.isoformat() for d in self.holidays),
            "freeze_off_market_hours": self.freeze_off_market_hours,
            "auto_ingest_enabled": self.auto_ingest_enabled,
            "auto_ingest_time_ist": self.auto_ingest_time_ist,
            "last_auto_ingest_date": self.last_auto_ingest_date,
            "last_auto_ingest_status": self.last_auto_ingest_status,
            "is_market_open_now": is_open,
            "market_status_reason": reason,
        }

    def apply_payload(self, data: dict[str, object]) -> None:
        if isinstance(data.get("market_open_ist"), str):
            _parse_hhmm(str(data["market_open_ist"]), time(9, 15))
            self.market_open_ist = str(data["market_open_ist"]).strip()[:5]
        if isinstance(data.get("market_close_ist"), str):
            _parse_hhmm(str(data["market_close_ist"]), time(15, 45))
            self.market_close_ist = str(data["market_close_ist"]).strip()[:5]
        if isinstance(data.get("trading_weekdays"), list):
            days = [int(x) for x in data["trading_weekdays"] if isinstance(x, int) and 0 <= x <= 6]
            if days:
                self.trading_weekdays = sorted(set(days))
        if isinstance(data.get("holidays"), list):
            parsed: set[date] = set()
            for item in data["holidays"]:
                try:
                    parsed.add(date.fromisoformat(str(item).strip()[:10]))
                except ValueError:
                    continue
            self.holidays = parsed
        if isinstance(data.get("freeze_off_market_hours"), bool):
            self.freeze_off_market_hours = bool(data["freeze_off_market_hours"])
        if isinstance(data.get("auto_ingest_enabled"), bool):
            self.auto_ingest_enabled = bool(data["auto_ingest_enabled"])
        if isinstance(data.get("auto_ingest_time_ist"), str):
            _parse_hhmm(str(data["auto_ingest_time_ist"]), time(17, 0))
            self.auto_ingest_time_ist = str(data["auto_ingest_time_ist"]).strip()[:5]
        if "last_auto_ingest_date" in data:
            self.last_auto_ingest_date = (
                str(data["last_auto_ingest_date"]) if data["last_auto_ingest_date"] else None
            )
        if "last_auto_ingest_status" in data:
            self.last_auto_ingest_status = (
                str(data["last_auto_ingest_status"]) if data["last_auto_ingest_status"] else None
            )

    def restore_saved(self, data: dict[str, object]) -> None:
        """Load saved settings, keeping the user's holiday edits but adding newly shipped dates."""
        self.apply_payload(data)
        if self.market_close_ist == data.get("default_close", _OLD_DEFAULT_CLOSE):
            self.market_close_ist = DEFAULT_CLOSE  # never changed by the user: follow the exchange
        if not isinstance(data.get("holidays"), list):
            return
        shipped_then = data.get("default_holidays")
        if not isinstance(shipped_then, list):
            shipped_then = [d for d in DEFAULT_HOLIDAYS if d[:4] in _LEGACY_DEFAULT_YEARS]
        removed = {str(d) for d in shipped_then} - {d.isoformat() for d in self.holidays}
        self.holidays |= {date.fromisoformat(d) for d in DEFAULT_HOLIDAYS if d not in removed}

    async def _ensure_table(self, session: AsyncSession) -> None:
        await session.execute(
            text(
                "CREATE TABLE IF NOT EXISTS system_settings ("
                "key VARCHAR(64) PRIMARY KEY, "
                "value_json TEXT NOT NULL, "
                "updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
        )

    async def load_from_db(self, session: AsyncSession) -> None:
        await self._ensure_table(session)
        row = (
            await session.execute(
                text("SELECT value_json FROM system_settings WHERE key = :k"),
                {"k": _SETTINGS_KEY},
            )
        ).fetchone()
        if row and row[0]:
            try:
                data = json.loads(row[0])
                if isinstance(data, dict):
                    self.restore_saved(data)
            except ValueError as exc:
                logger.warning("Ignoring corrupt market_schedule setting: %s", exc)
        await session.commit()

    async def save_to_db(self, session: AsyncSession) -> None:
        await self._ensure_table(session)
        payload = json.dumps({**self.to_dict(), "default_holidays": list(DEFAULT_HOLIDAYS), "default_close": DEFAULT_CLOSE})
        await session.execute(
            text(
                "INSERT INTO system_settings (key, value_json, updated_at) "
                "VALUES (:k, :v, CURRENT_TIMESTAMP) "
                "ON CONFLICT (key) DO UPDATE SET value_json = :v, updated_at = CURRENT_TIMESTAMP"
            ),
            {"k": _SETTINGS_KEY, "v": payload},
        )
        await session.commit()


_market_schedule = MarketScheduleService()


def get_market_schedule() -> MarketScheduleService:
    return _market_schedule


def resolve_effective_as_of(as_of: datetime | None) -> tuple[datetime, bool]:
    """Return `(effective_ist_datetime, is_frozen_off_hours)` for market providers."""
    if as_of is not None:
        local = as_of.astimezone(IST) if as_of.tzinfo else as_of.replace(tzinfo=IST)
        return local, False
    now_ist = datetime.now(IST)
    sched = get_market_schedule()
    if sched.freeze_off_market_hours and not sched.is_market_open_at(now_ist)[0]:
        return sched.last_session_close_at(now_ist), True
    return now_ist, False


async def until_market_closes() -> None:
    """Automatic downloads wait for this. On a small server they would slow down stop losses and prices."""
    while get_market_schedule().is_market_open_at(datetime.now(IST))[0]:
        await asyncio.sleep(60.0)


async def run_missed_days_catchup(lookback_trading_days: int = 5) -> None:
    """Catch up recent missing trading days when waking on ephemeral/free hosting."""
    from app.api.deps import get_token_manager
    from app.core.config import get_settings
    from app.providers.parquet_hist import ParquetHistoricalProvider

    sched = get_market_schedule()
    if not sched.auto_ingest_enabled:
        return
    token_mgr = get_token_manager()
    if not token_mgr.has_live_credentials():
        return

    settings = get_settings()
    hist = ParquetHistoricalProvider(settings.parquet_data_dir)
    now_ist = datetime.now(IST)
    days: list[date] = []
    cur = now_ist.date()
    while len(days) < lookback_trading_days:
        if sched.is_trading_day(cur) and (
            cur != now_ist.date() or now_ist.time() >= sched.auto_ingest_time()
        ):
            days.append(cur)
        cur -= timedelta(days=1)

    for day in days:
        missing = [
            sym for sym in recorded_symbols() if not await asyncio.to_thread(hist.has_data_for_date, sym, day)
        ]
        if missing:
            await until_market_closes()
            await run_daily_auto_ingest(day, symbols=missing)


def recorded_symbols() -> list[str]:
    """The indices, and every stock whose minute prices the user has downloaded once."""
    from app.core.config import get_settings

    folders = Path(get_settings().parquet_data_dir).glob("symbol=*/year=*/month=*/data.parquet")
    names = {path.parents[2].name.removeprefix("symbol=") for path in folders}
    return [*INDICES, *sorted(name for name in names if find_stock(name) is not None)]


async def run_daily_auto_ingest(
    target_date: date | None = None,
    *,
    force: bool = False,
    symbols: Sequence[str] | None = None,
) -> dict[str, object]:
    """Download today's (or latest trading day's) 1m bars and persist to Postgres."""
    import httpx
    from sqlalchemy.exc import SQLAlchemyError

    from app.api.deps import get_token_manager
    from app.core.config import get_settings
    from app.db.session import AsyncSessionLocal
    from app.services.historical_ingestor import DhanRollingOptionIngestor
    from app.services.parquet_persistence import save_parquet_dir_to_db

    sched = get_market_schedule()
    now_ist = datetime.now(IST)
    day = target_date or now_ist.date()
    if not force and not sched.is_trading_day(day):
        return {"ran": False, "reason": "non_trading_day", "date": day.isoformat()}

    token_mgr = get_token_manager()
    if not token_mgr.has_live_credentials():
        msg = "Skipped: DhanHQ token not connected"
        sched.last_auto_ingest_status = msg
        return {"ran": False, "reason": "no_credentials", "date": day.isoformat(), "status": msg}

    settings = get_settings()
    ingestor = DhanRollingOptionIngestor(
        client_id=str(token_mgr.client_id),
        access_token=str(token_mgr.access_token),
        parquet_dir=settings.parquet_data_dir,
    )
    total_bars = 0
    errors: list[str] = []
    for sym in symbols or recorded_symbols():
        try:
            stats = await ingestor.ingest_symbol(
                symbol=sym,
                from_date=day,
                to_date=day,
                strikes_each_side=10,
                expiry_flag="ALL",
            )
            total_bars += stats.bars_written
            if stats.bars_written == 0 and is_index(sym):  # a quiet stock may not have traded near the money
                errors.append(f"{sym}: Dhan returned no data")
            if stats.bars_written > 0:
                async with AsyncSessionLocal() as db:
                    await save_parquet_dir_to_db(db, settings.parquet_data_dir, symbol_filter=sym)
        except (httpx.HTTPError, SQLAlchemyError, OSError, ValueError, RuntimeError) as exc:
            logger.warning("Auto-ingest failed for %s on %s: %s", sym, day.isoformat(), exc)
            errors.append(f"{sym}: {exc}")

    if errors:
        # Leave last_auto_ingest_date alone so the next cycle tries again.
        sched.last_auto_ingest_status = (
            f"{'Partial' if total_bars else 'Failed'} ({total_bars} bars) · {'; '.join(errors)[:200]}"
        )
    else:
        if day == now_ist.date() or sched.last_auto_ingest_date is None:
            sched.last_auto_ingest_date = day.isoformat()
        sched.last_auto_ingest_status = f"OK ({total_bars} bars saved for {day.isoformat()})"

    try:
        async with AsyncSessionLocal() as db:
            await sched.save_to_db(db)
    except (SQLAlchemyError, OSError) as exc:
        logger.warning("Could not persist auto-ingest status: %s", exc)

    return {
        "ran": True,
        "date": day.isoformat(),
        "total_bars": total_bars,
        "status": sched.last_auto_ingest_status,
    }
