"""Application settings and safety configuration."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit

from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_DIR / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "StockMock Indian F&O Terminal API"
    app_version: str = "0.2.0"
    api_v1_prefix: str = "/api/v1"

    database_url: str = (
        "postgresql+asyncpg://stockmock:stockmock_dev@localhost:5434/stockmock"
    )

    # Safety guards (Phase 4: never auto-boot into DHAN_LIVE)
    trading_mode: Literal[
        "SIMULATOR", "PAPER", "PAPER_LIVE", "SANDBOX", "DHAN_SANDBOX", "LIVE", "DHAN_LIVE"
    ] = "PAPER_LIVE"
    kill_switch_engaged: bool = False
    max_lots_per_order: int = 50
    max_open_lots: int = 100
    max_daily_trades: int = 50
    daily_max_loss_inr: float = 25000.0
    egress_ip_check_url: str = "https://api64.ipify.org?format=json"

    # Optional Static Egress Proxy (SEBI / DhanHQ Static-IP compliance)
    static_egress_proxy_url: str = ""
    static_egress_proxy_host: str = ""
    static_egress_proxy_port: int = 0
    static_egress_proxy_username: str = ""
    static_egress_proxy_password: str = ""
    static_egress_expected_ip: str = ""
    static_egress_proxy_for_ws: bool = True

    # Quant defaults locked by Tech Lead
    default_risk_free_rate: float = 0.0
    include_charges_default: bool = False

    # WebSocket tick cadence
    ws_tick_interval_ms: int = 250

    # Historical Parquet Cache & DhanHQ v2 Live Market Feed
    parquet_data_dir: str = str(_ROOT_DIR / "data" / "parquet")
    scrip_master_cache_path: str = str(_ROOT_DIR / "data" / "cache" / "dhan_scrip_master.csv")
    market_data_source: Literal["auto", "dhan", "mock"] = "auto"
    dhan_client_id: str = ""
    dhan_access_token: str = ""

    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    def egress_proxy_status(self) -> tuple[str | None, str | None]:
        """Return (resolved_proxy_url, config_warning_or_error)."""
        raw_url = self.static_egress_proxy_url.strip()
        if raw_url:
            lowered = raw_url.lower()
            if "<password>" in lowered or "••••" in raw_url or ":@" in raw_url:
                return None, "STATIC_EGRESS_PROXY_URL still has a placeholder or empty password."
            return raw_url, None

        host = self.static_egress_proxy_host.strip()
        if not host or self.static_egress_proxy_port <= 0:
            return None, None

        scheme = "http"
        if "://" in host:
            scheme, host = host.split("://", 1)
            scheme = scheme.strip() or "http"
        host = host.rstrip("/")

        user = self.static_egress_proxy_username.strip()
        pwd = self.static_egress_proxy_password.strip()
        if user:
            if not pwd:
                return (
                    None,
                    f"Static egress proxy ({host}:{self.static_egress_proxy_port}) configured; set STATIC_EGRESS_PROXY_PASSWORD in .env and restart backend.",
                )
            return (
                f"{scheme}://{quote(user, safe='')}:{quote(pwd, safe='')}@{host}:{self.static_egress_proxy_port}",
                None,
            )
        return f"{scheme}://{host}:{self.static_egress_proxy_port}", None

    def resolved_egress_proxy_url(self) -> str | None:
        """Return the active static egress proxy URL if configured with credentials."""
        url, _ = self.egress_proxy_status()
        return url

    def masked_egress_proxy_url(self) -> str | None:
        """Return a password-redacted proxy URL safe for logs and diagnostics."""
        url = self.resolved_egress_proxy_url()
        if not url:
            return None
        parsed = urlsplit(url)
        if parsed.username is not None:
            host_port = parsed.hostname or ""
            if parsed.port:
                host_port = f"{host_port}:{parsed.port}"
            return f"{parsed.scheme}://{parsed.username}:***@{host_port}"
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()

