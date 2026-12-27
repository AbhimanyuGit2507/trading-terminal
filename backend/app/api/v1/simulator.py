"""Historical Simulator endpoints: available dates, time-jump, time-step & auto-expiry settlement."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_historical_provider, get_market_provider, get_token_manager
from app.core.calendar import (
    IST,
    MARKET_OPEN_IST,
    ExpiryInfo,
    expiry_settlement_datetime,
    future_contract_for,
    get_expiries,
    get_instrument_spec,
    is_trading_day,
    last_bar,
    options_close,
    to_ist,
)
from app.core.config import get_settings
from app.core.contracts import is_index
from app.db.session import AsyncSessionLocal, get_db_session
from app.providers.base import MarketDataProvider
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.providers.virtual_broker import KillSwitchEngagedError, VirtualSimulatorBroker
from app.quant.mock_chain import MockChainData, compute_chain_analytics
from app.schemas.domain import (
    AvailableDatesResponse,
    BatchOrderRequest,
    ExpiryInfoSchema,
    HistoryIngestRequest,
    HistoryIngestResponse,
    IngestJobStatusResponse,
    LegQuoteSchema,
    OptionChainRowSchema,
    OptionChainSnapshotSchema,
    OptionSide,
    OrderLegInstruction,
    SettledLegEventSchema,
    SimulatorJumpRequest,
    SimulatorStepRequest,
    SimulatorStepResponse,
    SimulatorStepSize,
    StrategyLegSchema,
    Symbol,
)
from app.services.dhan_auth import DhanTokenManager
from app.services.eod_history import load_index_closes
from app.services.historical_ingestor import DhanRollingOptionIngestor
from app.services.parquet_persistence import save_parquet_dir_to_db
from app.services.stock_days import load_share_closes

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/simulator", tags=["simulator"])

_MINUTE_STEPS: dict[SimulatorStepSize, int] = {
    "-2h": -120,
    "-1h": -60,
    "-30m": -30,
    "-15m": -15,
    "-5m": -5,
    "-1m": -1,
    "+1m": 1,
    "+5m": 5,
    "+15m": 15,
    "+30m": 30,
    "+1h": 60,
    "+2h": 120,
}


def _shift_trading_days(d: date, direction: int) -> date:
    cur = d + timedelta(days=direction)
    while not is_trading_day(cur):
        cur += timedelta(days=direction)
    return cur


def _clamp_session_bar(dt_ist: datetime) -> datetime:
    d = dt_ist.date()
    open_dt = datetime.combine(d, MARKET_OPEN_IST, tzinfo=IST)
    last_dt = last_bar(d).replace(tzinfo=IST)
    return max(open_dt, min(last_dt, dt_ist.replace(second=0, microsecond=0)))


def advance_sim_clock(current: datetime, step: SimulatorStepSize) -> datetime:
    """Advance/rewind simulator clock within the hours options traded on each day."""
    cur = to_ist(current).replace(second=0, microsecond=0)
    if step == "SOD":
        return datetime.combine(cur.date(), MARKET_OPEN_IST, tzinfo=IST)
    if step == "EOD":
        return last_bar(cur.date()).replace(tzinfo=IST)
    if step == "+1d":
        nxt_d = _shift_trading_days(cur.date(), 1)
        return _clamp_session_bar(datetime.combine(nxt_d, cur.time(), tzinfo=IST))
    if step == "-1d":
        prv_d = _shift_trading_days(cur.date(), -1)
        return _clamp_session_bar(datetime.combine(prv_d, cur.time(), tzinfo=IST))

    mins = _MINUTE_STEPS[step]
    nxt = cur + timedelta(minutes=mins)
    open_dt = datetime.combine(cur.date(), MARKET_OPEN_IST, tzinfo=IST)
    settle_dt = datetime.combine(cur.date(), options_close(cur.date()), tzinfo=IST)

    if nxt >= settle_dt:
        overflow = nxt - settle_dt
        next_day = _shift_trading_days(cur.date(), 1)
        return _clamp_session_bar(datetime.combine(next_day, MARKET_OPEN_IST, tzinfo=IST) + overflow)
    if nxt < open_dt:
        underflow = open_dt - nxt
        prev_day = _shift_trading_days(cur.date(), -1)
        return _clamp_session_bar(
            datetime.combine(prev_day, options_close(prev_day), tzinfo=IST) - underflow
        )
    return nxt


def _snap_to_available_date(
    target_dt: datetime,
    available_dates: list[date],
    direction: int,
) -> tuple[datetime, bool]:
    """Snap target_dt onto available Parquet dates when stepping across missing dates."""
    if not available_dates:
        return target_dt, False

    d = target_dt.date()
    if d in available_dates:
        return target_dt, False

    if direction >= 0:
        for avail in available_dates:
            if avail > d:
                return datetime.combine(avail, MARKET_OPEN_IST, tzinfo=IST), False
        # Past end of available Parquet data -> clamp to final bar of last available day
        return last_bar(available_dates[-1]).replace(tzinfo=IST), True
    else:
        for avail in reversed(available_dates):
            if avail < d:
                return last_bar(avail).replace(tzinfo=IST), False
        return datetime.combine(available_dates[0], MARKET_OPEN_IST, tzinfo=IST), True


class NoHistoryProvider:
    """Stand-in when a replay date has no stored history: an empty chain, never today's prices."""

    async def get_option_chain(
        self, symbol: str, expiry: date | None = None, as_of: datetime | None = None
    ) -> tuple[MockChainData, list[ExpiryInfo]]:
        now_ist = to_ist(as_of) if as_of is not None else datetime.now(IST)
        expiries = get_expiries(symbol, now_ist)
        chosen = expiry or expiries[0].expiry_date
        spec = get_instrument_spec(symbol, chosen)
        chain = MockChainData(
            symbol=symbol,
            exchange=spec.exchange,
            expiry=chosen,
            as_of=now_ist,
            spot=0.0,
            futures_price=0.0,
            forward_price=0.0,
            india_vix=0.0,
            atm_strike=0.0,
            lot_size=spec.lot_size,
            strike_step=spec.strike_step,
            futures_contract_id=future_contract_for(symbol, chosen),
            rows=[],
        )
        return chain, expiries

    async def get_contract_quotes(
        self, contract_ids: list[str], as_of: datetime | None = None
    ) -> dict[str, LegQuoteSchema]:
        return {}


def _replay_fallback(provider: MarketDataProvider) -> MarketDataProvider:
    """The live Dhan provider ignores `as_of`, so it must never answer for a past date."""
    if isinstance(provider, DhanLiveMarketProvider):
        return provider.mock_fallback or NoHistoryProvider()  # type: ignore[return-value]
    return provider


def _expiry_close(hist_provider: ParquetHistoricalProvider, symbol: str, day: date) -> float:
    """The price an expiry settles at: recorded minutes first, then NSE's daily close."""
    close = hist_provider.index_close(symbol, day)
    if close is None and symbol == "NIFTY":
        close = next((spot for d, spot, _ in load_index_closes(hist_provider.parquet_dir) if d == day), None)
    if close is None and not is_index(symbol):
        close = load_share_closes(hist_provider.parquet_dir, {symbol}).get((symbol, day))
    return float(close or 0.0)


async def _settle_expired_legs(
    session: AsyncSession,
    symbol: Symbol,
    new_ist: datetime,
    open_legs: list[StrategyLegSchema],
    hist_provider: ParquetHistoricalProvider,
    mock_provider: MarketDataProvider,
    dry_run: bool = False,
) -> tuple[list[SettledLegEventSchema], Decimal]:
    """Settle every open leg whose 15:30 IST expiry is at or before the new simulator time.

    Repeating the same request returns the same events: the order log is written once, but the
    caller always learns which legs are settled.
    """
    broker = VirtualSimulatorBroker(market_provider=mock_provider)
    settled_events: list[SettledLegEventSchema] = []
    total_delta = Decimal("0.00")
    spot_cache: dict[tuple[str, date], float] = {}

    for leg in open_legs:
        settle_dt = expiry_settlement_datetime(leg.expiry)
        if leg.status != "OPEN" or settle_dt > new_ist:
            continue
        key = (leg.symbol, leg.expiry)
        if key not in spot_cache:
            spot_cache[key] = await asyncio.to_thread(_expiry_close, hist_provider, leg.symbol, leg.expiry)
        settle_spot = spot_cache[key]
        if settle_spot <= 0.0:
            continue  # no closing level is stored for that day: the leg stays open, not guessed
        if leg.option_type == "CE":
            settle_px = max(settle_spot - float(leg.strike or settle_spot), 0.0)
        elif leg.option_type == "PE":
            settle_px = max(float(leg.strike or settle_spot) - settle_spot, 0.0)
        else:
            settle_px = settle_spot
        settle_px = round(settle_px, 2)

        qty = leg.lots * leg.lot_size
        sign = 1 if leg.side == "BUY" else -1
        leg_delta = Decimal(f"{sign * (settle_px - leg.entry_price) * qty:.2f}")
        order_id: uuid.UUID | None = None
        if not dry_run:
            closing_side: OptionSide = "SELL" if leg.side == "BUY" else "BUY"
            idem_key = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"sim-settle:{symbol}:{leg.leg_id}:{leg.contract_id}:{leg.side}:{leg.lots}:"
                f"{leg.entry_price}",
            )
            try:
                exec_res = await broker.execute_orders(
                    session=session,
                    req=BatchOrderRequest(
                        idempotency_key=idem_key,
                        trading_mode="SIMULATOR",
                        action="SETTLED_AT_EXPIRY",
                        slice_if_frozen=False,
                        as_of=settle_dt,
                        legs=[
                            OrderLegInstruction(
                                leg_id=leg.leg_id,
                                contract_id=leg.contract_id,
                                side=closing_side,
                                lots=leg.lots,
                                lot_size=leg.lot_size,
                                limit_price=Decimal(f"{settle_px:.2f}"),
                                entry_price=Decimal(f"{leg.entry_price:.2f}"),
                            )
                        ],
                    ),
                    idempotency_key=idem_key,
                )
                order_id = exec_res.fills[0].order_id if exec_res.fills else None
            except KillSwitchEngagedError:
                pass  # expiry happens regardless; only the order log entry is skipped
        total_delta += leg_delta
        settled_events.append(
            SettledLegEventSchema(
                leg_id=leg.leg_id,
                contract_id=leg.contract_id,
                symbol=leg.symbol,
                expiry=leg.expiry,
                strike=leg.strike,
                option_type=leg.option_type,
                side=leg.side,
                lots_settled=leg.lots,
                lot_size=leg.lot_size,
                entry_price=leg.entry_price,
                settlement_price=settle_px,
                realized_pnl=float(leg_delta),
                settled_at=settle_dt,
                order_id=order_id,
            )
        )

    return settled_events, total_delta.quantize(Decimal("0.01"))


async def _load_snapshot_and_quotes(
    symbol: Symbol,
    target_ist: datetime,
    chain_expiry: date | None,
    active_contracts: list[str],
    hist_provider: ParquetHistoricalProvider,
    mock_provider: MarketDataProvider,
) -> tuple[OptionChainSnapshotSchema, dict, str]:
    use_parquet = await asyncio.to_thread(hist_provider.has_data_for_date, symbol, target_ist.date())
    fallback = _replay_fallback(mock_provider)
    active_provider: MarketDataProvider = hist_provider if use_parquet else fallback
    try:
        chain, expiries = await active_provider.get_option_chain(
            symbol, expiry=chain_expiry, as_of=target_ist
        )
    except (FileNotFoundError, ValueError):
        active_provider = fallback
        chain, expiries = await fallback.get_option_chain(
            symbol, expiry=chain_expiry, as_of=target_ist
        )
    if active_provider is hist_provider:
        data_source = "parquet"
    else:
        data_source = "mock_fallback" if chain.rows else "none"

    if active_contracts:
        if isinstance(active_provider, ParquetHistoricalProvider):
            leg_quotes = await active_provider.get_contract_quotes(
                active_contracts, as_of=target_ist, preloaded_chain=chain
            )
        else:
            leg_quotes = await active_provider.get_contract_quotes(
                active_contracts, as_of=target_ist
            )
    else:
        leg_quotes = {}

    summary = compute_chain_analytics(
        rows=chain.rows,
        spot=chain.spot,
        futures_price=chain.futures_price,
        forward_price=chain.forward_price,
        atm_strike=chain.atm_strike,
        day_open=getattr(chain, "day_open", chain.spot),
    )

    snap = OptionChainSnapshotSchema(
        symbol=symbol,
        exchange=chain.exchange,  # type: ignore[arg-type]
        expiry=chain.expiry,
        as_of=chain.as_of,
        spot=chain.spot,
        futures_price=chain.futures_price,
        forward_price=chain.forward_price,
        india_vix=chain.india_vix,
        atm_strike=chain.atm_strike,
        lot_size=chain.lot_size,
        strike_step=chain.strike_step,
        futures_contract_id=chain.futures_contract_id,
        day_open=summary.day_open,
        spot_change=summary.spot_change,
        spot_change_pct=summary.spot_change_pct,
        atm_strike_fut=summary.atm_strike_fut,
        atm_strike_synth=summary.atm_strike_synth,
        atm_iv=summary.atm_iv,
        straddle_premium=summary.straddle_premium,
        pcr=summary.pcr,
        total_call_oi=summary.total_call_oi,
        total_put_oi=summary.total_put_oi,
        total_call_oi_change=summary.total_call_oi_change,
        total_put_oi_change=summary.total_put_oi_change,
        max_pain=summary.max_pain,
        expiries=[
            ExpiryInfoSchema(
                expiry_date=e.expiry_date,
                label=e.label,
                is_weekly=e.is_weekly,
                is_monthly=e.is_monthly,
                dte=e.dte,
                lot_size=e.lot_size,
            )
            for e in expiries
        ],
        rows=[OptionChainRowSchema.model_validate(r, from_attributes=True) for r in chain.rows],
    )
    return snap, leg_quotes, data_source


@router.get("/available-dates", response_model=AvailableDatesResponse)
async def get_available_dates(
    symbol: Symbol = "NIFTY",
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
) -> AvailableDatesResponse:
    dates = await asyncio.to_thread(hist_provider.get_available_dates, symbol)
    if not dates:
        return AvailableDatesResponse(
            symbol=symbol,
            dates=[],
            expiry_dates=[],
            min_date=None,
            max_date=None,
            data_source="none",
        )

    expiry_dates: list[date] = []
    for d in dates:
        exps = get_expiries(symbol, datetime.combine(d, MARKET_OPEN_IST, tzinfo=IST), count=1)
        if exps and exps[0].expiry_date == d:
            expiry_dates.append(d)

    return AvailableDatesResponse(
        symbol=symbol,
        dates=dates,
        expiry_dates=expiry_dates,
        min_date=dates[0],
        max_date=dates[-1],
        data_source="parquet",
    )


@router.post("/jump", response_model=SimulatorStepResponse)
async def jump_simulator(
    req: SimulatorJumpRequest,
    session: AsyncSession = Depends(get_db_session),
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
    mock_provider: MarketDataProvider = Depends(get_market_provider),
) -> SimulatorStepResponse:
    req_ist = _clamp_session_bar(to_ist(req.target_dt))
    req_date = req_ist.date()
    avail_dates = await asyncio.to_thread(hist_provider.get_available_dates, req.symbol)
    today_ist = datetime.now(IST).date()

    requires_download = (
        not avail_dates
        or req_date < avail_dates[0]
        or (req_date > avail_dates[-1] and is_trading_day(req_date) and req_date <= today_ist)
    )

    end_of_data = False
    target_ist = req_ist
    if avail_dates:
        target_ist, end_of_data = _snap_to_available_date(req_ist, avail_dates, direction=1)

    try:
        snap, leg_quotes, data_source = await _load_snapshot_and_quotes(
            symbol=req.symbol,
            target_ist=target_ist,
            chain_expiry=req.chain_expiry,
            active_contracts=req.active_contracts,
            hist_provider=hist_provider,
            mock_provider=mock_provider,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    settled_legs, realized_delta = await _settle_expired_legs(
        session=session,
        symbol=req.symbol,
        new_ist=target_ist,
        open_legs=req.open_legs,
        hist_provider=hist_provider,
        mock_provider=_replay_fallback(mock_provider),
    )

    return SimulatorStepResponse(
        symbol=req.symbol,
        previous_as_of=target_ist,
        new_as_of=target_ist,
        data_source=data_source,  # type: ignore[arg-type]
        end_of_data=end_of_data,
        requires_download=requires_download,
        requested_date=req_date if requires_download else None,
        min_available_date=avail_dates[0] if avail_dates else None,
        max_available_date=avail_dates[-1] if avail_dates else None,
        chain=snap,
        leg_quotes=leg_quotes,
        settled_legs=settled_legs,
        realized_pnl_delta=realized_delta,
    )


@router.post("/step", response_model=SimulatorStepResponse)
async def step_simulator(
    req: SimulatorStepRequest,
    session: AsyncSession = Depends(get_db_session),
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
    mock_provider: MarketDataProvider = Depends(get_market_provider),
) -> SimulatorStepResponse:
    prev_ist = to_ist(req.current_as_of).replace(second=0, microsecond=0)
    raw_new_ist = advance_sim_clock(prev_ist, req.step)
    direction = -1 if req.step.startswith("-") else 1

    avail_dates = await asyncio.to_thread(hist_provider.get_available_dates, req.symbol)
    today_ist = datetime.now(IST).date()
    end_of_data = False
    new_ist = raw_new_ist
    requires_download = False
    if not avail_dates:
        requires_download = True
    else:
        new_ist, end_of_data = _snap_to_available_date(raw_new_ist, avail_dates, direction=direction)
        raw_d = raw_new_ist.date()
        if (direction < 0 and raw_d < avail_dates[0]) or (
            direction > 0 and raw_d > avail_dates[-1] and is_trading_day(raw_d) and raw_d <= today_ist
        ):
            requires_download = True

    try:
        snap, leg_quotes, data_source = await _load_snapshot_and_quotes(
            symbol=req.symbol,
            target_ist=new_ist,
            chain_expiry=req.chain_expiry,
            active_contracts=req.active_contracts,
            hist_provider=hist_provider,
            mock_provider=mock_provider,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Check expiry settlement against raw_new_ist so crossing 15:30 IST on the final available day still settles!
    settle_check_dt = raw_new_ist if end_of_data and direction > 0 else new_ist
    settled_legs, realized_delta = await _settle_expired_legs(
        session=session,
        symbol=req.symbol,
        new_ist=settle_check_dt,
        open_legs=req.open_legs,
        hist_provider=hist_provider,
        mock_provider=_replay_fallback(mock_provider),
        dry_run=req.dry_run,
    )

    return SimulatorStepResponse(
        symbol=req.symbol,
        previous_as_of=prev_ist,
        new_as_of=new_ist,
        data_source=data_source,  # type: ignore[arg-type]
        end_of_data=end_of_data,
        requires_download=requires_download,
        requested_date=raw_new_ist.date() if requires_download else None,
        min_available_date=avail_dates[0] if avail_dates else None,
        max_available_date=avail_dates[-1] if avail_dates else None,
        chain=snap,
        leg_quotes=leg_quotes,
        settled_legs=settled_legs,
        realized_pnl_delta=realized_delta,
    )


_ingest_job: dict[str, object] = {
    "job_id": None,
    "status": "idle",
    "symbol": "NIFTY",
    "expiry_flag": "WEEK",
    "from_date": None,
    "to_date": None,
    "windows_done": 0,
    "windows_total": 0,
    "current_window": None,
    "bars_written": 0,
    "files_written": 0,
    "skipped_windows": 0,
    "error": None,
    "task": None,
}


async def _persist_symbol_partitions(symbol: str, parquet_dir: str) -> None:
    try:
        async with AsyncSessionLocal() as db:
            await save_parquet_dir_to_db(db, parquet_dir, symbol_filter=symbol)
    except (OSError, SQLAlchemyError) as exc:
        logger.warning("Failed to persist Parquet partitions for %s: %s", symbol, exc)


@router.post("/ingest", response_model=HistoryIngestResponse)
async def ingest_dhan_history(
    req: HistoryIngestRequest,
    token_manager: DhanTokenManager = Depends(get_token_manager),
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
) -> HistoryIngestResponse:
    """Download real historical expired option bars from DhanHQ /charts/rollingoption into Parquet."""
    if not token_manager.has_live_credentials():
        raise HTTPException(
            status_code=400,
            detail="Connect a valid DhanHQ API token first to ingest historical expired option data.",
        )

    settings = get_settings()
    ingestor = DhanRollingOptionIngestor(
        client_id=str(token_manager.client_id),
        access_token=str(token_manager.access_token),
        parquet_dir=settings.parquet_data_dir,
    )
    try:
        stats = await ingestor.ingest_symbol(
            symbol=req.symbol,
            from_date=req.from_date,
            to_date=req.to_date,
            strikes_each_side=10,
            expiry_flag=req.expiry_flag,
        )
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"DhanHQ historical ingestion failed: {exc}",
        ) from exc

    if stats.bars_written > 0:
        await _persist_symbol_partitions(req.symbol, settings.parquet_data_dir)

    return HistoryIngestResponse(
        symbol=req.symbol,
        bars_written=stats.bars_written,
        files_written=stats.files_written,
        iv_backfilled=stats.iv_backfilled,
        requests_made=stats.requests_made,
        skipped_windows=stats.skipped_windows,
        available_dates=await asyncio.to_thread(hist_provider.get_available_dates, req.symbol),
    )


async def _snapshot_ingest_status(hist_provider: ParquetHistoricalProvider) -> IngestJobStatusResponse:
    sym: Symbol = _ingest_job["symbol"]  # type: ignore[assignment]
    return IngestJobStatusResponse(
        job_id=_ingest_job["job_id"],  # type: ignore[arg-type]
        status=_ingest_job["status"],  # type: ignore[arg-type]
        symbol=sym,
        expiry_flag=_ingest_job["expiry_flag"],  # type: ignore[arg-type]
        from_date=_ingest_job["from_date"],  # type: ignore[arg-type]
        to_date=_ingest_job["to_date"],  # type: ignore[arg-type]
        windows_done=int(_ingest_job["windows_done"]),  # type: ignore[arg-type]
        windows_total=int(_ingest_job["windows_total"]),  # type: ignore[arg-type]
        current_window=_ingest_job["current_window"],  # type: ignore[arg-type]
        bars_written=int(_ingest_job["bars_written"]),  # type: ignore[arg-type]
        files_written=int(_ingest_job["files_written"]),  # type: ignore[arg-type]
        skipped_windows=int(_ingest_job["skipped_windows"]),  # type: ignore[arg-type]
        error=_ingest_job["error"],  # type: ignore[arg-type]
        available_dates=await asyncio.to_thread(hist_provider.get_available_dates, sym),
    )


@router.post("/ingest/start", response_model=IngestJobStatusResponse)
async def start_ingest_job(
    req: HistoryIngestRequest,
    token_manager: DhanTokenManager = Depends(get_token_manager),
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
) -> IngestJobStatusResponse:
    """Start a background multi-month/multi-year historical ingestion job (non-blocking)."""
    if not token_manager.has_live_credentials():
        raise HTTPException(
            status_code=400,
            detail="Connect a valid DhanHQ API token first to ingest historical expired option data.",
        )

    existing_task = _ingest_job.get("task")
    if isinstance(existing_task, asyncio.Task) and not existing_task.done():
        raise HTTPException(
            status_code=409,
            detail="An ingestion job is already running. Wait or cancel it first.",
        )

    settings = get_settings()
    job_id = uuid.uuid4().hex[:12]
    _ingest_job.update(
        {
            "job_id": job_id,
            "status": "running",
            "symbol": req.symbol,
            "expiry_flag": req.expiry_flag,
            "from_date": req.from_date,
            "to_date": req.to_date,
            "windows_done": 0,
            "windows_total": 0,
            "current_window": "Initializing…",
            "bars_written": 0,
            "files_written": 0,
            "skipped_windows": 0,
            "error": None,
        }
    )

    ingestor = DhanRollingOptionIngestor(
        client_id=str(token_manager.client_id),
        access_token=str(token_manager.access_token),
        parquet_dir=settings.parquet_data_dir,
    )

    async def _on_progress(
        done: int,
        total: int,
        label: str,
        bars: int,
        files: int,
        skipped: int,
    ) -> None:
        _ingest_job["windows_done"] = done
        _ingest_job["windows_total"] = total
        _ingest_job["current_window"] = label
        _ingest_job["bars_written"] = bars
        _ingest_job["files_written"] = files
        _ingest_job["skipped_windows"] = skipped
        if bars > 0:  # a restart then costs at most the part in progress
            await _persist_symbol_partitions(req.symbol, settings.parquet_data_dir)

    async def _runner() -> None:
        try:
            stats = await ingestor.ingest_symbol(
                symbol=req.symbol,
                from_date=req.from_date,
                to_date=req.to_date,
                strikes_each_side=10,
                expiry_flag=req.expiry_flag,
                on_progress=_on_progress,
            )
            if stats.bars_written > 0:
                await _persist_symbol_partitions(req.symbol, settings.parquet_data_dir)
            _ingest_job["bars_written"] = stats.bars_written
            _ingest_job["files_written"] = stats.files_written
            _ingest_job["skipped_windows"] = stats.skipped_windows
            _ingest_job["status"] = "completed"
            _ingest_job["current_window"] = "Completed"
        except asyncio.CancelledError:
            await _persist_symbol_partitions(req.symbol, settings.parquet_data_dir)
            _ingest_job["status"] = "cancelled"
            _ingest_job["current_window"] = "Cancelled"
            raise
        except (httpx.HTTPError, RuntimeError, ValueError, OSError) as exc:
            _ingest_job["status"] = "failed"
            _ingest_job["error"] = str(exc)
            await _persist_symbol_partitions(req.symbol, settings.parquet_data_dir)

    _ingest_job["task"] = asyncio.create_task(_runner())
    return await _snapshot_ingest_status(hist_provider)


@router.get("/ingest/status", response_model=IngestJobStatusResponse)
async def get_ingest_job_status(
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
) -> IngestJobStatusResponse:
    """Return live progress of the active or most recent background historical ingestion job."""
    return await _snapshot_ingest_status(hist_provider)


async def stop_ingest_job() -> None:
    """Stop a running download and save what it has."""
    task = _ingest_job.get("task")
    if isinstance(task, asyncio.Task) and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@router.post("/ingest/cancel", response_model=IngestJobStatusResponse)
async def cancel_ingest_job(
    hist_provider: ParquetHistoricalProvider = Depends(get_historical_provider),
) -> IngestJobStatusResponse:
    """Cancel an in-progress historical ingestion job, preserving already-written Parquet partitions."""
    await stop_ingest_job()
    return await _snapshot_ingest_status(hist_provider)
