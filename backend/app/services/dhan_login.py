"""Log in to Dhan on Dhan's own page, opened from a QR code.

The account's API key and secret ask Dhan for a login page. Its owner logs in there on their own phone,
and Dhan sends the phone to `/dhan-login/<account>` on our site with a code. The code is swapped for a
day's token here. PIN and password never reach us. Calls as in Dhan's Python kit (dhanhq/auth.py).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.network import create_dhan_httpx_client
from app.core.security import decrypt_secret, encrypt_secret
from app.db.models import SystemSettingModel
from app.schemas.domain import DhanQrStartResponse, DhanQrStatusResponse
from app.services import dhan_auth
from app.services.app_settings import read_setting, write_setting
from app.services.dhan_auth import DhanAuthError

_AUTH = "https://auth.dhan.co"
VALID_FOR = timedelta(minutes=10)
_MAX_TRIES = 10  # the return address is open to anyone, so a login request takes only so many codes
EXPIRED = "This login request is no longer open. Make a new QR code in TradeFastly and scan it again."

SaveToken = Callable[[str, str], Awaitable[Any]]


def setting_key(slot: str) -> str:
    return f"dhan_app:{slot}"


@dataclass(slots=True)
class _Request:
    client_id: str
    api_key: str
    api_secret: str
    until: datetime
    done_with: str | None = None  # the code that worked: the phone may load its page twice
    problem: str | None = None
    tries: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


async def _call(method: str, path: str, params: dict[str, str], key: str, secret: str) -> dict[str, Any]:
    try:
        headers = {"app_id": key, "app_secret": secret, "Accept": "application/json"}
        async with create_dhan_httpx_client(timeout=15.0) as client:
            resp = await client.request(method, f"{_AUTH}{path}", params=params, headers=headers)
    except (httpx.HTTPError, UnicodeEncodeError) as exc:
        raise DhanAuthError(f"Dhan's login could not be reached ({exc.__class__.__name__}). Try again.") from None
    try:
        data = resp.json()
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    if resp.status_code >= 400 or str(data.get("status") or "success").lower() not in ("success", "ok"):
        why = dhan_auth.dhan_says(data) or f"HTTP {resp.status_code}"
        raise DhanAuthError(f"Dhan refused: {why}")
    return data


class DhanQrLogins:
    """At most one open login request per account. They are kept in memory only."""

    def __init__(self) -> None:
        self._open: dict[str, _Request] = {}

    async def start(
        self, session: AsyncSession, slot: str, client_id: str | None, api_key: str | None, api_secret: str | None
    ) -> DhanQrStartResponse:
        """Ask Dhan for a login page, with the key given now or the one saved before."""
        given = (client_id, api_key, api_secret)
        if any(given):
            if not all(given):
                raise DhanAuthError("Fill in the client ID, the API key and the API secret.")
            client, key, secret = (str(v).strip() for v in given)
        else:
            saved = await read_setting(session, setting_key(slot))
            client = str(saved.get("client_id") or "")
            key, secret = (decrypt_secret(str(saved.get(n) or "")) for n in ("api_key", "api_secret"))
            if not (client and key and secret):
                raise DhanAuthError("Enter this account's API key and secret first.")
        data = await _call("POST", "/app/generate-consent", {"client_id": client}, key, secret)
        consent = str(data.get("consentAppId") or "")
        if not consent:
            raise DhanAuthError("Dhan did not open a login page. Check the client ID, API key and secret.")
        if any(given):  # saved only once Dhan has accepted it
            await write_setting(
                session,
                setting_key(slot),
                {"client_id": client, "api_key": encrypt_secret(key), "api_secret": encrypt_secret(secret)},
            )
            await session.commit()
        until = datetime.now(UTC) + VALID_FOR
        self._open[slot] = _Request(client, key, secret, until)
        return DhanQrStartResponse(
            login_url=f"{_AUTH}/login/consentApp-login?consentAppId={quote(consent, safe='')}", expires_at=until
        )

    async def finish(self, slot: str, code: str, save: SaveToken) -> None:
        """Swap the code Dhan gave the phone for a token, and save it."""
        request = self._open.get(slot)
        if request is None:
            raise DhanAuthError(EXPIRED)
        async with request.lock:
            if request.done_with is not None:
                if request.done_with == code:
                    return
                raise DhanAuthError(EXPIRED)
            if datetime.now(UTC) > request.until or request.tries >= _MAX_TRIES or self._open.get(slot) is not request:
                raise DhanAuthError(EXPIRED)
            request.tries += 1
            try:
                data = await _call(
                    "GET", "/app/consumeApp-consent", {"tokenId": code}, request.api_key, request.api_secret
                )
                token = str(data.get("accessToken") or "").strip()
                client = str(data.get("dhanClientId") or "").strip()
                if not token:
                    raise DhanAuthError("Dhan did not give a token for this login. Make a new QR code.")
                if client and client != request.client_id:
                    raise DhanAuthError("That was the login of a different Dhan account. Log in with the right one.")
                await save(request.client_id, token)
            except DhanAuthError as exc:
                request.problem = str(exc)
                raise
            request.done_with, request.problem = code, None

    async def status(self, session: AsyncSession, slot: str) -> DhanQrStatusResponse:
        saved = await read_setting(session, setting_key(slot))
        request = self._open.get(slot)
        client = str(saved.get("client_id") or "")
        state = "NONE"
        if request is not None:
            state = (
                "DONE" if request.done_with is not None
                else "EXPIRED" if datetime.now(UTC) > request.until or request.tries >= _MAX_TRIES
                else "WAITING"
            )
        return DhanQrStatusResponse(
            key_saved=bool(client),
            client_id_masked=dhan_auth.mask_client_id(client) if client else None,
            state=state,
            problem=request.problem if request is not None else None,
        )

    async def forget(self, session: AsyncSession, slot: str) -> None:
        self._open.pop(slot, None)
        row = await session.get(SystemSettingModel, setting_key(slot))
        if row is not None:
            await session.delete(row)
            await session.commit()
