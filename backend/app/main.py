"""FastAPI application entrypoint mounting all v1 REST, Broker, Risk, System, & WS routes."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import (
    get_account_hub,
    get_candles,
    get_dhan_broker,
    get_eod_history,
    get_intraday_desk,
    get_market_provider,
    get_notifier,
    get_paper_engine,
    get_ready_plans,
    get_risk_guard,
    get_scrip_master,
    get_stock_data,
    get_strategy_guards,
    get_strategy_runner,
    get_token_manager,
    get_watcher,
)
from app.api.v1 import (
    accounts,
    alerts,
    analytics,
    automation,
    backtest,
    broker,
    candles,
    charts,
    dhan_login,
    guards,
    intraday,
    journal,
    market,
    orders,
    risk,
    screener,
    simulator,
    stocks,
    strategies,
    strategy_rules,
    system,
)
from app.api.ws import router as ws_router
from app.core.bad_input import BAD_INPUT, is_bad_input
from app.core.calendar import UnknownSymbolError, shift_to_previous_trading_day
from app.core.config import get_settings
from app.core.logging_config import configure_logging
from app.core.security import (
    auth_rate_limiter,
    get_client_ip,
    is_auth_required,
    redact_secrets,
    verify_terminal_key,
)
from app.db.session import AsyncSessionLocal, engine, get_db_session
from app.providers.dhan_broker import DhanExecutionProvider
from app.schemas.domain import KillSwitchTriggerResponse
from app.services.dhan_auth import DhanTokenManager
from app.services.eod_history import load_index_closes
from app.services.market_schedule import (
    IST,
    get_market_schedule,
    run_daily_auto_ingest,
    run_missed_days_catchup,
)
from app.services.parquet_persistence import (
    remove_estimated_prices,
    restore_parquet_from_db,
    save_parquet_dir_to_db,
)
from app.services.recent_nifty_sync import ensure_recent_nifty_parquet
from app.services.risk_guard import NOT_LOADED, RiskGuardService, is_market_hours_ist
from app.services.stay_connected import stay_connected_loop

configure_logging()
logger = logging.getLogger(__name__)
access_logger = logging.getLogger("app.access")
settings = get_settings()


async def _mtm_circuit_breaker_loop() -> None:
    await _watch_losses(get_risk_guard(), get_dhan_broker(), get_token_manager())


async def _watch_losses(
    risk_guard: RiskGuardService, dhan_broker: DhanExecutionProvider, tokens: DhanTokenManager
) -> None:
    """Enforce the daily loss limit on one real account, whatever mode the screen is in.

    Runs every second with positions open and every five without. Also settles the status of
    live orders Dhan had not finished, and retries an emergency exit that did not get flat.
    """
    failures = 0
    next_reconcile = 0.0
    next_arm_check = 0.0
    delay = 1.0
    while True:
        await asyncio.sleep(delay)
        delay = 5.0
        try:
            if not is_market_hours_ist():
                risk_guard.breaker_error = None
                continue
            now = time.monotonic()
            if now >= next_arm_check:
                next_arm_check = now + 30.0
                try:
                    async with asyncio.timeout(5.0), AsyncSessionLocal() as session:
                        await risk_guard.refresh_live_armed(session)
                except Exception as exc:  # noqa: BLE001
                    # The loss limit needs only Dhan. Keep the last known answer and carry on.
                    logger.error("Order history unavailable: %s", redact_secrets(str(exc)))
            sandbox = risk_guard.active_execution_mode == "DHAN_SANDBOX"
            if not (risk_guard.live_armed or sandbox or risk_guard.real_exit_unfinished):
                continue
            if not tokens.client_id or not tokens.access_token or tokens.token_expired:
                if risk_guard.live_armed:
                    risk_guard.breaker_error = (
                        "Loss limit is NOT being watched: the Dhan token is missing or expired."
                    )
                continue
            if risk_guard.real_exit_unfinished or (
                sandbox and risk_guard.exit_incomplete and risk_guard.daily_kill_switch_active
            ):
                async with AsyncSessionLocal() as session:
                    await risk_guard.retry_incomplete_exit(session)
                continue

            env = "LIVE" if risk_guard.live_armed else "SANDBOX"
            positions = await dhan_broker.fetch_positions(env)
            net_mtm = sum(p.realized_profit + p.unrealized_profit for p in positions)
            delay = 1.0 if any(p.net_qty for p in positions) else 5.0
            failures = 0
            risk_guard.breaker_error = None
            risk_guard.note_open_after_kill(any(p.net_qty for p in positions), env)
            async with AsyncSessionLocal() as session:
                await risk_guard.evaluate_mtm_and_enforce(session, net_mtm, env=env)
            if now >= next_reconcile:
                next_reconcile = now + 10.0
                try:
                    async with AsyncSessionLocal() as session:
                        if await dhan_broker.has_unsettled_orders(session, env):
                            await dhan_broker.reconcile_orders(session, env)
                except Exception as exc:  # noqa: BLE001
                    logger.error("Could not update order history: %s", redact_secrets(str(exc)))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - whatever goes wrong, this loop must never stop
            failures += 1
            delay = 2.0
            if failures >= 5:
                risk_guard.breaker_error = (
                    f"Loss limit is NOT being watched: Dhan checks keep failing ({redact_secrets(str(exc))[:160]})."
                )
                if failures % 30 == 5:
                    logger.error("MTM breaker cannot read positions: %s", redact_secrets(str(exc)))


async def _daily_auto_ingest_loop() -> None:
    """Auto-download daily 1m historical bars after market close (default 17:00 IST)."""
    while True:
        await asyncio.sleep(60.0)
        try:
            sched = get_market_schedule()
            if not sched.auto_ingest_enabled:
                continue
            now_ist = datetime.now(IST)
            today = now_ist.date()
            if not sched.is_trading_day(today):
                continue
            if now_ist.time() < sched.auto_ingest_time():
                continue
            if sched.last_auto_ingest_date == today.isoformat():
                continue
            await run_daily_auto_ingest(today)
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, SQLAlchemyError, OSError, ValueError, RuntimeError) as exc:  # pragma: no cover - defensive loop guard
            logger.warning("Daily auto-ingest check failed: %s", exc)


async def _watch_loop() -> None:
    """Fills, loss warnings, price alerts and the day's summary. Never sends orders."""
    watcher = get_watcher()
    while True:
        await asyncio.sleep(15.0)
        try:
            await watcher.tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.error("Watcher failed: %s", redact_secrets(str(exc)))


def _tell_kill_switch(result: KillSwitchTriggerResponse) -> None:
    get_account_hub().main_stopped(result)
    get_intraday_desk().trading_stopped()
    if result.flat:
        get_intraday_desk().kill_switch_done()
    ending = "Everything is closed." if result.flat else " ".join(result.errors) or "Check the Dhan app now."
    # An exit that has to be retried reports again only when its outcome changes.
    get_notifier().notify(
        "RISK",
        f"🛑 Kill switch is on: {result.reason}. {ending}",
        key=f"kill:{result.triggered_at:%Y%m%d%H%M%S%f}:{result.flat}",
    )


async def _paper_trading_loop() -> None:
    """Once a minute: value open paper trades, and decide near the close. Never sends orders."""
    engine_ = get_paper_engine()
    while True:
        await asyncio.sleep(60.0)
        try:
            await engine_.tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.error("Paper trading check failed: %s", redact_secrets(str(exc)))


async def _strategy_loop() -> None:
    """Saved strategies on paper, during market hours. Never sends orders."""
    runner = get_strategy_runner()
    while True:
        await asyncio.sleep(20.0)
        try:
            await runner.tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.error("Paper strategies check failed: %s", redact_secrets(str(exc)))


async def _timed_exit_loop() -> None:
    """Closes Intraday trades at the time or price the user set, only where they switched that on."""
    desk = get_intraday_desk()
    while True:
        await desk.pause()
        try:
            await desk.look_round()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.error("Timed exits failed: %s", redact_secrets(str(exc)))


async def _ready_loop() -> None:
    """What the big buttons would do, worked out every second; the prices are kept to learn from."""
    ready = get_ready_plans()
    while True:
        await asyncio.sleep(1.0)
        try:
            await ready.tick()
        except asyncio.CancelledError:
            await ready.close()
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.warning("The buttons could not be prepared: %s", redact_secrets(str(exc)))
            await asyncio.sleep(10.0)


async def _guard_loop() -> None:
    """Stop losses and targets of saved strategies, in the mode the user chose for each."""
    watch = get_strategy_guards()
    while True:
        await watch.pause()
        try:
            await watch.look_round()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.error("Strategy levels could not be checked: %s", redact_secrets(str(exc)))


async def _nse_daily_prices_loop() -> None:
    """Keep NSE's daily closing prices current, once the user has downloaded them."""
    history = get_eod_history()
    while True:
        try:
            stored = await asyncio.to_thread(load_index_closes, history.parquet_dir)
            now = datetime.now(IST)
            # NSE publishes the day's files in the evening.
            newest = now.date() if now.hour >= 18 else now.date() - timedelta(days=1)
            newest = shift_to_previous_trading_day(newest)
            if stored and stored[-1][0] < newest and history.start(stored[-1][0], newest):
                await history.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.warning("NSE daily price check failed: %s", exc)
        await asyncio.sleep(1200.0)


async def _second_candles_loop() -> None:
    """Save the 5-second candles of each finished minute."""
    while True:
        try:
            await get_candles().save()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - this loop must keep running
            logger.warning("5-second candles were not saved: %s", redact_secrets(str(exc)))
        await asyncio.sleep(60.0)


async def _stock_data_loop() -> None:
    """Dhan's list of stock contracts, NSE's ban list and NSE's daily stock figures."""
    data, scrip = get_stock_data(), get_scrip_master()
    restored = False
    while True:
        failed = False
        for step in (
            data.restore if not restored else None,
            scrip.ensure_loaded,
            lambda: data.refresh_rules(datetime.now(IST)),
            lambda: data.keep_current(datetime.now(IST)),
        ):
            if step is None:
                continue
            try:
                await step()
                restored = restored or step == data.restore
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - this loop must keep running, and one source is not the other
                failed = True
                logger.warning("Stock data check failed: %s", redact_secrets(str(exc)) or type(exc).__name__)
        await asyncio.sleep(60.0 if not restored or scrip.loaded_at is None else 300.0 if failed else 1200.0)


async def _load_state() -> bool:
    """The Dhan login, the user's limits and the market hours."""
    try:
        async with asyncio.timeout(30.0), AsyncSessionLocal() as session:
            await get_token_manager().load_on_startup(session)
            if not get_risk_guard().loaded:
                await get_risk_guard().load_or_init(session)
            await get_market_schedule().load_from_db(session)
    except (OSError, SQLAlchemyError) as exc:
        logger.warning("The saved state could not be read: %s", exc.__class__.__name__)
        return False
    return True


async def _load_state_later() -> None:
    """Without the saved state there is no loss limit, so a failed start must not stay that way."""
    guard = get_risk_guard()
    whole = False
    while not whole:
        await asyncio.sleep(5.0)
        whole = await _load_state()
        if guard.loaded:  # what the user pressed meanwhile was kept
            if guard.kill_switch_reason == NOT_LOADED:
                guard.daily_kill_switch_active, guard.kill_switch_reason = False, None
            guard.breaker_error = None
    await get_token_manager().announce()


@asynccontextmanager
async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
    token_mgr = get_token_manager()
    market_provider = get_market_provider()
    risk_guard = get_risk_guard()
    monitor_task: asyncio.Task[None] | None = None
    auto_ingest_task: asyncio.Task[None] | None = None
    automation_tasks: list[asyncio.Task[None]] = []

    if get_db_session not in app_instance.dependency_overrides:
        from pathlib import Path

        Path(settings.parquet_data_dir).mkdir(parents=True, exist_ok=True)
        Path(settings.scrip_master_cache_path).parent.mkdir(parents=True, exist_ok=True)
        if not await _load_state() and settings.environment == "production":
            if not risk_guard.loaded:
                risk_guard.daily_kill_switch_active = True
                risk_guard.kill_switch_reason = NOT_LOADED
                risk_guard.breaker_error = f"Loss limit is NOT being watched: {NOT_LOADED}"
            automation_tasks.append(asyncio.create_task(_load_state_later()))
        await get_account_hub().load()
        get_account_hub().start(_watch_losses)
        risk_guard.on_kill = _tell_kill_switch
        monitor_task = asyncio.create_task(_mtm_circuit_breaker_loop())
        auto_ingest_task = asyncio.create_task(_daily_auto_ingest_loop())
        automation_tasks += [
            asyncio.create_task(_paper_trading_loop()),
            asyncio.create_task(_strategy_loop()),
            asyncio.create_task(_timed_exit_loop()),
            asyncio.create_task(_guard_loop()),
            asyncio.create_task(_ready_loop()),
            asyncio.create_task(get_notifier().run()),
            asyncio.create_task(_watch_loop()),
            asyncio.create_task(stay_connected_loop(get_token_manager(), get_account_hub(), get_notifier())),
            asyncio.create_task(_nse_daily_prices_loop()),
            asyncio.create_task(_second_candles_loop()),
        ]

        # After the loss limit and the exits have started: with years of prices this takes a while.
        with contextlib.suppress(OSError, SQLAlchemyError):
            async with AsyncSessionLocal() as session:
                await restore_parquet_from_db(session, settings.parquet_data_dir)

        # Only now: what is stored must be back before anything looks for missing days.
        automation_tasks.append(asyncio.create_task(_stock_data_loop()))

        async def _startup_sync_and_catchup() -> None:
            # Readers skip calculated prices anyway, so clearing them must not hold up the first page.
            with contextlib.suppress(OSError, SQLAlchemyError):
                async with AsyncSessionLocal() as db:
                    await remove_estimated_prices(db, settings.parquet_data_dir)
            written = await ensure_recent_nifty_parquet(
                parquet_dir=settings.parquet_data_dir,
                client_id=str(token_mgr.client_id or ""),
                access_token=str(token_mgr.access_token or ""),
                only_if_older_than_days=3,  # the catch-up below fills smaller gaps
            )
            if written > 0:
                with contextlib.suppress(OSError, SQLAlchemyError):
                    async with AsyncSessionLocal() as db:
                        await save_parquet_dir_to_db(
                            db, settings.parquet_data_dir, symbol_filter="NIFTY"
                        )
            with contextlib.suppress(httpx.HTTPError, SQLAlchemyError, OSError, ValueError, RuntimeError):
                await run_missed_days_catchup(lookback_trading_days=5)

        async def _load_first_page() -> None:
            """Reading the last stored day takes seconds on a small server: do it before someone waits for it."""
            if not get_market_schedule().is_market_open_at(datetime.now(IST))[0]:
                with contextlib.suppress(Exception):  # the page asks again itself
                    await market_provider.get_option_chain("NIFTY")

        automation_tasks.append(asyncio.create_task(_load_first_page()))
        asyncio.create_task(_startup_sync_and_catchup())
        masked_proxy = settings.masked_egress_proxy_url()
        _, proxy_err = settings.egress_proxy_status()
        if proxy_err:
            logger.warning("Static egress proxy configuration incomplete: %s", proxy_err)
        elif masked_proxy:
            logger.info(
                "Static egress proxy enabled -> %s (expected_ip=%s)",
                masked_proxy,
                settings.static_egress_expected_ip or "unset",
            )
        logger.info(
            "Startup complete | execution_mode=%s feed_mode=%s kill_switch=%s market_source=%s",
            risk_guard.active_execution_mode,
            token_mgr.get_status().mode,
            risk_guard.daily_kill_switch_active,
            settings.market_data_source,
        )

    yield

    if monitor_task is not None:
        monitor_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await monitor_task
    if auto_ingest_task is not None:
        auto_ingest_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await auto_ingest_task
    if get_db_session not in app_instance.dependency_overrides:
        await get_account_hub().close()
    for task in automation_tasks:
        task.cancel()
    await asyncio.gather(*automation_tasks, return_exceptions=True)
    if automation_tasks:
        await get_eod_history().stop()
        await get_stock_data().stop()
        await simulator.stop_ingest_job()
        with contextlib.suppress(OSError, SQLAlchemyError, TimeoutError):
            async with asyncio.timeout(3.0):
                await get_candles().save(everything=True)
    await market_provider.stop()
    if get_db_session not in app_instance.dependency_overrides:
        await engine.dispose()


_is_prod = settings.environment == "production"
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    openapi_url=None if _is_prod else f"{settings.api_v1_prefix}/openapi.json",
    docs_url=None if _is_prod else "/docs",
    redoc_url=None if _is_prod else "/redoc",
    lifespan=lifespan,
)

_PUBLIC_API_PATHS = {
    f"{settings.api_v1_prefix}/system/auth-status",
    f"{settings.api_v1_prefix}/system/auth-verify",
    # A phone comes here from Dhan's login page. It only works while a login request is open.
    f"{settings.api_v1_prefix}/dhan-login/return",
}


def _extract_terminal_key(request: Request) -> str | None:
    hdr = request.headers.get("X-Terminal-Key")
    if hdr:
        return hdr
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


@app.middleware("http")
async def detailed_request_logging_middleware(request: Request, call_next) -> Response:
    req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:8]
    start = time.perf_counter()
    path = request.url.path
    query = f"?{request.url.query}" if request.url.query else ""

    if (
        request.method != "OPTIONS"
        and path.startswith(settings.api_v1_prefix)
        and path not in _PUBLIC_API_PATHS
        and is_auth_required()
    ):
        client_ip = get_client_ip(request)
        candidate = _extract_terminal_key(request)
        # The right passcode always works: a stranger's guesses must not lock the owner out.
        known = verify_terminal_key(candidate)
        if not known and auth_rate_limiter.is_blocked(client_ip):
            access_logger.warning("req=%s AUTH_RATE_LIMIT %s %s ip=%s", req_id, request.method, path, client_ip)
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many invalid authentication attempts. Wait 60 seconds and retry."},
                headers={"X-Request-ID": req_id},
            )
        if not known:
            if candidate:  # a request without any passcode is not a guess
                auth_rate_limiter.record_failure(client_ip, candidate)
            access_logger.warning("req=%s 401 UNAUTHORIZED %s %s ip=%s", req_id, request.method, path, client_ip)
            return JSONResponse(
                status_code=401,
                content={"detail": "Terminal authentication required"},
                headers={"X-Request-ID": req_id},
            )
        auth_rate_limiter.reset(client_ip)

    try:
        response: Response = await call_next(request)
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if isinstance(exc, UnknownSymbolError):
            return JSONResponse(status_code=404, content={"detail": str(exc)}, headers={"X-Request-ID": req_id})
        if is_bad_input(exc):
            access_logger.warning("req=%s %s %s -> 422 (%s)", req_id, request.method, path, exc.__class__.__name__)
            return JSONResponse(status_code=422, content={"detail": BAD_INPUT}, headers={"X-Request-ID": req_id})
        access_logger.exception(
            "req=%s %s %s%s -> 500 UNHANDLED ERROR (%.1fms)",
            req_id,
            request.method,
            path,
            query,
            elapsed_ms,
        )
        detail = (
            f"Internal server error (ref={req_id})"
            if settings.environment == "production"
            else f"Internal server error ({exc.__class__.__name__}): {exc}"
        )
        return JSONResponse(
            status_code=500,
            content={"detail": detail},
            headers={"X-Request-ID": req_id},
        )

    elapsed_ms = (time.perf_counter() - start) * 1000.0
    response.headers["X-Request-ID"] = req_id
    verbose = os.getenv("DEV_VERBOSE_LOGS", "0") == "1"

    # Skip noisy /api/v1/system/client-log echo and healthy rapid /health pings unless verbose
    if path == "/api/v1/system/client-log":
        return response
    # The same for the live charts and the big buttons, which ask every second or two.
    if path in ("/health", f"{settings.api_v1_prefix}/candles", f"{settings.api_v1_prefix}/intraday/ready") and response.status_code < 400 and not verbose:
        return response

    line = (
        f"req={req_id} {request.method} {path}{query} -> "
        f"{response.status_code} ({elapsed_ms:.1f}ms)"
    )
    if response.status_code >= 500:
        access_logger.error(line)
    elif response.status_code >= 400:
        access_logger.warning(line)
    elif elapsed_ms >= 250.0:
        access_logger.warning("SLOW %s", line)
    else:
        access_logger.info(line)
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    max_age=86_400,  # browsers ask permission again after this; the default is ten minutes
)


@app.get("/health")
async def health(request: Request) -> dict[str, str | bool]:
    if settings.environment == "production" and not verify_terminal_key(_extract_terminal_key(request)):
        return {"status": "ok"}
    status = get_token_manager().get_status()
    risk_guard = get_risk_guard()
    return {
        "status": "ok",
        "trading_mode": settings.trading_mode,
        "execution_mode": risk_guard.active_execution_mode,
        "kill_switch_engaged": settings.kill_switch_engaged or risk_guard.daily_kill_switch_active,
        "feed_mode": status.mode,
    }


app.include_router(market.router, prefix=settings.api_v1_prefix)
app.include_router(screener.router, prefix=settings.api_v1_prefix)
app.include_router(stocks.router, prefix=settings.api_v1_prefix)
app.include_router(alerts.router, prefix=settings.api_v1_prefix)
app.include_router(journal.router, prefix=settings.api_v1_prefix)
app.include_router(analytics.router, prefix=settings.api_v1_prefix)
app.include_router(automation.router, prefix=settings.api_v1_prefix)
app.include_router(strategy_rules.router, prefix=settings.api_v1_prefix)
app.include_router(backtest.router, prefix=settings.api_v1_prefix)
app.include_router(candles.router, prefix=settings.api_v1_prefix)
app.include_router(charts.router, prefix=settings.api_v1_prefix)
app.include_router(orders.router, prefix=settings.api_v1_prefix)
app.include_router(intraday.router, prefix=settings.api_v1_prefix)
app.include_router(accounts.router, prefix=settings.api_v1_prefix)
app.include_router(dhan_login.router, prefix=settings.api_v1_prefix)
app.include_router(strategies.router, prefix=settings.api_v1_prefix)
app.include_router(guards.router, prefix=settings.api_v1_prefix)
app.include_router(simulator.router, prefix=settings.api_v1_prefix)
app.include_router(broker.router, prefix=settings.api_v1_prefix)
app.include_router(risk.router, prefix=settings.api_v1_prefix)
app.include_router(system.router, prefix=settings.api_v1_prefix)
app.include_router(ws_router, prefix=settings.api_v1_prefix)
