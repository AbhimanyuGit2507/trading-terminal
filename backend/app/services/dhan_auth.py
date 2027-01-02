"""Daily DhanHQ API Token Manager with Postgres persistence and hot-reload hooks."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import IST
from app.core.config import get_settings
from app.core.network import create_dhan_httpx_client
from app.core.security import decrypt_secret, encrypt_secret, redact_secrets
from app.db.models import BrokerCredentialModel
from app.schemas.domain import DhanStatusResponse, FeedStatus
from app.services.dhan_errors import (
    DATA_PLAN_MESSAGE,
    DATA_REFUSED_MESSAGE,
    NO_API_ACCESS_CODES,
    RATE_LIMIT_CODES,
    parse_dhan_error,
)

logger = logging.getLogger(__name__)

DHAN_PROFILE_URL = "https://api.dhan.co/v2/profile"
DHAN_RENEW_URL = "https://api.dhan.co/v2/RenewToken"
DHAN_GENERATE_TOTP_URL = "https://auth.dhan.co/app/generateAccessToken"

# How long to stop asking for market data after Dhan refuses it, and how often to re-check a token.
DATA_BLOCK_RETRY_S = 300.0
TOKEN_VERIFY_TTL_S = 60.0

AuthVerdict = Literal["TOKEN_EXPIRED", "DATA_BLOCKED", "RATE_LIMITED", "UNKNOWN"]


class DhanAuthError(RuntimeError):
    """Raised when DhanHQ token validation, renewal, or TOTP generation fails."""


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def mask_client_id(cid: str | None) -> str | None:
    if not cid:
        return None
    if len(cid) <= 4:
        return "*" * len(cid)
    return f"{cid[:2]}{'*' * (len(cid) - 4)}{cid[-2:]}"


def dhan_says(data: Any) -> str:
    """Dhan's own words about a refused login. It words them differently from call to call."""
    if not isinstance(data, dict):
        return ""
    said = next((data[k] for k in ("message", "errorMessage", "remarks", "errorDescription") if data.get(k)), "")
    return redact_secrets(str(said))[:200]


def _parse_dhan_expiry(raw: Any) -> datetime:
    if isinstance(raw, str) and raw.strip():
        s = raw.strip()
        for fmt in ("%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(s, fmt).replace(tzinfo=IST).astimezone(UTC)
            except ValueError:
                pass
        try:
            dt = datetime.fromisoformat(s)
            return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=IST).astimezone(UTC)
        except ValueError:
            pass
    return datetime.now(UTC) + timedelta(hours=24)


def _data_plan_inactive(profile: dict[str, Any]) -> bool:
    """True only when /v2/profile explicitly says the Data API plan is not active."""
    plan = str(profile.get("dataPlan") or "").strip().lower()
    return plan in ("deactive", "deactivated", "inactive", "expired")


MAIN_SLOT = "DHAN"

HotReloadCallback = Callable[[str | None, str | None, bool], Awaitable[None]]


class DhanTokenManager:
    """Manages active Dhan credentials in memory + Postgres with live hot-reload."""

    def __init__(self, slot: str = MAIN_SLOT) -> None:
        self.slot = slot  # which saved login this is: the main account's, or an extra account's
        # Raises DhanAuthError when this login belongs to a different account than it should.
        self.check_client: Callable[[str], None] | None = None
        self.client_id: str | None = None
        self.access_token: str | None = None
        self.account_name: str | None = None
        self.ucc: str | None = None
        self.expires_at: datetime | None = None
        self.force_mock_override: bool = False
        self.token_expired: bool = False
        self.last_message: str | None = None
        self.renew_problem: str | None = None  # why the last try to extend it failed
        self.data_block_reason: str | None = None
        self.data_block_code: str | None = None
        self._data_retry_at: float = 0.0
        self._last_verify: tuple[float, bool | None] | None = None
        self._listeners: list[HotReloadCallback] = []

    def register_reload_listener(self, cb: HotReloadCallback) -> None:
        self._listeners.append(cb)

    async def announce(self) -> None:
        """Tell everything that uses the login which one is in use now."""
        await self._notify_listeners()

    async def _notify_listeners(self) -> None:
        active = not self.force_mock_override and bool(self.client_id and self.access_token)
        for cb in self._listeners:
            await cb(self.client_id, self.access_token, active)

    async def load_on_startup(self, session: AsyncSession) -> None:
        """Load saved Dhan credentials from Postgres, falling back to .env."""
        stmt = select(BrokerCredentialModel).where(BrokerCredentialModel.broker == self.slot)
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is not None and row.access_token:
            decrypted_token = decrypt_secret(row.access_token)
            exp_utc = _as_utc(row.expires_at)
            self.client_id = row.client_id
            self.access_token = decrypted_token or None
            self.account_name = row.account_name
            self.ucc = row.ucc
            self.expires_at = exp_utc
            self.force_mock_override = False
            self.token_expired = bool(
                not decrypted_token or (exp_utc is not None and exp_utc <= datetime.now(UTC))
            )
            self.last_message = "Loaded persisted Dhan token from PostgreSQL."
        elif self.slot == MAIN_SLOT:
            settings = get_settings()
            if settings.dhan_client_id and settings.dhan_access_token:
                self.client_id = settings.dhan_client_id
                self.access_token = settings.dhan_access_token
                self.expires_at = datetime.now(UTC) + timedelta(hours=24)
                self.token_expired = False
                self.last_message = "Loaded Dhan credentials from environment."

        await self._notify_listeners()

    async def _upsert_credential(
        self,
        session: AsyncSession,
        client_id: str,
        access_token: str,
        account_name: str | None,
        ucc: str | None,
        expires_at: datetime,
    ) -> None:
        stmt = select(BrokerCredentialModel).where(BrokerCredentialModel.broker == self.slot)
        row = (await session.execute(stmt)).scalar_one_or_none()
        encrypted_token = encrypt_secret(access_token)
        if row is None:
            row = BrokerCredentialModel(
                broker=self.slot,
                client_id=client_id,
                access_token=encrypted_token,
                account_name=account_name,
                ucc=ucc,
                expires_at=expires_at,
            )
            session.add(row)
        else:
            row.client_id = client_id
            row.access_token = encrypted_token
            row.account_name = account_name
            row.ucc = ucc
            row.expires_at = expires_at
        await session.commit()

        self.client_id = client_id
        self.access_token = access_token
        self.account_name = account_name
        self.ucc = ucc
        self.expires_at = expires_at
        self.force_mock_override = False
        self.token_expired = False
        self._last_verify = None
        self.renew_problem = None
        self.mark_data_ok()

    async def validate_and_save_token(
        self,
        session: AsyncSession,
        client_id: str,
        access_token: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> DhanStatusResponse:
        headers = {
            "access-token": access_token.strip(),
            "client-id": client_id.strip(),
            "Accept": "application/json",
        }
        try:
            if http_client is not None:
                resp = await http_client.get(DHAN_PROFILE_URL, headers=headers)
            else:
                async with create_dhan_httpx_client(timeout=15.0) as client:
                    resp = await client.get(DHAN_PROFILE_URL, headers=headers)
        except httpx.HTTPError as exc:
            raise DhanAuthError(f"Network error contacting Dhan /v2/profile: {exc}") from exc

        if resp.status_code in (401, 403):
            raise DhanAuthError("Invalid or expired Dhan access token (401/403 from /v2/profile).")
        if resp.status_code >= 400:
            raise DhanAuthError(f"Dhan /v2/profile rejected token (HTTP {resp.status_code}).")

        data = resp.json()
        verified_cid = str(data.get("dhanClientId") or client_id).strip()
        if self.check_client is not None:
            self.check_client(verified_cid)
        account_name = data.get("dhanClientName") or data.get("clientName") or verified_cid
        ucc = data.get("dhanClientUcc") or data.get("ucc") or verified_cid
        expires_at = _parse_dhan_expiry(data.get("tokenValidity"))

        await self._upsert_credential(
            session=session,
            client_id=verified_cid,
            access_token=access_token.strip(),
            account_name=str(account_name) if account_name else None,
            ucc=str(ucc) if ucc else None,
            expires_at=expires_at,
        )
        self.last_message = "Connected to DhanHQ."
        if _data_plan_inactive(data):
            self.mark_data_blocked("806", DATA_PLAN_MESSAGE)
        await self._notify_listeners()
        return self.get_status()

    async def renew_active_token(
        self,
        session: AsyncSession,
        http_client: httpx.AsyncClient | None = None,
    ) -> DhanStatusResponse:
        if not self.client_id or not self.access_token:
            raise DhanAuthError("No active Dhan token to renew. Paste a daily token first.")

        headers = {
            "access-token": self.access_token,
            "dhanClientId": self.client_id,
            "Accept": "application/json",
        }
        try:
            if http_client is not None:
                resp = await http_client.get(DHAN_RENEW_URL, headers=headers)
            else:
                async with create_dhan_httpx_client(timeout=15.0) as client:
                    resp = await client.get(DHAN_RENEW_URL, headers=headers)
        except httpx.HTTPError as exc:
            raise DhanAuthError(f"Network error renewing Dhan token: {redact_secrets(str(exc))}") from exc

        if resp.status_code in (401, 403):
            self.token_expired = True
            self.last_message = "Active token already expired; cannot renew."
            await self._notify_listeners()
            raise DhanAuthError("Active token already expired; cannot renew. Paste a fresh token.")
        if resp.status_code >= 400:
            raise DhanAuthError(f"Dhan /v2/RenewToken failed (HTTP {resp.status_code}).")

        try:
            data = resp.json()
        except ValueError as exc:
            raise DhanAuthError("Dhan /v2/RenewToken returned invalid JSON.") from exc
        new_token = str(data.get("token") or data.get("accessToken") or "").strip()
        if not new_token:
            raise DhanAuthError("Dhan /v2/RenewToken did not return a renewed token.")

        new_exp = _parse_dhan_expiry(data.get("expiryTime"))
        await self._upsert_credential(
            session=session,
            client_id=self.client_id,
            access_token=new_token,
            account_name=self.account_name,
            ucc=self.ucc,
            expires_at=new_exp,
        )
        self.last_message = "Renewed Dhan access token (+24h)."
        await self._notify_listeners()
        return self.get_status()

    async def generate_totp_token(
        self,
        session: AsyncSession,
        client_id: str,
        pin: str,
        totp: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> DhanStatusResponse:
        params = {
            "dhanClientId": client_id.strip(),
            "pin": pin.strip(),
            "totp": totp.strip(),
        }
        try:
            if http_client is not None:
                resp = await http_client.post(DHAN_GENERATE_TOTP_URL, params=params)
            else:
                async with create_dhan_httpx_client(timeout=15.0) as client:
                    resp = await client.post(DHAN_GENERATE_TOTP_URL, params=params)
        except httpx.HTTPError as exc:
            raise DhanAuthError(
                f"Network error generating TOTP token: {redact_secrets(exc.__class__.__name__)}"
            ) from exc

        if resp.status_code >= 400:
            raise DhanAuthError(f"Dhan did not accept the PIN and code (HTTP {resp.status_code}).")

        try:
            data = resp.json()
        except ValueError as exc:
            raise DhanAuthError("Dhan TOTP endpoint returned invalid JSON.") from exc
        new_token = str(data.get("accessToken") or data.get("token") or "").strip()
        if not new_token:
            # Dhan answers a wrong PIN or code with "200 OK" and a message.
            raise DhanAuthError(f"Dhan did not accept the login: {dhan_says(data) or 'it gave no token'}.")

        return await self.validate_and_save_token(
            session=session,
            client_id=client_id.strip(),
            access_token=new_token,
            http_client=http_client,
        )

    async def disconnect_to_mock(self) -> DhanStatusResponse:
        self.force_mock_override = True
        self.last_message = "Dhan is disconnected."
        await self._notify_listeners()
        return self.get_status()

    def mark_token_expired(self, reason: str = "Dhan token expired") -> None:
        self.token_expired = True
        self.last_message = reason

    def mark_data_blocked(self, code: str | None, reason: str) -> None:
        """Dhan refuses market data although the token works: pause data only, keep trading usable."""
        self.data_block_code = code
        self.data_block_reason = reason
        self._data_retry_at = time.monotonic() + DATA_BLOCK_RETRY_S

    def mark_data_ok(self) -> None:
        self.data_block_code = None
        self.data_block_reason = None
        self._data_retry_at = 0.0

    def market_data_ready(self) -> bool:
        """Live credentials exist and Dhan has not recently refused market data."""
        return self.has_live_credentials() and time.monotonic() >= self._data_retry_at

    async def verify_token(self, http_client: httpx.AsyncClient | None = None) -> bool | None:
        """Ask /v2/profile whether the token works. None means Dhan could not be asked."""
        if not self.client_id or not self.access_token:
            return False
        now = time.monotonic()
        if self._last_verify is not None and now - self._last_verify[0] < TOKEN_VERIFY_TTL_S:
            return self._last_verify[1]
        token = self.access_token
        headers = {
            "access-token": token,
            "client-id": self.client_id,
            "Accept": "application/json",
        }
        verdict: bool | None = None
        plan_inactive = False
        try:
            if http_client is not None:
                resp = await http_client.get(DHAN_PROFILE_URL, headers=headers)
            else:
                async with create_dhan_httpx_client(timeout=10.0) as client:
                    resp = await client.get(DHAN_PROFILE_URL, headers=headers)
            if resp.status_code in (401, 403):
                verdict = False
            elif resp.status_code < 400:
                verdict = True
                body = resp.json()
                plan_inactive = isinstance(body, dict) and _data_plan_inactive(body)
        except (httpx.HTTPError, ValueError):
            pass
        if token != self.access_token:
            return None  # a new token was saved while we were asking
        self._last_verify = (now, verdict)
        if plan_inactive:
            self.mark_data_blocked("806", DATA_PLAN_MESSAGE)
        return verdict

    async def handle_rejection(
        self,
        resp: httpx.Response,
        *,
        data_api: bool,
        http_client: httpx.AsyncClient | None = None,
    ) -> AuthVerdict:
        """Work out what a 4xx from Dhan's live API really means before blaming the token."""
        err = parse_dhan_error(resp)
        if err.code in RATE_LIMIT_CODES or resp.status_code == 429:
            return "RATE_LIMITED"
        if data_api and err.code in NO_API_ACCESS_CODES:
            self.mark_data_blocked(err.code, DATA_PLAN_MESSAGE)
            return "DATA_BLOCKED"
        if resp.status_code not in (401, 403):
            return "UNKNOWN"

        verdict = await self.verify_token(http_client)
        if verdict is False:
            early = self.expires_at is not None and (_as_utc(self.expires_at) or datetime.now(UTC)) > datetime.now(UTC)
            self.mark_token_expired(
                "Dhan ended this login early. That can happen when a new login or token is made for the same account "
                "somewhere else. Connect again."
                if early
                else "Dhan says this access token is invalid or expired."
            )
            logger.warning("Dhan refused the login of %s%s", self.slot, ", before its time was over" if early else "")
            return "TOKEN_EXPIRED"
        if data_api:
            if self.data_block_reason is None or time.monotonic() >= self._data_retry_at:
                self.mark_data_blocked(err.code, DATA_REFUSED_MESSAGE)
            return "DATA_BLOCKED"
        return "UNKNOWN"

    def has_live_credentials(self) -> bool:
        settings = get_settings()
        if settings.market_data_source == "mock" or self.force_mock_override:
            return False
        if not self.client_id or not self.access_token:
            return False
        if self.token_expired:
            return False
        if self.expires_at is not None and _as_utc(self.expires_at) <= datetime.now(UTC):
            self.token_expired = True
            return False
        return True

    def get_status(self) -> DhanStatusResponse:
        settings = get_settings()
        now_utc = datetime.now(UTC)
        exp_utc = _as_utc(self.expires_at)

        if exp_utc is not None and exp_utc <= now_utc and not self.force_mock_override:
            self.token_expired = True
            ended = f"{exp_utc.astimezone(IST):%d %b, %I:%M %p}"
            self.last_message = f"This Dhan login ended on {ended}: each one lasts 24 hours." + (
                f" The app could not extend it: {self.renew_problem}" if self.renew_problem else ""
            )

        mode: FeedStatus
        connected = False
        if settings.market_data_source == "mock":
            mode = "MOCK_FALLBACK"
        elif self.force_mock_override:
            mode = "DISCONNECTED"
        elif self.token_expired:
            mode = "TOKEN_EXPIRED"
        elif self.client_id and self.access_token:
            mode = "DATA_API_BLOCKED" if self.data_block_reason else "LIVE_DHAN"
            connected = True
        else:
            mode = "DISCONNECTED"

        secs_rem: int | None = None
        if exp_utc is not None:
            secs_rem = max(0, int((exp_utc - now_utc).total_seconds()))
        if mode == "TOKEN_EXPIRED":
            secs_rem = 0  # never show "expired" next to time remaining

        message = self.data_block_reason if mode == "DATA_API_BLOCKED" else self.last_message

        return DhanStatusResponse(
            connected=connected,
            mode=mode,
            client_id_masked=mask_client_id(self.client_id),
            account_name=self.account_name,
            ucc=self.ucc,
            expires_at=exp_utc,
            seconds_remaining=secs_rem,
            message=message,
            trading_ready=connected,
            data_ready=mode == "LIVE_DHAN",
        )
