"""FastAPI dependency providers for decoupled MarketData, Margin, Execution, and Dhan Auth."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from typing import Any

from app.core.config import get_settings
from app.db.session import AsyncSessionLocal
from app.providers.dhan_broker import CompositeExecutionProvider, DhanExecutionProvider
from app.providers.dhan_margin import DhanMarginProvider
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.providers.margin_provider import StressMarginProvider
from app.providers.mock_static import MockStaticProvider
from app.providers.parquet_hist import ParquetHistoricalProvider
from app.providers.virtual_broker import VirtualSimulatorBroker
from app.services import stock_days
from app.services.accounts import AccountHub
from app.services.app_settings import read_setting, write_setting
from app.services.approvals import Approvals
from app.services.candles import CandleService
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_login import DhanQrLogins
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.dhan_stock_day import OpenBefore, fetch_closes_before, fetch_from_dhan
from app.services.dhan_sync import DhanSync
from app.services.discipline_guard import DisciplineGuard
from app.services.eod_history import EOD_SYMBOL, EodHistoryService
from app.services.guards import StrategyGuards
from app.services.intraday import IntradayDesk
from app.services.live_strategies import StrategyRunner
from app.services.notifier import Notifier
from app.services.paper_engine import PaperEngine
from app.services.parquet_persistence import save_parquet_dir_to_db
from app.services.practice import Collector
from app.services.ready_plans import ReadyPlans
from app.services.risk_guard import RiskGuardService
from app.services.screener import Screener
from app.services.stock_days import Contract, StockData
from app.services.streams import StreamOwners
from app.services.trade_book import TradeBook
from app.services.watcher import Watcher


@lru_cache
def get_token_manager() -> DhanTokenManager:
    return DhanTokenManager()


@lru_cache
def get_qr_logins() -> DhanQrLogins:
    return DhanQrLogins()


@lru_cache
def get_scrip_master() -> DhanScripMaster:
    settings = get_settings()
    return DhanScripMaster(cache_path=settings.scrip_master_cache_path)


@lru_cache
def get_mock_provider() -> MockStaticProvider:
    return MockStaticProvider(deterministic=True)


@lru_cache
def get_market_provider() -> DhanLiveMarketProvider:
    settings = get_settings()
    return DhanLiveMarketProvider(
        token_manager=get_token_manager(),
        scrip_master=get_scrip_master(),
        mock_fallback=get_mock_provider() if settings.market_data_source == "mock" else None,
        parquet_provider=get_historical_provider(),
        closing_chain=get_stock_data().closing_chain,
    )


@lru_cache
def get_candles() -> CandleService:
    provider = get_market_provider()
    return CandleService(AsyncSessionLocal, provider.seconds, provider.minute_bars)


@lru_cache
def get_stock_data() -> StockData:
    parquet_dir = get_settings().parquet_data_dir

    async def back_up() -> None:
        async with AsyncSessionLocal() as session:
            for name in (stock_days.DAYS, stock_days.CLOSE):
                await save_parquet_dir_to_db(session, parquet_dir, symbol_filter=name)

    async def load() -> dict[str, Any]:
        async with AsyncSessionLocal() as session:
            return await read_setting(session, "stocks")

    async def save(data: dict[str, Any]) -> None:
        async with AsyncSessionLocal() as session:
            await write_setting(session, "stocks", data)
            await session.commit()

    async def ask_dhan(day: date, open_before: OpenBefore) -> tuple[list[Contract], dict[str, float]] | None:
        return await fetch_from_dhan(get_market_provider().market_quotes, get_scrip_master(), day, open_before)

    async def ask_closes(day: date) -> dict[str, float]:
        return await fetch_closes_before(get_market_provider().market_quotes, day)

    return StockData(parquet_dir, back_up, load, save, ask_dhan=ask_dhan, ask_closes=ask_closes)


@lru_cache
def get_screener() -> Screener:
    return Screener(get_market_provider().market_quotes, get_stock_data().closes_before)


@lru_cache
def get_historical_provider() -> ParquetHistoricalProvider:
    settings = get_settings()
    return ParquetHistoricalProvider(parquet_dir=settings.parquet_data_dir)


@lru_cache
def get_margin_provider() -> DhanMarginProvider:
    settings = get_settings()
    return DhanMarginProvider(
        token_manager=get_token_manager(),
        scrip_master=get_scrip_master(),
        fallback=StressMarginProvider(risk_free_rate=settings.default_risk_free_rate),
    )


@lru_cache
def get_risk_guard() -> RiskGuardService:
    return RiskGuardService(
        token_manager=get_token_manager(),
        market_provider=get_market_provider(),
        margin_provider=get_margin_provider(),
    )


@lru_cache
def get_notifier() -> Notifier:
    return Notifier(AsyncSessionLocal)


@lru_cache
def get_approvals() -> Approvals:
    return Approvals(get_notifier())


@lru_cache
def get_dhan_broker() -> DhanExecutionProvider:
    guard = get_risk_guard()
    broker = DhanExecutionProvider(
        token_manager=get_token_manager(),
        scrip_master=get_scrip_master(),
        market_provider=get_market_provider(),
        risk_guard=guard,
    )
    # The rules need Dhan's trade history, so they can only be attached once the broker exists.
    guard.discipline = DisciplineGuard(
        TradeBook(broker, get_settings().parquet_data_dir), get_approvals()
    )
    return broker


@lru_cache
def get_trade_book() -> TradeBook:
    get_dhan_broker()
    guard = get_risk_guard()
    assert isinstance(guard.discipline, DisciplineGuard)
    return guard.discipline.book  # one copy, so two syncs never overlap


@lru_cache
def get_watcher() -> Watcher:
    return Watcher(
        AsyncSessionLocal,
        get_notifier(),
        get_token_manager(),
        get_risk_guard(),
        get_trade_book(),
        get_market_provider(),
    )


def get_execution_provider() -> CompositeExecutionProvider:
    return CompositeExecutionProvider(
        virtual_broker=VirtualSimulatorBroker(market_provider=get_market_provider()),
        dhan_broker=get_dhan_broker(),
        risk_guard=get_risk_guard(),
    )


@lru_cache
def get_account_hub() -> AccountHub:
    return AccountHub(
        AsyncSessionLocal,
        get_token_manager(),
        get_risk_guard(),
        get_scrip_master(),
        get_market_provider(),
        get_margin_provider(),
        get_dhan_broker(),
        tell=lambda kind, message, key: get_notifier().notify(kind, message, key=key),  # type: ignore[arg-type]
    )


@lru_cache
def get_stream_owners() -> StreamOwners:
    """The feed has one list of contracts to keep streamed. Whoever watches prices takes its own view of it."""
    return StreamOwners(get_market_provider())


@lru_cache
def get_intraday_desk() -> IntradayDesk:
    return IntradayDesk(
        AsyncSessionLocal,
        get_account_hub(),
        get_execution_provider(),
        get_dhan_broker(),
        get_stream_owners().view("intraday"),
        get_token_manager(),
        tell=lambda kind, message, key: get_notifier().notify(kind, message, key=key),
        margin=get_margin_provider(),
    )


@lru_cache
def get_ready_plans() -> ReadyPlans:
    async def funds() -> float | None:
        if not get_token_manager().has_live_credentials():
            return None
        return (await get_dhan_broker().fetch_fund_limits("LIVE")).available_balance

    return ReadyPlans(get_intraday_desk(), Collector(AsyncSessionLocal), funds)


@lru_cache
def get_strategy_guards() -> StrategyGuards:
    return StrategyGuards(
        AsyncSessionLocal,
        get_account_hub(),
        get_execution_provider(),
        get_dhan_broker(),
        get_stream_owners().view("guards"),
        get_margin_provider(),
        tell=lambda kind, message, key: get_notifier().notify(kind, message, key=key),  # type: ignore[arg-type]
    )


@lru_cache
def get_dhan_sync() -> DhanSync:
    return DhanSync(AsyncSessionLocal, get_dhan_broker(), get_token_manager(), get_scrip_master())


@lru_cache
def get_eod_history() -> EodHistoryService:
    parquet_dir = get_settings().parquet_data_dir

    async def back_up() -> None:
        async with AsyncSessionLocal() as session:
            await save_parquet_dir_to_db(session, parquet_dir, symbol_filter=EOD_SYMBOL)

    return EodHistoryService(parquet_dir, back_up)


@lru_cache
def get_strategy_runner() -> StrategyRunner:
    return StrategyRunner(
        AsyncSessionLocal,
        get_market_provider(),
        get_settings().parquet_data_dir,
        tell=lambda message: get_notifier().notify("PAPER", message),
    )


@lru_cache
def get_paper_engine() -> PaperEngine:
    return PaperEngine(
        AsyncSessionLocal,
        get_market_provider(),
        get_settings().parquet_data_dir,
        tell=lambda message: get_notifier().notify("PAPER", message),
    )
