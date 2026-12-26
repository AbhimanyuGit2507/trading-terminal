"""Application settings and safety configuration."""

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_ROOT_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_DIR / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "TradeFastly Indian F&O Terminal API"
    app_version: str = "0.2.0"
    api_v1_prefix: str = "/api/v1"
    environment: Literal["development", "production"] = "development"

    # Single-user internal access protection (recommended for cloud deployments)
    terminal_access_key: str = ""
    credential_encryption_key: str = ""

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
    # "mock" makes up prices for tests and local development. Production refuses it.
    market_data_source: Literal["auto", "dhan", "mock"] = "auto"
    dhan_client_id: str = ""
    dhan_access_token: str = ""

    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://tradefastly.vercel.app",
    ]

    @model_validator(mode="after")
    def _no_made_up_prices_in_production(self) -> "Settings":
        if self.environment == "production" and self.market_data_source == "mock":
            self.market_data_source = "auto"
        return self

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            trimmed = value.strip()
            if not trimmed:
                return []
            if trimmed.startswith("["):
                return json.loads(trimmed)
            return [item.strip() for item in trimmed.split(",") if item.strip()]
        return value

    def normalized_database_url(self) -> tuple[str, bool]:
        """Convert postgres:// / postgresql:// URLs to asyncpg and extract sslmode."""
        raw = self.database_url.strip()
        ssl_needed = False
        if raw.startswith("postgres://"):
            raw = "postgresql+asyncpg://" + raw[len("postgres://") :]
        elif raw.startswith("postgresql://"):
            raw = "postgresql+asyncpg://" + raw[len("postgresql://") :]

        parsed = urlsplit(raw)
        if parsed.query:
            kept: list[tuple[str, str]] = []
            for k, v in parse_qsl(parsed.query, keep_blank_values=True):
                if k.lower() == "sslmode":
                    if v.lower() in ("require", "verify-ca", "verify-full", "prefer"):
                        ssl_needed = True
                else:
                    kept.append((k, v))
            raw = urlunsplit(
                (parsed.scheme, parsed.netloc, parsed.path, urlencode(kept), parsed.fragment)
            )

        if not ssl_needed and parsed.hostname and (
            parsed.hostname.endswith(".render.com") or "oregon-postgres" in parsed.hostname or "singapore-postgres" in parsed.hostname
        ):
            ssl_needed = True
        return raw, ssl_needed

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
        try:
            parsed = urlsplit(url)
        except ValueError:
            return "[redacted-proxy-url]"
        host_port = parsed.hostname or ""
        if not host_port:
            return "[redacted-proxy-url]"
        if parsed.port:
            host_port = f"{host_port}:{parsed.port}"
        if parsed.username is not None or parsed.password is not None:
            user_label = parsed.username if parsed.password is not None else "***"
            return f"{parsed.scheme or 'http'}://{user_label}:***@{host_port}"
        return f"{parsed.scheme or 'http'}://{host_port}"


@lru_cache
def get_settings() -> Settings:
    return Settings()

