"""A second person's yes on Telegram before a large live order goes out.

An approval covers exactly the contracts, sides and lots that were asked for, once, for ten
minutes. It never places the order: the trader still presses the button.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApprovalModel
from app.schemas.domain import BatchOrderRequest
from app.services.notifier import Notifier, TelegramError, load_config

logger = logging.getLogger(__name__)

VALID_FOR = timedelta(minutes=10)
_POLL_EVERY_S = 2.0


class ApprovalError(RuntimeError):
    """The order can't go out yet; the text says why."""


def fingerprint(req: BatchOrderRequest) -> str:
    legs = sorted(f"{leg.contract_id}|{leg.side}|{leg.lots}" for leg in req.legs)
    return hashlib.sha256("\n".join((req.action, *legs)).encode()).hexdigest()


class Approvals:
    def __init__(self, notifier: Notifier) -> None:
        self._notifier = notifier
        self._offset = 0
        self._polled = 0.0
        self._lock = asyncio.Lock()

    async def latest(self, session: AsyncSession) -> ApprovalModel | None:
        await self.collect(session)
        return await self._newest(session)

    @staticmethod
    async def _newest(session: AsyncSession, mark: str | None = None) -> ApprovalModel | None:
        stmt = select(ApprovalModel).where(
            ApprovalModel.created_at >= datetime.now(UTC) - VALID_FOR, ApprovalModel.status != "USED"
        )
        if mark is not None:
            stmt = stmt.where(ApprovalModel.fingerprint == mark)
        return (await session.scalars(stmt.order_by(ApprovalModel.created_at.desc()).limit(1))).first()

    async def require(self, session: AsyncSession, req: BatchOrderRequest, summary: str) -> None:
        """Return when this exact order was approved. Otherwise ask, and raise ApprovalError."""
        config = await load_config(session)
        name = config.chats.get(config.approver or "")
        if not config.token or config.approver is None or name is None:
            raise ApprovalError(
                "your rules ask for a second person's approval, but nobody is set up to give it. "
                "Choose an approver under Alerts"
            )
        await self.collect(session)
        mark = fingerprint(req)
        row = await self._newest(session, mark)
        if row is not None and row.status == "APPROVED":
            row.status = "USED"
            await session.commit()
            return
        if row is not None and row.status == "REJECTED":
            raise ApprovalError(f"{name} said no to this order")
        if row is None:
            row = ApprovalModel(fingerprint=mark, summary=summary, approver=name, status="PENDING")
            session.add(row)
            await session.flush()
            try:
                await self._notifier.telegram.ask(
                    config.token,
                    config.approver,
                    f"Approve this real-money order?\n\n{summary}\n\nValid for 10 minutes.",
                    [("Approve", f"yes:{row.id}"), ("Reject", f"no:{row.id}")],
                )
            except TelegramError as exc:
                await session.rollback()
                raise ApprovalError(f"{name} could not be asked. {exc}") from exc
            await session.commit()
        raise ApprovalError(f"it is waiting for {name}'s approval on Telegram. Once approved, confirm again")

    async def collect(self, session: AsyncSession) -> None:
        """Read button presses from Telegram, if anything is waiting for one."""
        async with self._lock:
            waiting = await session.scalar(
                select(ApprovalModel.id).where(
                    ApprovalModel.status == "PENDING",
                    ApprovalModel.created_at >= datetime.now(UTC) - VALID_FOR,
                )
            )
            if waiting is None or time.monotonic() - self._polled < _POLL_EVERY_S:
                return
            self._polled = time.monotonic()
            config = await load_config(session)
            if not config.token:
                return
            telegram = self._notifier.telegram
            try:
                presses, self._offset = await telegram.button_presses(config.token, self._offset)
            except TelegramError as exc:
                logger.warning("Could not read approvals: %s", exc)
                return
            for press in presses:
                answer = await self._decide(session, press.chat_id, press.data, config.approver)
                await session.commit()
                try:
                    await telegram.answer(config.token, press.id, answer)
                except TelegramError as exc:
                    logger.warning("%s", exc)

    @staticmethod
    async def _decide(session: AsyncSession, chat_id: str, data: str, approver: str | None) -> str:
        verdict, _, ref = data.partition(":")
        rows = await session.scalars(select(ApprovalModel).where(ApprovalModel.status == "PENDING"))
        row = next((r for r in rows if str(r.id) == ref), None)
        if row is None:
            return "This request was already answered or has expired."
        if chat_id != approver or verdict not in ("yes", "no"):
            return "Only the chosen approver can answer this."
        created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
        if datetime.now(UTC) - created > VALID_FOR:
            return "This request has expired."
        row.status = "APPROVED" if verdict == "yes" else "REJECTED"
        row.decided_at = datetime.now(UTC)
        return "Approved." if verdict == "yes" else "Rejected."
