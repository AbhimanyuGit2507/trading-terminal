"""Alerts: kept in the database for the app, and sent to Telegram once a bot is connected.

Nothing that trades ever waits for an alert. Events go into a queue, and a background task saves
and sends them.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import decrypt_secret, encrypt_secret
from app.db.models import AlertModel
from app.schemas.domain import AlertKind, AlertSettingsSchema
from app.services.app_settings import read_setting, write_setting

logger = logging.getLogger(__name__)

_SETTING = "telegram"
_API = "https://api.telegram.org"
_KEEP_DAYS = 60
_RETRY_FOR = timedelta(hours=2)  # an older alert would only confuse
_QUEUE_LIMIT = 500


class TelegramError(RuntimeError):
    """Telegram refused, or could not be reached. Never contains the bot token."""


class TelegramUnreachable(TelegramError):
    """Worth trying again."""


@dataclass(slots=True)
class TelegramConfig:
    token: str = ""
    bot_name: str | None = None
    chats: dict[str, str] = field(default_factory=dict)  # chat id -> person's name
    muted: list[AlertKind] = field(default_factory=list)
    approver: str | None = None  # chat id of the person who approves large orders
    paused: bool = False  # nothing is sent, whatever the kind; alerts still show in the app

    def public(self) -> AlertSettingsSchema:
        return AlertSettingsSchema(
            bot_name=self.bot_name if self.token else None,
            people=list(self.chats.values()),
            approver=self.chats.get(self.approver or ""),
            muted=self.muted,
            paused=self.paused,
        )


@dataclass(frozen=True, slots=True)
class _Event:
    kind: AlertKind
    message: str
    key: str | None
    at: datetime


async def load_config(session: AsyncSession) -> TelegramConfig:
    data = await read_setting(session, _SETTING)
    return TelegramConfig(
        token=decrypt_secret(str(data.get("token") or "")),
        bot_name=data.get("bot_name"),
        chats=dict(data.get("chats") or {}),
        muted=list(data.get("muted") or []),
        approver=data.get("approver"),
        paused=bool(data.get("paused")),
    )


async def save_config(session: AsyncSession, config: TelegramConfig) -> None:
    await write_setting(
        session,
        _SETTING,
        {
            "token": encrypt_secret(config.token),
            "bot_name": config.bot_name,
            "chats": config.chats,
            "muted": config.muted,
            "approver": config.approver,
            "paused": config.paused,
        },
    )
    await session.commit()


@dataclass(frozen=True, slots=True)
class ButtonPress:
    id: str
    chat_id: str
    data: str


class Telegram:
    """The few Bot API calls used here. The token is part of the address, so errors are reworded."""

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def _call(self, token: str, method: str, body: dict[str, Any] | None = None) -> Any:
        url = f"{_API}/bot{token}/{method}"
        try:
            if self._client is not None:
                resp = await self._client.post(url, json=body or {})
            else:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(url, json=body or {})
            data = resp.json()
        except httpx.HTTPError as exc:
            raise TelegramUnreachable(f"Telegram could not be reached ({exc.__class__.__name__}).") from None
        except ValueError:
            raise TelegramUnreachable("Telegram sent an unreadable answer.") from None
        if resp.status_code == 429 or resp.status_code >= 500:
            raise TelegramUnreachable(f"Telegram is busy (HTTP {resp.status_code}).")
        if not isinstance(data, dict) or not data.get("ok"):
            if resp.status_code in (401, 404):
                raise TelegramError("Telegram does not know this bot token. Copy it again from BotFather.")
            why = data.get("description") if isinstance(data, dict) else None
            raise TelegramError(f"Telegram refused: {why or f'HTTP {resp.status_code}'}")
        return data.get("result")

    async def bot_name(self, token: str) -> str:
        return str((await self._call(token, "getMe")).get("username") or "your bot")

    async def recent_chats(self, token: str) -> dict[str, str]:
        """People and groups that have written to the bot in the last day."""
        chats: dict[str, str] = {}
        for update in await self._call(token, "getUpdates") or []:
            message = update.get("message") or update.get("my_chat_member") or {}
            chat = message.get("chat") or {}
            if chat.get("id"):
                name = chat.get("title") or " ".join(
                    filter(None, (chat.get("first_name"), chat.get("last_name")))
                )
                chats[str(chat["id"])] = str(name or chat.get("username") or "Telegram user")
        return chats

    async def send(self, token: str, chat_id: str, text: str) -> None:
        await self._call(token, "sendMessage", {"chat_id": chat_id, "text": text[:4000]})

    async def ask(self, token: str, chat_id: str, text: str, buttons: list[tuple[str, str]]) -> None:
        keys = [[{"text": label, "callback_data": data} for label, data in buttons]]
        await self._call(
            token,
            "sendMessage",
            {"chat_id": chat_id, "text": text[:4000], "reply_markup": {"inline_keyboard": keys}},
        )

    async def button_presses(self, token: str, offset: int) -> tuple[list[ButtonPress], int]:
        """Button presses since `offset`, and the offset to use next time."""
        presses: list[ButtonPress] = []
        for update in await self._call(token, "getUpdates", {"offset": offset} if offset else {}) or []:
            query = update.get("callback_query")
            if query:
                # In a private chat the person's id is the chat's id.
                presses.append(
                    ButtonPress(
                        str(query.get("id")),
                        str((query.get("from") or {}).get("id")),
                        str(query.get("data") or ""),
                    )
                )
                offset = max(offset, int(update.get("update_id", 0)) + 1)
        return presses, offset

    async def answer(self, token: str, press_id: str, text: str) -> None:
        await self._call(token, "answerCallbackQuery", {"callback_query_id": press_id, "text": text})


class Notifier:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], telegram: Telegram | None = None
    ) -> None:
        self.sessions = sessions
        self.telegram = telegram or Telegram()
        self._queue: asyncio.Queue[_Event] = asyncio.Queue(maxsize=_QUEUE_LIMIT)
        self._last_clean: datetime | None = None
        self._config: TelegramConfig | None = None  # last one read, for when the database is down

    def use(self, config: TelegramConfig) -> None:
        """Settings just changed, also for alerts sent while the database is down."""
        self._config = config

    def notify(self, kind: AlertKind, message: str, key: str | None = None) -> None:
        """Never blocks and never fails. With a key, the same event is told only once."""
        try:
            self._queue.put_nowait(_Event(kind, message, key, datetime.now(UTC)))
        except asyncio.QueueFull:
            logger.error("Alert dropped, too many are waiting: %s", message)

    async def run(self) -> None:
        while True:
            try:
                event = await asyncio.wait_for(self._queue.get(), timeout=60.0)
            except TimeoutError:
                event = None
            try:
                if event is not None:
                    await self._save(event)
                await self.deliver()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - alerts must keep going
                logger.error("Alerts are failing: %s", exc.__class__.__name__)
                if event is not None:
                    await self._send_unsaved(event)

    async def drain(self) -> None:
        """Save and send everything waiting now."""
        while not self._queue.empty():
            await self._save(self._queue.get_nowait())
        await self.deliver()

    async def _save(self, event: _Event) -> None:
        async with self.sessions() as session:
            session.add(
                AlertModel(at=event.at, kind=event.kind, message=event.message, dedup_key=event.key)
            )
            try:
                await session.commit()
            except IntegrityError:  # already told
                await session.rollback()

    async def _send_unsaved(self, event: _Event) -> None:
        """The database is down, which is when a risk alert matters most."""
        if event.kind == "RISK" and self._config is not None and not self._config.paused:
            await self._send(self._config, event.message)

    async def _send(self, config: TelegramConfig, message: str) -> str:
        """SENT if anyone got it, FAILED if Telegram refused, PENDING if it was unreachable."""
        result = "FAILED"
        for chat_id in config.chats:
            try:
                await self.telegram.send(config.token, chat_id, message)
                result = "SENT"
            except TelegramUnreachable as exc:
                logger.warning("%s", exc)
                if result != "SENT":
                    return "PENDING"
            except TelegramError as exc:  # one person blocking the bot must not stop the others
                logger.warning("%s", exc)
        return result

    async def deliver(self) -> None:
        now = datetime.now(UTC)
        async with self.sessions() as session:
            if self._last_clean is None or now - self._last_clean > timedelta(days=1):
                self._last_clean = now
                await session.execute(
                    delete(AlertModel).where(AlertModel.at < now - timedelta(days=_KEEP_DAYS))
                )
                await session.commit()
            waiting = (
                await session.scalars(
                    select(AlertModel).where(AlertModel.delivery == "PENDING").order_by(AlertModel.at)
                )
            ).all()
            if not waiting:
                return
            config = self._config = await load_config(session)
            for alert in waiting:
                at = alert.at if alert.at.tzinfo else alert.at.replace(tzinfo=UTC)
                if config.paused or not config.token or not config.chats or alert.kind in config.muted:
                    alert.delivery = "OFF"
                elif now - at > _RETRY_FOR:
                    alert.delivery = "FAILED"
                else:
                    alert.delivery = await self._send(config, alert.message)
                await session.commit()
                if alert.delivery == "PENDING":
                    return  # tried again within a minute, in order
