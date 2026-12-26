"""Extra Dhan accounts that copy the trades of the main one.

Rules this module keeps, because real money depends on them:
- The main account behaves exactly as if there were no others. A copy never delays or fails it.
- Only a trade the user just placed is copied, only to the accounts named with it, and real orders
  need a separate switch per account. Nothing here starts a trade by itself.
- A new trade is copied after the main account's order went through. An exit goes out at once to
  every account that still holds the copied trade, whatever happens to the main one.
- An exit never closes more than this app opened, so the owner's own trades are left alone. Only a
  stop closes everything, exactly like the main account's kill switch.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.calendar import IST, expiry_settlement_datetime, get_instrument_spec
from app.core.contracts import contract_name, parse_contract_id
from app.core.security import redact_secrets
from app.db.models import (
    BrokerAccountModel,
    BrokerCredentialModel,
    LiveOrderModel,
    RiskConfigModel,
    VirtualOrderModel,
)
from app.providers.base import ExecutionProvider, MarginProvider, MarketDataProvider
from app.providers.dhan_broker import (
    EXIT_ACTIONS,
    WORKING_STATUSES,
    DhanBrokerError,
    DhanExecutionProvider,
)
from app.providers.virtual_broker import VirtualSimulatorBroker
from app.schemas.domain import (
    AccountCopySchema,
    AccountPositionSchema,
    AccountPositionsSchema,
    BatchOrderRequest,
    BrokerAccountCreate,
    BrokerAccountSchema,
    BrokerAccountUpdate,
    ExecutionMode,
    ExecutionResultSchema,
    KillSwitchTriggerResponse,
    OrderLegInstruction,
    RiskConfigUpdateRequest,
)
from app.services.dhan_auth import DhanAuthError, DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.risk_guard import RiskGuardService

logger = logging.getLogger(__name__)

MAX_ACCOUNTS = 10
ALL_STOPPED = "Stopped with the main account"
_LIVE_MODES = ("DHAN_LIVE", "LIVE")
_DEAD = ("REJECTED", "UNKNOWN", "CANCELLED", "EXPIRED")

CopyStatus = Literal["DONE", "WAITING", "SKIPPED", "PROBLEM"]
Watch = Callable[[RiskGuardService, DhanExecutionProvider, DhanTokenManager], Awaitable[None]]


class AccountError(ValueError):
    """The request about an account can't be carried out; the text is for the user."""


class _Skip(Exception):
    """Nothing was sent to this account, and the text says why."""


class AccountGuard(RiskGuardService):
    """Loss limit and stop button of one extra account."""

    def __init__(self, main: RiskGuardService, live_allowed: Callable[[], bool], **kwargs: Any) -> None:
        self._main = main
        self._live_allowed = live_allowed
        super().__init__(**kwargs)

    @property
    def active_execution_mode(self) -> ExecutionMode:
        """Follows the main account, but real orders also need this account's own switch."""
        live = self._main.active_execution_mode == "DHAN_LIVE" and self._live_allowed()
        return "DHAN_LIVE" if live else "PAPER_LIVE"

    @active_execution_mode.setter
    def active_execution_mode(self, _: ExecutionMode) -> None:
        """Never set directly."""


@dataclass(slots=True)
class Account:
    id: str
    name: str
    multiplier: Decimal
    copy_trades: bool
    live_orders: bool
    tokens: DhanTokenManager
    guard: AccountGuard = field(init=False)
    broker: DhanExecutionProvider = field(init=False)
    paper: VirtualSimulatorBroker = field(init=False)
    watcher: asyncio.Task[None] | None = None
    last: AccountCopySchema | None = None
    last_at: datetime | None = None
    last_key: UUID | None = None  # the main order it belongs to

    def says(self, status: CopyStatus, message: str = "", lots: int = 0) -> AccountCopySchema:
        return AccountCopySchema(
            account_id=self.id, name=self.name, status=status, message=message, lots=lots
        )


@dataclass(slots=True)
class _Holding:
    """What this app opened in one contract and has not closed."""

    quantity: int = 0  # negative when sold
    average: float = 0.0
    booked_today: float = 0.0
    expired: bool = False  # settled by the exchange, at a price this app doesn't know
    unpriced: bool = False  # Dhan has not told the price of a fill, so there is no result to show

    def add(self, signed: int, known_price: float | None, today: bool) -> None:
        if known_price is None:
            self.unpriced = True
        price = self.average if known_price is None else known_price
        if self.quantity * signed >= 0:
            total = abs(self.quantity) + abs(signed)
            self.average = (self.average * abs(self.quantity) + price * abs(signed)) / total
            self.quantity += signed
            return
        closed = min(abs(signed), abs(self.quantity))
        if today:
            self.booked_today += (price - self.average) * closed * (1 if self.quantity > 0 else -1)
        rest = self.quantity + signed
        if rest * self.quantity < 0:  # went through zero to the other side
            self.average = price
        self.quantity = rest


def _is_live(req: BatchOrderRequest) -> bool:
    return req.trading_mode in _LIVE_MODES


def _expired(contract_id: str, now: datetime) -> bool:
    expiry = parse_contract_id(contract_id).expiry
    return expiry is not None and expiry_settlement_datetime(expiry) <= now


def _went_through(req: BatchOrderRequest, result: ExecutionResultSchema) -> bool:
    """Every leg of the main order was accepted in full, filled or still waiting."""
    fills = [f for f in result.fills if not f.is_parent]
    if any(f.status in _DEAD for f in fills):
        return False
    sent = sum(f.lots for f in fills)
    return sent == sum(leg.lots for leg in req.legs)


def _reason(exc: BaseException) -> str:
    return redact_secrets(str(exc)) or exc.__class__.__name__


class AccountHub:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        main_tokens: DhanTokenManager,
        main_guard: RiskGuardService,
        scrip_master: DhanScripMaster,
        market: MarketDataProvider,
        margin: MarginProvider,
        tell: Callable[[str, str, str | None], None] = lambda kind, message, key: None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._sessions = sessions
        self._main_tokens = main_tokens
        self._main_guard = main_guard
        self._scrip = scrip_master
        self._market = market
        self._margin = margin
        self._tell = tell
        self._http = http_client
        self._watch: Watch | None = None
        self._stops: dict[str, asyncio.Task[AccountCopySchema]] = {}
        self._recent: OrderedDict[UUID, list[AccountCopySchema]] = OrderedDict()
        self.accounts: dict[str, Account] = {}
        main_tokens.check_client = lambda client: self._refuse_taken(None, client)
        main_guard.on_stop = self._stop_all

    # ------------------------------------------------------------ Setting up

    def _build(self, row: BrokerAccountModel) -> Account:
        account = Account(
            id=row.id,
            name=row.name,
            multiplier=Decimal(str(row.lot_multiplier)),
            copy_trades=row.copy_trades,
            live_orders=row.live_orders,
            tokens=DhanTokenManager(slot=f"DHAN:{row.id}"),
        )
        account.tokens.check_client = lambda client: self._refuse_taken(account, client)
        account.guard = AccountGuard(
            main=self._main_guard,
            live_allowed=lambda: account.live_orders,
            token_manager=account.tokens,
            market_provider=self._market,
            margin_provider=self._margin,
            http_client=self._http,
            account_id=row.id,
        )
        account.guard.on_kill = lambda result: self._told_stop(account, result)
        account.broker = DhanExecutionProvider(
            token_manager=account.tokens,
            scrip_master=self._scrip,
            market_provider=self._market,
            risk_guard=account.guard,
            http_client=self._http,
            account_id=row.id,
        )
        account.paper = VirtualSimulatorBroker(self._market, account_id=row.id)
        return account

    def _refuse_taken(self, account: Account | None, client_id: str) -> None:
        """One Dhan login per account, and an account never changes owner by a wrong paste."""
        if account is not None:
            known = account.tokens.client_id
            if known and known != client_id:
                raise DhanAuthError(
                    f"This token belongs to a different Dhan account than {account.name}'s. Nothing was changed."
                )
            if self._main_tokens.client_id == client_id:
                raise DhanAuthError("This is the main account's login. Use the other person's own token.")
        for other in self.accounts.values():
            if other is not account and other.tokens.client_id == client_id:
                raise DhanAuthError(f"This Dhan account is already added as {other.name}.")

    async def load(self, session: AsyncSession) -> None:
        rows = await session.scalars(select(BrokerAccountModel).order_by(BrokerAccountModel.created_at))
        for row in rows.all():
            account = self._build(row)
            await account.tokens.load_on_startup(session)
            await account.guard.load_or_init(session)
            await account.guard.refresh_live_armed(session)
            self.accounts[account.id] = account

    def start(self, watch: Watch) -> None:
        """Begin watching every account's loss limit, including accounts added later."""
        self._watch = watch
        for account in self.accounts.values():
            self._start_watcher(account)

    def _start_watcher(self, account: Account) -> None:
        if self._watch is not None and account.watcher is None:
            account.watcher = asyncio.create_task(
                self._watch(account.guard, account.broker, account.tokens)  # type: ignore[arg-type]
            )

    async def close(self) -> None:
        tasks = [a.watcher for a in self.accounts.values() if a.watcher is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def get(self, account_id: str) -> Account:
        account = self.accounts.get(account_id)
        if account is None:
            raise AccountError("That account no longer exists.")
        return account

    def _check_name(self, name: str, but: Account | None = None) -> str:
        name = name.strip()
        if not name:
            raise AccountError("Give the account a name.")
        if any(a is not but and a.name.lower() == name.lower() for a in self.accounts.values()):
            raise AccountError(f"There is already an account called {name}.")
        return name

    async def add(self, session: AsyncSession, req: BrokerAccountCreate) -> Account:
        if len(self.accounts) >= MAX_ACCOUNTS:
            raise AccountError(f"You can add up to {MAX_ACCOUNTS} accounts.")
        row = BrokerAccountModel(
            id=uuid.uuid4().hex[:12],
            name=self._check_name(req.name),
            lot_multiplier=req.lot_multiplier,
            copy_trades=True,
            live_orders=False,
        )
        account = self._build(row)
        main = self._main_guard
        for limit in ("daily_max_loss_inr", "max_lots_per_order", "max_open_lots", "max_daily_trades"):
            setattr(account.guard, limit, getattr(main, limit))
        account.guard.daily_kill_switch_active = main.daily_kill_switch_active
        account.guard.kill_switch_reason = ALL_STOPPED if main.daily_kill_switch_active else None
        session.add(row)
        await account.guard.load_or_init(session)
        self.accounts[account.id] = account
        self._start_watcher(account)
        return account

    async def update(self, session: AsyncSession, account: Account, req: BrokerAccountUpdate) -> None:
        if req.live_orders and not account.live_orders:
            if not req.confirmed:
                raise AccountError("Confirm that real orders may be sent to this account.")
            if not account.tokens.has_live_credentials():
                raise AccountError(f"Connect {account.name}'s Dhan account first.")
        per_order = req.max_lots_per_order or account.guard.max_lots_per_order
        if per_order > (req.max_open_lots or account.guard.max_open_lots):
            raise AccountError("Lots per order can't be more than the lots that may be open.")
        row = await session.get(BrokerAccountModel, account.id)
        if row is None:
            raise AccountError("That account no longer exists.")
        if req.name is not None:
            row.name = self._check_name(req.name, but=account)
        if req.lot_multiplier is not None:
            row.lot_multiplier = req.lot_multiplier
        if req.copy_trades is not None:
            row.copy_trades = req.copy_trades
        if req.live_orders is not None:
            row.live_orders = req.live_orders
        await session.commit()
        account.name, account.multiplier = row.name, Decimal(str(row.lot_multiplier))
        account.copy_trades, account.live_orders = row.copy_trades, row.live_orders
        await account.guard.update_config(
            session,
            RiskConfigUpdateRequest(
                daily_max_loss_inr=req.daily_max_loss_inr,
                max_lots_per_order=req.max_lots_per_order,
                max_open_lots=req.max_open_lots,
            ),
        )

    async def remove(self, session: AsyncSession, account: Account) -> None:
        """Forget the account and its token. Its past orders stay in the order log."""
        held = {c for c, h in (await self._holdings(session, account.id, live=True)).items() if h.quantity}
        if held and account.tokens.has_live_credentials():
            held &= {c for c, quantity in (await self._at_dhan(account)).items() if quantity}
        if held or await account.broker.has_unsettled_orders(session, "LIVE"):
            raise AccountError(
                f"{account.name} still has real trades placed from here. Close them first, so the loss "
                "limit keeps watching them until then."
            )
        for table, key in (
            (BrokerCredentialModel, BrokerCredentialModel.broker == account.tokens.slot),
            (RiskConfigModel, RiskConfigModel.id == f"acct:{account.id}"),
            (BrokerAccountModel, BrokerAccountModel.id == account.id),
        ):
            await session.execute(delete(table).where(key))
        await session.commit()
        self.accounts.pop(account.id, None)
        if account.watcher is not None:
            account.watcher.cancel()

    async def refresh_waiting(self) -> None:
        """See whether the copies that were waiting at Dhan have filled since."""
        waiting = {a.last_key for a in self.accounts.values() if a.last is not None and a.last.status == "WAITING"}
        for key in waiting:
            if key is not None:
                await self.report(key)

    def describe(self, account: Account) -> BrokerAccountSchema:
        guard = account.guard
        return BrokerAccountSchema(
            id=account.id,
            name=account.name,
            lot_multiplier=float(account.multiplier),
            copy_trades=account.copy_trades,
            live_orders=account.live_orders,
            dhan=account.tokens.get_status(),
            daily_max_loss_inr=guard.daily_max_loss_inr,
            max_lots_per_order=guard.max_lots_per_order,
            max_open_lots=guard.max_open_lots,
            stopped=guard.daily_kill_switch_active,
            stop_reason=guard.kill_switch_reason,
            exit_incomplete=guard.exit_incomplete,
            loss_limit_on=guard.live_armed,
            net_mtm_inr=round(guard.last_net_mtm_inr, 2) if guard.live_armed else None,
            warning=guard.breaker_error,
            last_copy=account.last,
            last_copy_at=account.last_at,
        )

    # --------------------------------------------------------- Copying trades

    @staticmethod
    def _copy_key(key: UUID, account_id: str) -> UUID:
        return uuid.uuid5(key, f"account:{account_id}")

    async def execute(
        self, session: AsyncSession, req: BatchOrderRequest, key: UUID, main: ExecutionProvider
    ) -> ExecutionResultSchema:
        """Place the main account's order, and the same trade in the other accounts."""
        if not self.accounts or req.trading_mode not in ("PAPER_LIVE", *_LIVE_MODES):
            return await main.execute_orders(session, req, key)
        if await self._seen(session, key):  # the same request again: report, never send again
            result = await main.execute_orders(session, req, key)
            result.accounts = await self.report(key)
            return result

        if req.action in EXIT_ACTIONS:
            ours = await self._holdings(
                session, None, _is_live(req), wanted_only={leg.contract_id for leg in req.legs}
            )
            copies = asyncio.gather(
                *(self._copy(a, key, self._exit(a, req, key, ours)) for a in self.accounts.values())
            )
            try:
                result = await main.execute_orders(session, req, key)
            except Exception as exc:
                done = self._remember(key, await copies)
                if done and isinstance(exc, (RuntimeError, ValueError)):
                    exc.args = (f"{exc} Other accounts: {self._sentence(done)}",)
                raise
            result.accounts = self._remember(key, await copies)
            return result

        result = await main.execute_orders(session, req, key)
        chosen = [a for i in dict.fromkeys(req.account_ids) if (a := self.accounts.get(i)) is not None]
        if req.action != "OPEN_LEGS" or not chosen:
            return result
        if _went_through(req, result):
            done = await asyncio.gather(*(self._copy(a, key, self._open(a, req, key)) for a in chosen))
        else:
            why = "Not copied, because the main account's order did not go through completely."
            done = [a.says("PROBLEM", why) for a in chosen]
        result.accounts = self._remember(key, done)
        return result

    async def _seen(self, session: AsyncSession, key: UUID) -> bool:
        for model in (VirtualOrderModel, LiveOrderModel):
            found = await session.execute(select(model.id).where(model.idempotency_key == key))
            if found.scalar_one_or_none() is not None:
                return True
        return False

    async def _copy(
        self, account: Account, key: UUID, work: Awaitable[AccountCopySchema]
    ) -> AccountCopySchema | None:
        """One account's share. Whatever goes wrong here stays here."""
        try:
            result = await work
        except _Skip as exc:
            if not str(exc):
                return None  # this trade has nothing to do with the account
            result = account.says("SKIPPED", str(exc))
        except Exception as exc:
            if not isinstance(exc, (RuntimeError, ValueError)):
                logger.exception("Copying to an account failed")
            result = account.says("PROBLEM", _reason(exc))
        account.last, account.last_at, account.last_key = result, datetime.now(UTC), key
        if result.status == "PROBLEM":
            self._tell("ORDERS", f"⚠️ {account.name}: {result.message}", f"copy:{key}:{account.id}")
        return result

    async def _open(self, account: Account, req: BatchOrderRequest, key: UUID) -> AccountCopySchema:
        live = _is_live(req)
        if live and not account.live_orders:
            raise _Skip("Real orders are switched off for this account.")
        if live and account.tokens.client_id == self._main_tokens.client_id:
            raise _Skip("This is the same Dhan account as the main one.")
        legs = []
        for leg in req.legs:
            lots = leg.lots * account.multiplier
            if lots != int(lots) or lots < 1:
                # Rounding one leg and not another would leave part of the trade unprotected.
                raise _Skip(f"{account.multiplier.normalize():f}x of {leg.lots} lot(s) is not a whole number of lots.")
            legs.append(leg.model_copy(update={"lots": int(lots)}))
        return await self._send(account, req, legs, key)

    async def _send(
        self, account: Account, req: BatchOrderRequest, legs: list[OrderLegInstruction], key: UUID
    ) -> AccountCopySchema:
        own = self._copy_key(key, account.id)
        copy = req.model_copy(
            update={"idempotency_key": own, "parent_order_id": None, "account_ids": [], "legs": legs}
        )
        async with self._sessions() as session:
            if _is_live(req):
                result = await account.broker.execute_orders(session, copy, own)
            else:
                await account.guard.validate_paper_trade(copy)
                result = await account.paper.execute_orders(session, copy, own)
        return self._outcome(account, result, sum(leg.lots for leg in legs))

    @staticmethod
    def _outcome(
        account: Account, result: ExecutionResultSchema, asked: int | None = None
    ) -> AccountCopySchema:
        fills = [f for f in result.fills if not f.is_parent]
        lots = sum(f.lots * f.filled_qty // max(1, f.quantity) for f in fills)
        if result.complete:
            return account.says("DONE", lots=lots)
        all_sent = asked is None or sum(f.lots for f in fills) == asked
        waiting = all_sent and all(f.status in WORKING_STATUSES or f.status == "TRADED" for f in fills)
        return account.says("WAITING" if waiting else "PROBLEM", result.message or "", lots)

    async def _exit(
        self, account: Account, req: BatchOrderRequest, key: UUID, ours: dict[str, _Holding]
    ) -> AccountCopySchema:
        """Close the same share of the copied trade as the main account closes of its own."""
        live = _is_live(req)
        wanted: dict[tuple[str, str], OrderLegInstruction] = {}
        for leg in req.legs:
            seen = wanted.get((leg.contract_id, leg.side))
            wanted[leg.contract_id, leg.side] = (
                leg if seen is None else seen.model_copy(update={"lots": seen.lots + leg.lots})
            )
        async with self._sessions() as session:
            held = await self._holdings(session, account.id, live, wanted_only={c for c, _ in wanted})
            stray = await self._working(session, account, wanted) if live else []
            if not stray and not any(h.quantity for h in held.values()):
                raise _Skip("")
            problems: list[str] = []
            if live:
                # An entry still waiting would open the trade after everyone has left it.
                for row in stray:
                    try:
                        await account.broker.cancel_order("LIVE", str(row.broker_order_id))
                    except (DhanBrokerError, DhanAuthError) as exc:
                        problems.append(f"Could not cancel a waiting order: {_reason(exc)}")
                await self._settle(session, account)
                held = await self._holdings(session, account.id, live, wanted_only={c for c, _ in wanted})
                if any(h.quantity for h in held.values()):
                    # The owner may have closed some of it in the Dhan app already.
                    at_dhan = await self._at_dhan(account)
                    for contract_id, h in held.items():
                        real = at_dhan.get(contract_id, 0)
                        same_way = real if real * h.quantity > 0 else 0
                        h.quantity = min(h.quantity, same_way, key=abs)
        legs = []
        for (contract_id, side), leg in wanted.items():
            sign = 1 if side == "SELL" else -1  # selling closes what was bought
            mine = held.get(contract_id, _Holding())
            size = leg.lot_size or get_instrument_spec(
                (c := parse_contract_id(contract_id)).symbol, c.expiry
            ).lot_size
            have = mine.quantity * sign // size
            if have <= 0:
                continue
            main_has = ours.get(contract_id, _Holding()).quantity * sign / size
            if main_has > 0:
                lots = math.ceil(have * min(1.0, leg.lots / main_has) - 1e-9)
            else:  # the main account's trade was not opened here
                lots = math.ceil(leg.lots * account.multiplier)
            legs.append(
                leg.model_copy(
                    update={
                        "lots": min(have, lots),
                        "entry_price": None if mine.unpriced else Decimal(f"{mine.average:.2f}"),
                    }
                )
            )
        if not legs:
            if problems:
                raise AccountError(" ".join(problems))
            return account.says("DONE", "Its waiting order was cancelled." if stray else "Already closed.")
        result = await self._send(account, req, legs, key)
        if problems:
            result.status, result.message = "PROBLEM", " ".join([result.message, *problems]).strip()
        return result

    async def _working(
        self, session: AsyncSession, account: Account, wanted: Iterable[tuple[str, str]]
    ) -> list[LiveOrderModel]:
        """Entries of this account in these contracts that could still fill."""
        entry_sides = {(c, "BUY" if side == "SELL" else "SELL") for c, side in wanted}
        rows = await session.scalars(
            select(LiveOrderModel).where(
                LiveOrderModel.account_id == account.id,
                LiveOrderModel.environment == "LIVE",
                LiveOrderModel.action.not_in(tuple(EXIT_ACTIONS)),
                LiveOrderModel.contract_id.in_({c for c, _ in entry_sides}),
                LiveOrderModel.broker_order_id.is_not(None),
                LiveOrderModel.status.in_(tuple(WORKING_STATUSES)),
            )
        )
        return [r for r in rows.all() if (r.contract_id, r.side) in entry_sides]

    @staticmethod
    async def _at_dhan(account: Account) -> dict[str, int]:
        """Net quantity per contract in the whole Dhan account."""
        real: dict[str, int] = {}
        for position in await account.broker.fetch_positions("LIVE"):
            if position.contract_id is not None:
                real[position.contract_id] = real.get(position.contract_id, 0) + position.net_qty
        return real

    async def _settle(self, session: AsyncSession, account: Account) -> None:
        """Bring our record of this account's orders up to date before counting what it holds."""
        if not await account.broker.has_unsettled_orders(session, "LIVE"):
            return
        with contextlib.suppress(DhanBrokerError, DhanAuthError):
            await account.broker.reconcile_orders(session, "LIVE")

    async def _holdings(
        self,
        session: AsyncSession,
        account_id: str | None,
        live: bool,
        wanted_only: set[str] | None = None,
    ) -> dict[str, _Holding]:
        """What was opened through this app and not closed again, per contract."""
        now = datetime.now(IST)
        if live:
            model: Any = LiveOrderModel
            stmt = select(model).where(model.environment == "LIVE", model.filled_qty > 0)
        else:
            model = VirtualOrderModel
            stmt = select(model).where(
                model.trading_mode == "PAPER_LIVE", model.slice_index == 0, model.status == "FILLED"
            )
        stmt = stmt.where(model.account_id == account_id).order_by(model.executed_at, model.created_at)
        if wanted_only is not None:
            stmt = stmt.where(model.contract_id.in_(wanted_only))
        held: dict[str, _Holding] = {}
        for row in (await session.scalars(stmt)).all():
            if live and row.metadata_json.get("is_parent"):
                continue
            quantity = row.filled_qty if live else row.quantity
            # Paper fills outside market hours carry the last market time, so use when it was placed.
            at = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
            held.setdefault(row.contract_id, _Holding()).add(
                quantity if row.side == "BUY" else -quantity,
                float(row.fill_price) if row.fill_price else None,
                at.astimezone(IST).date() == now.date(),
            )
        for contract_id, h in held.items():
            if h.quantity and _expired(contract_id, now):
                h.quantity, h.expired = 0, parse_contract_id(contract_id).expiry == now.date()
        return held

    # ------------------------------------------------ Following the main order

    async def follow(
        self, session: AsyncSession, order_id: str, price: Decimal | None, quantity: int | None
    ) -> list[AccountCopySchema]:
        """The main account cancelled (no price) or changed an order: do the same with its copies."""
        if not self.accounts:
            return []
        row = await session.scalar(
            select(LiveOrderModel).where(
                LiveOrderModel.account_id.is_(None), LiveOrderModel.broker_order_id == order_id
            )
        )
        if row is None:
            return []
        key = UUID(str(row.metadata_json["batch_idempotency_key"]))
        done = await asyncio.gather(
            *(self._copy(a, uuid.uuid4(), self._follow(a, row, key, price, quantity)) for a in self.accounts.values())
        )
        return [d for d in done if d is not None]

    async def _follow(
        self, account: Account, main: LiveOrderModel, key: UUID, price: Decimal | None, quantity: int | None
    ) -> AccountCopySchema:
        own = self._copy_key(key, account.id)
        async with self._sessions() as session:
            rows = await session.scalars(
                select(LiveOrderModel).where(
                    LiveOrderModel.account_id == account.id,
                    LiveOrderModel.contract_id == main.contract_id,
                    LiveOrderModel.side == main.side,
                    LiveOrderModel.broker_order_id.is_not(None),
                    LiveOrderModel.status.in_(tuple(WORKING_STATUSES)),
                )
            )
            mine = [r for r in rows.all() if r.metadata_json.get("batch_idempotency_key") == str(own)]
            if all(r.total_slices == main.total_slices for r in mine):
                mine = [r for r in mine if r.slice_index == main.slice_index]
            if not mine:
                raise _Skip("")
            for row in mine:
                if price is None:
                    await account.broker.cancel_order("LIVE", str(row.broker_order_id))
                    continue
                size = row.quantity // max(1, row.lots)
                smaller = None
                if quantity is not None and quantity < main.quantity:
                    smaller = max(size, row.quantity * quantity // main.quantity // size * size)
                await account.broker.modify_order("LIVE", str(row.broker_order_id), price, smaller)
            await self._settle(session, account)
        return account.says("DONE", "Waiting order cancelled." if price is None else "Waiting order changed.")

    # ---------------------------------------------------------------- Results

    def _remember(self, key: UUID, done: Iterable[AccountCopySchema | None]) -> list[AccountCopySchema]:
        results = [d for d in done if d is not None]
        self._recent[key] = results
        while len(self._recent) > 200:
            self._recent.popitem(last=False)
        return results

    @staticmethod
    def _sentence(done: list[AccountCopySchema]) -> str:
        words = {"DONE": "done", "WAITING": "waiting at Dhan", "SKIPPED": "not sent", "PROBLEM": "problem"}
        return "; ".join(
            f"{d.name} {words[d.status]}{f' ({d.message})' if d.message else ''}" for d in done
        ) + "."

    async def report(self, key: UUID) -> list[AccountCopySchema]:
        """What the other accounts did with one order. Never sends anything."""
        known = {d.account_id: d for d in self._recent.get(key, [])}
        for account in list(self.accounts.values()):
            before = known.get(account.id)
            if before is not None and before.status != "WAITING":
                continue
            own = self._copy_key(key, account.id)
            async with self._sessions() as session:
                paper = await session.scalar(
                    select(VirtualOrderModel).where(VirtualOrderModel.idempotency_key == own)
                )
                if paper is not None and "cached_result" in paper.metadata_json:
                    result = ExecutionResultSchema.model_validate(paper.metadata_json["cached_result"])
                else:
                    found = await account.broker.batch_status(session, own)
                    if found is None:
                        continue
                    result = found
            known[account.id] = self._outcome(account, result)
            if before is not None and account.last is before:
                account.last = known[account.id]
        return self._remember(key, known.values())

    async def positions(self, account: Account, live: bool) -> AccountPositionsSchema:
        """Trades copied by this app, valued at real prices only."""
        async with self._sessions() as session:
            if live:
                await self._settle(session, account)
            held = await self._holdings(session, account.id, live)
        open_now = {c: h for c, h in held.items() if h.quantity}
        quotes = await self._market.get_contract_quotes(list(open_now)) if open_now else {}
        rows = []
        for contract_id, h in open_now.items():
            contract = parse_contract_id(contract_id)
            quote = quotes.get(contract_id)
            ltp = quote.ltp if quote is not None and quote.ltp > 0 else None
            rows.append(
                AccountPositionSchema(
                    contract_id=contract_id,
                    name=contract_name(contract_id),
                    lots=int(h.quantity / get_instrument_spec(contract.symbol, contract.expiry).lot_size),
                    average_price=None if h.unpriced else round(h.average, 2),
                    ltp=ltp,
                    pnl=round((ltp - h.average) * h.quantity, 2) if ltp is not None and not h.unpriced else None,
                )
            )
        pnl = [r.pnl for r in rows if r.pnl is not None]
        expired = sum(h.expired for h in held.values())
        notes = []
        if expired:
            notes.append(f"{expired} trade(s) expired today. Their result is not counted here.")
        if any(h.unpriced for h in held.values()):
            notes.append("Dhan has not reported the price of every fill, so the result is not complete.")
        return AccountPositionsSchema(
            account_id=account.id,
            live=live,
            positions=rows,
            open_pnl=round(sum(pnl), 2) if len(pnl) == len(rows) else None,
            booked_today=round(sum(h.booked_today for h in held.values()), 2),
            note=" ".join(notes) or None,
        )

    async def close_copied(self, account: Account, live: bool) -> AccountCopySchema:
        """Close only what this app opened in one account."""
        async with self._sessions() as session:
            held = await self._holdings(session, account.id, live)
        legs = [
            OrderLegInstruction(
                leg_id=contract_id,
                contract_id=contract_id,
                side="SELL" if h.quantity > 0 else "BUY",
                lots=abs(h.quantity) // get_instrument_spec((c := parse_contract_id(contract_id)).symbol, c.expiry).lot_size,
            )
            for contract_id, h in held.items()
            if h.quantity
        ]
        if not legs:
            raise AccountError(f"{account.name} has no copied trades open.")
        req = BatchOrderRequest(
            trading_mode="DHAN_LIVE" if live else "PAPER_LIVE", action="SQUARE_OFF_ALL", legs=legs
        )
        key = uuid.uuid4()
        # Its own holding is the measure here, so "all of it" is closed.
        done = await self._copy(account, key, self._exit(account, req, key, held))
        assert done is not None
        return done

    # --------------------------------------------------------------- Stopping

    def _stop_all(self, reason: str) -> None:
        """The main account was stopped: block and close every other account too, at once."""
        for account in self.accounts.values():
            guard = account.guard
            why = f"{ALL_STOPPED}: {reason}"
            if guard.daily_kill_switch_active and guard.kill_switch_reason:
                why = guard.kill_switch_reason
            guard.daily_kill_switch_active = True  # nothing new goes out from this instant
            running = self._stops.get(account.id)
            if running is None or running.done():
                self._stops[account.id] = asyncio.create_task(self._stop(account, why))

    async def _stop(self, account: Account, reason: str) -> AccountCopySchema:
        try:
            async with self._sessions() as session:
                result = await account.guard.trigger_kill_switch(session, reason=reason)
        except Exception as exc:
            logger.exception("Stopping an account failed")
            account.guard.exit_incomplete = account.guard.live_armed  # its watcher tries again
            return account.says("PROBLEM", _reason(exc))
        if not result.environments:
            return account.says("DONE", "New orders are blocked. There were no real trades to close.")
        if result.flat:
            return account.says("DONE", "Everything is closed.")
        return account.says("PROBLEM", " ".join(result.errors) or "Not everything is closed yet.")

    async def stop(self, account: Account) -> AccountCopySchema:
        return await self._stop(account, f"Stopped by you ({account.name})")

    async def stopped(self) -> list[AccountCopySchema]:
        """How closing the other accounts went, once it is done."""
        running = [t for i, t in self._stops.items() if i in self.accounts]
        return list(await asyncio.gather(*running)) if running else []

    async def unlock_all(self, session: AsyncSession) -> None:
        """Unlocking the main account also frees those that were stopped with it, and only those."""
        for account in self.accounts.values():
            if (account.guard.kill_switch_reason or "").startswith(ALL_STOPPED):
                await account.guard.unlock_kill_switch(session, "UNLOCK")

    def _told_stop(self, account: Account, result: KillSwitchTriggerResponse) -> None:
        if not result.environments:
            return
        ending = "Everything is closed." if result.flat else " ".join(result.errors) or "Check the Dhan app now."
        self._tell(
            "RISK",
            f"🛑 {account.name} is stopped: {result.reason}. {ending}",
            f"kill:{account.id}:{result.triggered_at:%Y%m%d%H%M%S%f}:{result.flat}",
        )

    # ----------------------------------------------------------------- Tokens

    async def renew_all(self, session: AsyncSession) -> list[AccountCopySchema]:
        """Extend every login by a day, the main one included. Expired ones need a new token."""
        done = []
        try:
            await self._main_tokens.renew_active_token(session)
            done.append(AccountCopySchema(account_id="", name="Main account", status="DONE"))
        except DhanAuthError as exc:
            done.append(
                AccountCopySchema(account_id="", name="Main account", status="PROBLEM", message=str(exc))
            )
        for account in self.accounts.values():
            if account.tokens.client_id is None:
                done.append(account.says("SKIPPED", "Not connected yet."))
                continue
            try:
                await account.tokens.renew_active_token(session)
                done.append(account.says("DONE"))
            except DhanAuthError as exc:
                done.append(account.says("PROBLEM", str(exc)))
        return done
