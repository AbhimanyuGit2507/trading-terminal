"""Extra Dhan accounts that copy the trades of the main one.

Rules this module keeps, because real money depends on them:
- The main account behaves exactly as if there were no others. A copy never delays or fails it.
- Only a trade the user just placed is copied, only to the accounts named with it, and real orders
  need a separate switch per account. Nothing here starts a trade by itself.
- A new trade is copied after the main account's order went through. An exit goes out at once to
  every account that still holds the copied trade, whatever happens to the main one.
- One account does one thing at a time, so an exit never overtakes the entry it should close.
- What an account holds is this app's orders checked against Dhan. "Not sure" is reported as a
  problem, never treated as "nothing open".
- An exit never closes more than this app opened, so the owner's own trades are left alone. Only a
  stop closes everything, exactly like the main account's kill switch.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import httpx
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.calendar import IST, get_instrument_spec, trading_ends
from app.core.contracts import contract_name, parse_contract_id
from app.core.security import redact_secrets
from app.db.models import (
    BrokerAccountModel,
    BrokerCredentialModel,
    LiveOrderModel,
    PositionCorrectionModel,
    RiskConfigModel,
    SystemSettingModel,
    VirtualOrderModel,
)
from app.providers.base import ExecutionProvider, MarginProvider, MarketDataProvider
from app.providers.dhan_broker import (
    EXIT_ACTIONS,
    FINAL_STATUSES,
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
from app.services.dhan_login import setting_key
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.risk_guard import NOT_LOADED, RiskGuardService, is_market_hours_ist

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
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # one trade at a time
    left_open: str | None = None  # copies still open although the main account closed them

    def says(self, status: CopyStatus, message: str = "", lots: int = 0) -> AccountCopySchema:
        return AccountCopySchema(
            account_id=self.id, name=self.name, status=status, message=message, lots=lots
        )


@dataclass(slots=True)
class _Holding:
    """What this app opened in one contract and has not closed."""

    quantity: int = 0  # negative when sold
    average: float | None = None  # None while the price of an opening fill is not known
    booked_today: float = 0.0
    incomplete: bool = False  # something closed today at a price this app doesn't know
    expired: bool = False  # settled by the exchange, also at an unknown price

    def add(self, signed: int, price: float | None, today: bool) -> None:
        if self.quantity == 0:
            self.quantity, self.average = signed, price
            return
        if self.quantity * signed > 0:
            total = abs(self.quantity) + abs(signed)
            if self.average is not None and price is not None:
                self.average = (self.average * abs(self.quantity) + price * abs(signed)) / total
            else:
                self.average = None
            self.quantity += signed
            return
        closed = min(abs(signed), abs(self.quantity))
        if today and (price is None or self.average is None):
            self.incomplete = True
        elif today and price is not None and self.average is not None:
            self.booked_today += (price - self.average) * closed * (1 if self.quantity > 0 else -1)
        rest = self.quantity + signed
        if rest * self.quantity < 0:  # went through zero to the other side
            self.average = price
        self.quantity = rest


@dataclass(slots=True)
class _Share:
    """How much of its trade in one contract the main account closes: `part` of `whole`."""

    part: int = 1
    whole: int = 1


@dataclass(frozen=True, slots=True)
class TradeOrders:
    """The main account's orders of one Intraday trade. An exit with these closes only that trade's copies."""

    trade: UUID
    entry: UUID  # shared by trades that were opened together
    exits: tuple[UUID, ...]
    account_ids: tuple[str, ...]
    open_quantity: int  # in the main account, before this exit


def _is_live(req: BatchOrderRequest) -> bool:
    return req.trading_mode in _LIVE_MODES


def _expired(contract_id: str, now: datetime) -> bool:
    contract = parse_contract_id(contract_id)
    return contract.expiry is not None and trading_ends(contract.symbol, contract.expiry) <= now


def _went_through(req: BatchOrderRequest, result: ExecutionResultSchema) -> bool:
    """Every leg of the main order was accepted in full, filled or still waiting."""
    fills = [f for f in result.fills if not f.is_parent]
    if any(f.status in _DEAD for f in fills):
        return False
    sent = sum(f.lots for f in fills)
    return sent == sum(leg.lots for leg in req.legs)


def _lots(contract_id: str, quantity: int) -> int:
    contract = parse_contract_id(contract_id)
    return quantity // get_instrument_spec(contract.symbol, contract.expiry).lot_size


def _same_way(quantity: int, limit: int) -> int:
    """`quantity`, but no more than `limit` in the same direction."""
    return min(quantity, limit, key=abs) if quantity * limit > 0 else 0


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
        main_broker: DhanExecutionProvider,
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
        self._main_broker = main_broker
        self._tasks: set[asyncio.Task[None]] = set()
        self._running: dict[UUID, list[Account]] = {}  # orders whose copies are still being sent
        self._turn = 0
        self._closed_at: dict[str, int] = {}  # contract -> turn in which it was last closed
        self._sync_locks: dict[str | None, asyncio.Lock] = {}
        self._left: dict[tuple[str, str], int] = {}
        self._caretaker: asyncio.Task[None] | None = None
        self.settle_s = 10.0  # Dhan's position list may trail a fill by a moment
        self.confirm_s = 1.0  # wait before asking Dhan again whether a trade is really gone
        self.load_failed = False
        self.main_holds = False  # real trades placed here are open in the main account
        self.accounts: dict[str, Account] = {}
        main_tokens.check_client = lambda client: self._refuse_taken(None, client)
        main_guard.on_stop = self._stop_all
        main_guard.on_kill = self.main_stopped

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
        if account is None and self.main_holds and self._main_tokens.client_id not in (None, client_id):
            raise DhanAuthError(
                "This login belongs to another Dhan account, and real trades of the present one are still open "
                "here. Close them first, or add the other account on the Accounts page. Nothing was changed."
            )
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

    async def load(self) -> None:
        """Read the accounts. If that fails, real trades wait until it has worked."""
        loaded: dict[str, Account] = {}
        try:
            async with self._sessions() as session:
                rows = await session.scalars(
                    select(BrokerAccountModel).order_by(BrokerAccountModel.created_at)
                )
                for row in rows.all():
                    account = self._build(row)
                    await account.tokens.load_on_startup(session)
                    await account.guard.load_or_init(session)
                    await account.guard.refresh_live_armed(session)
                    loaded[account.id] = account
        except (OSError, SQLAlchemyError) as exc:
            self.load_failed = True
            logger.error("Extra accounts could not be loaded: %s", exc.__class__.__name__)
            return
        self.accounts, self.load_failed = loaded, False
        main = self._main_guard
        # That the main settings can't be read yet is no reason to stop watching these losses.
        stopped = main.daily_kill_switch_active and main.kill_switch_reason != NOT_LOADED
        for account in loaded.values():
            if stopped and not account.guard.daily_kill_switch_active:
                account.guard.daily_kill_switch_active = True
                account.guard.kill_switch_reason = ALL_STOPPED
            self._start_watcher(account)

    def check_loaded(self) -> None:
        if self.load_failed:
            raise AccountError(
                "The list of extra accounts could not be read yet. It is tried again every few seconds."
            )

    def start(self, watch: Watch) -> None:
        """Begin watching every account, including accounts added later."""
        self._watch = watch
        for account in self.accounts.values():
            self._start_watcher(account)
        self._caretaker = asyncio.create_task(self._take_care())

    def _start_watcher(self, account: Account) -> None:
        if self._watch is not None and account.watcher is None:
            account.watcher = asyncio.create_task(
                self._watch(account.guard, account.broker, account.tokens)  # type: ignore[arg-type]
            )

    async def close(self) -> None:
        tasks = [a.watcher for a in self.accounts.values() if a.watcher is not None]
        tasks += [t for t in (self._caretaker, *self._tasks) if t is not None]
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
        self.check_loaded()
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
        async with account.lock:
            if account.tokens.has_live_credentials():
                await self._sync(account.id, account.broker)
            held = await self._holdings(session, account.id, live=True)
            if any(h.quantity for h in held.values()) or await account.broker.has_unsettled_orders(session, "LIVE"):
                raise AccountError(
                    f"{account.name} still has real trades placed from here. Close them first, so the loss "
                    "limit keeps watching them until then."
                )
            for table, key in (
                (BrokerCredentialModel, BrokerCredentialModel.broker == account.tokens.slot),
                (SystemSettingModel, SystemSettingModel.key == setting_key(account.tokens.slot)),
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
            exit_incomplete=guard.real_exit_unfinished,
            exit_message=guard.exit_message(),
            loss_limit_on=guard.live_armed,
            net_mtm_inr=round(guard.last_net_mtm_inr, 2) if guard.live_armed else None,
            warning=guard.breaker_error or account.left_open,
            last_copy=account.last,
            last_copy_at=account.last_at,
        )

    # --------------------------------------------------------- Copying trades

    @staticmethod
    def _copy_key(key: UUID, account_id: str) -> UUID:
        return uuid.uuid5(key, f"account:{account_id}")

    async def execute(
        self,
        session: AsyncSession,
        req: BatchOrderRequest,
        key: UUID,
        main: ExecutionProvider,
        own: TradeOrders | None = None,
    ) -> ExecutionResultSchema:
        """Place the main account's order, and the same trade in the other accounts."""
        exiting = req.action in EXIT_ACTIONS
        if _is_live(req) and not exiting:
            self.check_loaded()
        if not self.accounts or req.trading_mode not in ("PAPER_LIVE", *_LIVE_MODES):
            return await main.execute_orders(session, req, key)
        if await self._seen(session, key):  # the same request again: report, never send again
            result = await main.execute_orders(session, req, key)
            result.accounts = await self.report(key, result)
            return result
        if exiting:
            return await self._execute_exit(session, req, key, main, own)

        self._turn += 1
        turn = self._turn
        if _is_live(req):
            await self._sync_before_entry(req)
        chosen = [a for i in dict.fromkeys(req.account_ids) if (a := self.accounts.get(i)) is not None]
        if req.action != "OPEN_LEGS" or not chosen:
            return await main.execute_orders(session, req, key)
        self._running[key] = chosen
        try:
            result = await main.execute_orders(session, req, key)
            if _went_through(req, result):
                done = await asyncio.gather(
                    *(self._copy(a, key, self._open(a, req, key, turn)) for a in chosen)
                )
            else:
                why = "Not copied, because the main account's order did not go through completely."
                done = [a.says("PROBLEM", why) for a in chosen]
            result.accounts = self._remember(key, done)
            return result
        finally:
            self._running.pop(key, None)

    async def _execute_exit(
        self,
        session: AsyncSession,
        req: BatchOrderRequest,
        key: UUID,
        main: ExecutionProvider,
        own: TradeOrders | None,
    ) -> ExecutionResultSchema:
        """A full exit goes to everyone at once. Part of a trade is closed in the main account
        first, so a refused attempt does not shrink the copies again and again."""
        live = _is_live(req)
        self._mark_closed(leg.contract_id for leg in req.legs)
        ours = await self._holdings(session, None, live, {leg.contract_id for leg in req.legs})
        full = all(
            leg.lots >= _lots(leg.contract_id, abs(ours.get(leg.contract_id, _Holding()).quantity))
            for leg in req.legs
        )
        if own is not None:
            full = all(leg.lots >= _lots(leg.contract_id, own.open_quantity) for leg in req.legs)
        everyone = self._holders(own)
        self._running[key] = everyone

        async def send(shares: dict[str, _Share]) -> list[AccountCopySchema]:
            return self._remember(
                key, await asyncio.gather(*(self._copy(a, key, self._exit(a, req, key, shares, own)) for a in everyone))
            )

        try:
            if full:
                copies = asyncio.create_task(send({}))
                try:
                    result = await main.execute_orders(session, req, key)
                except Exception as exc:
                    if (done := await copies) and isinstance(exc, (RuntimeError, ValueError)):
                        exc.args = (f"{exc} Other accounts: {self._sentence(done)}",)
                    raise
                result.accounts = await copies
                return result
            try:
                result = await main.execute_orders(session, req, key)
            except (RuntimeError, ValueError) as exc:
                exc.args = (f"{exc} Nothing was closed in the other accounts either.",)
                raise
            result.accounts = await send(await self._shares(req, result, own))
            return result
        finally:
            self._running.pop(key, None)

    def _holders(self, own: TradeOrders | None) -> list[Account]:
        return [a for a in self.accounts.values() if own is None or a.id in own.account_ids]

    async def exit_copies(self, req: BatchOrderRequest, own: TradeOrders) -> list[AccountCopySchema]:
        """Close a trade in the other accounts only. The main account has nothing to close, or can't."""
        self._mark_closed(leg.contract_id for leg in req.legs)
        key, everyone = uuid.uuid4(), self._holders(own)
        self._running[key] = everyone
        try:
            done = await asyncio.gather(*(self._copy(a, key, self._exit(a, req, None, {}, own)) for a in everyone))
            return self._remember(key, done)
        finally:
            self._running.pop(key, None)

    async def still_open(self, contract_id: str, side: str, live: bool, own: TradeOrders) -> dict[str, str]:
        """Which of these accounts still hold this trade, or may: id and name. Not sure counts as open."""
        left: dict[str, str] = {}
        way = 1 if side == "BUY" else -1
        for account in self._holders(own):
            async with self._sessions() as session:
                if live:
                    await self._settle(session, account.broker)
                    waiting = await self._working(session, account, [(contract_id, "SELL" if way > 0 else "BUY")], own=own)
                    unsure = await self._unsure(session, account, {contract_id})
                    if waiting or unsure:
                        left[account.id] = account.name
                        continue
                held = await self._holdings(session, account.id, live, {contract_id})
                ours, _ = await self._copied(session, account, own, contract_id, live)
            if min(held.get(contract_id, _Holding()).quantity * way, ours) > 0:
                left[account.id] = account.name
        return left

    async def _copied(
        self, session: AsyncSession, account: Account, own: TradeOrders, contract_id: str, live: bool
    ) -> tuple[int, UUID]:
        """How much of this one trade the account still holds, and a free key for an exit of only the copies."""
        model: Any = LiveOrderModel if live else VirtualOrderModel
        rows = await session.scalars(
            select(model).where(model.account_id == account.id, model.contract_id == contract_id)
        )
        filled: dict[str, int] = {}
        for row in rows.all():
            if live and row.metadata_json.get("is_parent"):
                continue
            sent = str(row.metadata_json.get("batch_idempotency_key") if live else row.idempotency_key)
            quantity = row.filled_qty if live else row.quantity * (row.status == "FILLED")
            filled[sent] = filled.get(sent, 0) + quantity
        number = 0
        exits = list(own.exits)
        while str(self._copy_key(only := uuid.uuid5(own.trade, f"copies:{number}"), account.id)) in filled:
            exits.append(only)
            number += 1
        left = filled.get(str(self._copy_key(own.entry, account.id)), 0) - sum(
            filled.get(str(self._copy_key(key, account.id)), 0) for key in exits
        )
        return max(0, left), only

    def _mark_closed(self, contracts: Iterable[str]) -> None:
        """A copy of an older entry that has not been sent yet must not open these any more."""
        self._turn += 1
        for contract_id in contracts:
            self._closed_at[contract_id] = self._turn

    async def _shares(
        self, req: BatchOrderRequest, result: ExecutionResultSchema, own: TradeOrders | None
    ) -> dict[str, _Share]:
        """Which part of its own trade the main account has just closed, per contract."""
        contracts = {leg.contract_id for leg in req.legs}
        sent, filled = dict.fromkeys(contracts, 0), dict.fromkeys(contracts, 0)
        for f in result.fills:
            if not f.is_parent and f.contract_id in contracts:
                sent[f.contract_id] += f.filled_qty if f.status in _DEAD else f.quantity
                filled[f.contract_id] += f.filled_qty
        if own is not None:
            return {c: _Share(sent[c], max(1, sent[c], own.open_quantity)) for c in contracts}
        async with self._sessions() as session:
            left = {
                c: h.quantity for c, h in (await self._holdings(session, None, _is_live(req), contracts)).items()
            }
        if _is_live(req):
            # Part of it may have been closed outside this app. If Dhan can't say, our record stands.
            with contextlib.suppress(AccountError, DhanBrokerError, DhanAuthError, httpx.HTTPError):
                real = await self._at_dhan(self._main_broker, contracts)
                left = {c: _same_way(q, real.get(c, 0)) for c, q in left.items()}
        return {c: _Share(sent[c], max(1, sent[c], abs(left.get(c, 0)) + filled[c])) for c in contracts}

    async def _sync_before_entry(self, req: BatchOrderRequest) -> None:
        """Old quantity that is gone at Dhan must not be mixed up with the new trade."""
        with contextlib.suppress(AccountError, DhanBrokerError, DhanAuthError, httpx.HTTPError, TimeoutError):
            async with asyncio.timeout(5):
                await self._sync(None, self._main_broker, {leg.contract_id for leg in req.legs})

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

    async def _open(
        self, account: Account, req: BatchOrderRequest, key: UUID, turn: int
    ) -> AccountCopySchema:
        async with account.lock:
            return await self._open_locked(account, req, key, turn)

    async def _open_locked(
        self, account: Account, req: BatchOrderRequest, key: UUID, turn: int
    ) -> AccountCopySchema:
        live = _is_live(req)
        if account.id not in self.accounts:
            raise _Skip("This account was removed.")
        if any(self._closed_at.get(leg.contract_id, 0) > turn for leg in req.legs):
            raise AccountError("Not copied, because you closed or cancelled this trade before it was sent here.")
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
        if live:
            await self._sync(account.id, account.broker, {leg.contract_id for leg in legs})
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
        self,
        account: Account,
        req: BatchOrderRequest,
        key: UUID | None,
        shares: dict[str, _Share],
        own: TradeOrders | None = None,
    ) -> AccountCopySchema:
        """Close the copied trade in these contracts, or the given share of it."""
        async with account.lock:
            return await self._exit_locked(account, req, key, shares, own)

    async def _exit_locked(
        self,
        account: Account,
        req: BatchOrderRequest,
        key: UUID | None,
        shares: dict[str, _Share],
        own: TradeOrders | None = None,
    ) -> AccountCopySchema:
        live = _is_live(req)
        wanted = {(leg.contract_id, leg.side): leg for leg in req.legs}
        contracts = {c for c, _ in wanted}
        problems: list[str] = []
        blocked: set[str] = set()  # an earlier exit may still fill, so a second could sell twice
        stray: list[LiveOrderModel] = []
        async with self._sessions() as session:
            if live:
                await self._settle(session, account.broker)
                # An entry still waiting would open the trade after everyone has left it.
                stray = await self._working(session, account, wanted, own=own)
                if stray and any(share.part < share.whole for share in shares.values()):
                    stray = []
                    problems.append("Its entry is still waiting at Dhan, so it may end up holding more than its share.")
                for row in stray:
                    try:
                        await account.broker.cancel_order("LIVE", str(row.broker_order_id))
                    except (DhanBrokerError, DhanAuthError) as exc:
                        problems.append(f"Could not cancel a waiting order: {_reason(exc)}")
                if stray:
                    await self._settle(session, account.broker)
                if all(share.part == share.whole for share in shares.values()):
                    # An earlier exit that is still waiting is replaced, never added to.
                    late = await self._working(session, account, wanted, exits=True, own=own)
                    for row in late:
                        try:
                            await account.broker.cancel_order("LIVE", str(row.broker_order_id))
                        except (DhanBrokerError, DhanAuthError) as exc:
                            logger.warning("Replacing an exit: %s", _reason(exc))  # it may just have filled
                    if late:
                        await self._settle(session, account.broker)
                blocked = await self._unsure(session, account, contracts, exits_only=True)
                for contract_id in await self._unsure(session, account, contracts):
                    problems.append(
                        f"Dhan has not confirmed an earlier order in {contract_name(contract_id)}. It may be "
                        "open: check their Dhan app."
                    )
            held = await self._holdings(session, account.id, live, contracts)
        open_now = {c for c, h in held.items() if h.quantity}
        if live and open_now:
            # The owner may have closed some of it in the Dhan app already.
            real = await self._at_dhan(account.broker, open_now)
            for contract_id in open_now:
                held[contract_id].quantity = _same_way(held[contract_id].quantity, real.get(contract_id, 0))

        if own is not None:
            async with self._sessions() as session:
                for contract_id, side in wanted:
                    ours, only = await self._copied(session, account, own, contract_id, live)
                    key = key or only
                    if contract_id in held:
                        h = held[contract_id]
                        h.quantity = _same_way(h.quantity, ours if side == "SELL" else -ours)

        legs: list[OrderLegInstruction] = []
        kept: list[str] = []
        for (contract_id, side), leg in wanted.items():
            if contract_id in blocked:
                continue
            mine = held.get(contract_id, _Holding())
            have = _lots(contract_id, mine.quantity if side == "SELL" else -mine.quantity)
            if have <= 0:
                continue
            share = shares.get(contract_id, _Share())
            exact = have * share.part
            # When it can't be split evenly, buy back more of a sold option and sell less of a
            # bought one, so the protection is never the first to go.
            lots = -(-exact // share.whole) if side == "BUY" else exact // share.whole
            if share.part and exact % share.whole and side == "SELL":
                kept.append(contract_name(contract_id))
            if lots > 0:
                price = None if mine.average is None else Decimal(f"{mine.average:.2f}")
                legs.append(leg.model_copy(update={"lots": min(have, lots), "entry_price": price}))
        note = (
            f"{', '.join(kept)} can't be split into whole lots, so more of it stays open until you close the rest."
            if kept
            else ""
        )
        if not legs:
            if problems:
                raise AccountError(" ".join(problems))
            if stray:
                return account.says("DONE", "Its waiting order was cancelled.")
            if note:
                raise _Skip(note)
            if any(h.quantity for h in held.values()):
                raise AccountError("Nothing was closed here, because the main account's exit did not go through.")
            if open_now:
                return account.says("DONE", "Already closed.")
            raise _Skip("")
        result = await self._send(account, req, legs, key or uuid.uuid4())
        result.message = " ".join(m for m in (result.message, note, *problems) if m)
        if problems:
            result.status = "PROBLEM"
        return result

    async def _working(
        self, session: AsyncSession, account: Account, wanted: Iterable[tuple[str, str]], exits: bool = False,
        own: TradeOrders | None = None,
    ) -> list[LiveOrderModel]:
        """Entries (or exits) of this account in these contracts that could still fill."""
        sides = {(c, side if exits else "BUY" if side == "SELL" else "SELL") for c, side in wanted}
        kind = LiveOrderModel.action.in_ if exits else LiveOrderModel.action.not_in
        rows = await session.scalars(
            select(LiveOrderModel).where(
                LiveOrderModel.account_id == account.id,
                LiveOrderModel.environment == "LIVE",
                kind(tuple(EXIT_ACTIONS)),
                LiveOrderModel.contract_id.in_({c for c, _ in sides}),
                LiveOrderModel.broker_order_id.is_not(None),
                LiveOrderModel.status.in_(tuple(WORKING_STATUSES)),
            )
        )
        found = [r for r in rows.all() if (r.contract_id, r.side) in sides]
        if own is None or exits:
            return found
        entry = str(self._copy_key(own.entry, account.id))  # the Builder's waiting orders are not ours
        return [r for r in found if r.metadata_json.get("batch_idempotency_key") == entry]

    async def _unsure(
        self, session: AsyncSession, account: Account, contracts: set[str], exits_only: bool = False
    ) -> set[str]:
        """Contracts with an order whose fate at Dhan is not known."""
        rows = await session.scalars(
            select(LiveOrderModel.contract_id).where(
                *([LiveOrderModel.action.in_(tuple(EXIT_ACTIONS))] if exits_only else []),
                LiveOrderModel.account_id == account.id,
                LiveOrderModel.environment == "LIVE",
                LiveOrderModel.contract_id.in_(contracts),
                LiveOrderModel.executed_at >= datetime.now(IST) - timedelta(days=7),
                LiveOrderModel.status.not_in(tuple(FINAL_STATUSES | WORKING_STATUSES)),
            )
        )
        return set(rows.all())

    async def _at_dhan(self, broker: DhanExecutionProvider, contracts: set[str]) -> dict[str, int]:
        """Net quantity in the whole Dhan account. Fails rather than guess that nothing is open."""
        async with self._sessions() as session:
            await broker.know_contracts(session, contracts)
        for contract_id in contracts:
            known = self._scrip.to_dhan(contract_id)
            if known is None or self._scrip.to_contract(*known) != contract_id:
                raise AccountError(
                    f"Dhan's list of contracts is not available, so {contract_name(contract_id)} could not be "
                    "checked. Try again, or close it in the Dhan app."
                )
        real: dict[str, int] = {}
        for position in await broker.fetch_positions("LIVE"):
            if position.contract_id is not None:
                real[position.contract_id] = real.get(position.contract_id, 0) + position.net_qty
        return real

    async def holds_real_trades(self, session: AsyncSession, account_id: str | None) -> bool:
        """Whether real trades placed from here are still open in this account (None: the main one)."""
        return any(h.quantity for h in (await self._holdings(session, account_id, True)).values())

    async def note_main_holdings(self, session: AsyncSession) -> None:
        self.main_holds = await self.holds_real_trades(session, None)

    async def main_position(self, contract_id: str) -> int:
        """Net quantity the main account holds at Dhan. Fails rather than guess that it is nothing."""
        return (await self._at_dhan(self._main_broker, {contract_id})).get(contract_id, 0)

    async def _settle(self, session: AsyncSession, broker: DhanExecutionProvider) -> None:
        """Bring our record of this account's orders up to date before counting what it holds."""
        if not await broker.has_unsettled_orders(session, "LIVE"):
            return
        with contextlib.suppress(DhanBrokerError, DhanAuthError):
            await broker.reconcile_orders(session, "LIVE")

    async def _sync(
        self,
        account_id: str | None,
        broker: DhanExecutionProvider,
        only: set[str] | None = None,
        now_flat: bool = False,
    ) -> dict[str, _Holding]:
        """Write down what was closed outside this app, and return what is really held.

        Only ever lowers a holding. Contracts with an order on its way, or one that filled a
        moment ago, are left for the next time.
        """
        async with self._sync_locks.setdefault(account_id, asyncio.Lock()), self._sessions() as session:
            held = await self._holdings(session, account_id, True, only)
            contracts = {c for c, h in held.items() if h.quantity}
            if not contracts:
                return held
            await self._settle(session, broker)
            # Dhan first, our record second: an exit that fills in between is then in our record,
            # and is not counted twice.
            real = await self._at_dhan(broker, contracts)
            if any(_same_way(h.quantity, real.get(c, 0)) != h.quantity for c, h in held.items()):
                # Writing a trade off can't be undone, so one wrong answer must not be enough.
                await asyncio.sleep(self.confirm_s)
                again = await self._at_dhan(broker, contracts)
                real = {
                    c: max(_same_way(h.quantity, real.get(c, 0)), _same_way(h.quantity, again.get(c, 0)), key=abs)
                    for c, h in held.items()
                }
            await session.rollback()  # read afresh
            held = await self._holdings(session, account_id, True, contracts)
            rows = await session.execute(
                select(LiveOrderModel.contract_id, LiveOrderModel.status, LiveOrderModel.updated_at).where(
                    LiveOrderModel.account_id == account_id,
                    LiveOrderModel.environment == "LIVE",
                    LiveOrderModel.contract_id.in_(contracts),
                )
            )
            recent = datetime.now(UTC) - timedelta(seconds=0 if now_flat else self.settle_s)
            busy = {
                c
                for c, status, at in rows.all()
                if status not in FINAL_STATUSES or (at if at.tzinfo else at.replace(tzinfo=UTC)) > recent
            }
            for contract_id, h in held.items():
                left = _same_way(h.quantity, real.get(contract_id, 0))
                if contract_id in busy or left == h.quantity:
                    continue
                session.add(
                    PositionCorrectionModel(
                        account_id=account_id, contract_id=contract_id, quantity=left - h.quantity
                    )
                )
                h.add(left - h.quantity, None, True)
            await session.commit()
            return held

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
        fills: list[tuple[datetime, str, int, float | None]] = []
        for row in (await session.scalars(stmt)).all():
            if live and row.metadata_json.get("is_parent"):
                continue
            quantity = row.filled_qty if live else row.quantity
            fills.append(
                (
                    # Paper fills outside market hours carry the last market time, so use when it was placed.
                    row.created_at,
                    row.contract_id,
                    quantity if row.side == "BUY" else -quantity,
                    float(row.fill_price) if row.fill_price else None,
                )
            )
        if live:
            gone = select(PositionCorrectionModel).where(PositionCorrectionModel.account_id == account_id)
            if wanted_only is not None:
                gone = gone.where(PositionCorrectionModel.contract_id.in_(wanted_only))
            fills += [(c.created_at, c.contract_id, c.quantity, None) for c in (await session.scalars(gone)).all()]
        held: dict[str, _Holding] = {}
        for at, contract_id, signed, price in sorted(fills, key=lambda f: f[0]):
            day = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(IST).date()
            held.setdefault(contract_id, _Holding()).add(signed, price, day == now.date())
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
        if price is None:
            self._mark_closed([row.contract_id])
        done = await asyncio.gather(
            *(self._copy(a, uuid.uuid4(), self._follow(a, row, key, price, quantity)) for a in self.accounts.values())
        )
        return [d for d in done if d is not None]

    async def _follow(
        self, account: Account, main: LiveOrderModel, key: UUID, price: Decimal | None, quantity: int | None
    ) -> AccountCopySchema:
        own = self._copy_key(key, account.id)
        async with account.lock, self._sessions() as session:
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
            await self._settle(session, account.broker)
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

    async def report(
        self, key: UUID, main: ExecutionResultSchema | None = None
    ) -> list[AccountCopySchema]:
        """What the other accounts did with one order. Never sends anything."""
        if key in self._running:
            return [a.says("WAITING", "Still being sent.") for a in self._running[key]]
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
                        if main is not None and await self._missed_exit(session, account, key, main):
                            known[account.id] = account.says(
                                "PROBLEM", "This exit did not reach it. Close the trade on the Accounts page."
                            )
                        continue
                    result = found
            known[account.id] = self._outcome(account, result)
            if before is not None and account.last is before:
                account.last = known[account.id]
        return self._remember(key, known.values())

    async def _missed_exit(
        self, session: AsyncSession, account: Account, key: UUID, main: ExecutionResultSchema
    ) -> bool:
        """The server stopped after the main exit went out and before this account's did."""
        for model in (LiveOrderModel, VirtualOrderModel):
            root = await session.scalar(select(model).where(model.idempotency_key == key))
            if root is None:
                continue
            if root.action not in EXIT_ACTIONS:
                return False
            closing = {f.contract_id: 1 if f.side == "SELL" else -1 for f in main.fills}
            held = await self._holdings(session, account.id, model is LiveOrderModel, set(closing))
            return any(h.quantity * closing[c] > 0 for c, h in held.items())
        return False

    async def positions(self, account: Account, live: bool) -> AccountPositionsSchema:
        """Trades copied by this app, valued at real prices only."""
        async with self._sessions() as session:
            if live:
                await self._settle(session, account.broker)
            held = await self._holdings(session, account.id, live)
        open_now = {c: h for c, h in held.items() if h.quantity}
        quotes = await self._market.get_contract_quotes(list(open_now)) if open_now else {}
        rows = []
        for contract_id, h in open_now.items():
            quote = quotes.get(contract_id)
            ltp = quote.ltp if quote is not None and quote.ltp > 0 else None
            rows.append(
                AccountPositionSchema(
                    contract_id=contract_id,
                    name=contract_name(contract_id),
                    lots=_lots(contract_id, abs(h.quantity)) * (1 if h.quantity > 0 else -1),
                    average_price=None if h.average is None else round(h.average, 2),
                    ltp=ltp,
                    pnl=None if ltp is None or h.average is None else round((ltp - h.average) * h.quantity, 2),
                )
            )
        pnl = [r.pnl for r in rows if r.pnl is not None]
        expired = sum(h.expired for h in held.values())
        notes = []
        if expired:
            notes.append(f"{expired} trade(s) expired today. Their result is not counted here.")
        if any(h.incomplete for h in held.values()):
            notes.append(
                "Today's closed result is not complete: something was closed by a stop or in the Dhan app, at a "
                "price this app does not know."
            )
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
                lots=_lots(contract_id, abs(h.quantity)),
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
        done = await self._copy(account, key, self._exit(account, req, key, {}))
        return done or account.says("DONE", "Already closed.")

    # --------------------------------------------------------------- Stopping

    def _stop_all(self, reason: str) -> None:
        """The main account was stopped: block and close every other account too, at once."""
        for account in self.accounts.values():
            guard = account.guard
            why = f"{ALL_STOPPED}: {reason}"
            if guard.daily_kill_switch_active and guard.kill_switch_reason:
                why = guard.kill_switch_reason
            guard.daily_kill_switch_active = True  # nothing new goes out from this instant
            guard.kill_switch_reason = why
            earlier = self._stops.get(account.id)
            self._stops[account.id] = asyncio.create_task(self._stop(account, why, earlier))

    def main_stopped(self, result: KillSwitchTriggerResponse) -> None:
        """The main account's emergency exit reported how it went."""
        if self.accounts and result.flat and "LIVE" in result.environments:
            self._later(self._note_flat(None, self._main_broker))

    def _later(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _note_flat(self, account_id: str | None, broker: DhanExecutionProvider) -> None:
        try:
            await self._sync(account_id, broker, now_flat=True)
        except Exception as exc:  # noqa: BLE001 - the caretaker tries again
            logger.warning("Could not record a stopped account as flat: %s", _reason(exc))

    async def _stop(
        self, account: Account, reason: str, earlier: asyncio.Task[AccountCopySchema] | None = None
    ) -> AccountCopySchema:
        if earlier is not None and not earlier.done():  # pressed again after an unlock
            await asyncio.wait([earlier], timeout=30)
        try:
            async with self._sessions() as session:
                result = await account.guard.trigger_kill_switch(session, reason=reason)
        except Exception as exc:
            logger.exception("Stopping an account failed")
            account.guard.exit_incomplete = account.guard.live_armed  # its watcher tries again
            account.guard.exit_env = "LIVE"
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
        results = list(await asyncio.gather(*running))
        await asyncio.gather(*self._tasks, return_exceptions=True)
        return results

    async def unlock_all(self, session: AsyncSession) -> None:
        """Unlocking the main account also frees those that were stopped with it, and only those."""
        for account in self.accounts.values():
            if (account.guard.kill_switch_reason or "").startswith(ALL_STOPPED):
                await account.guard.unlock_kill_switch(session, "UNLOCK")

    def _told_stop(self, account: Account, result: KillSwitchTriggerResponse) -> None:
        if not result.environments:
            return
        if result.flat:
            self._later(self._note_flat(account.id, account.broker))
        ending = "Everything is closed." if result.flat else " ".join(result.errors) or "Check the Dhan app now."
        self._tell(
            "RISK",
            f"🛑 {account.name} is stopped: {result.reason}. {ending}",
            f"kill:{account.id}:{result.triggered_at:%Y%m%d%H%M%S%f}:{result.flat}",
        )

    # -------------------------------------------------------------- Caretaker

    async def _take_care(self) -> None:
        """Keep the record in line with Dhan, and speak up when a copy was left behind."""
        while True:
            await asyncio.sleep(20 if self.load_failed or is_market_hours_ist() else 300)
            try:
                if self.load_failed:
                    await self.load()
                else:
                    await self.look_after()
            except Exception as exc:  # noqa: BLE001 - this loop must keep running
                logger.warning("Checking the extra accounts failed: %s", _reason(exc))

    async def look_after(self) -> None:
        if not self.accounts or self._running:
            return
        held: dict[str | None, dict[str, _Holding]] = {}
        ours = [(None, self._main_broker, self._main_tokens)]
        for account_id, broker, tokens in ours + [(a.id, a.broker, a.tokens) for a in self.accounts.values()]:
            with contextlib.suppress(AccountError, DhanBrokerError, DhanAuthError, httpx.HTTPError):
                if tokens.has_live_credentials():
                    held[account_id] = await self._sync(account_id, broker)
        if None not in held or self._running:
            return
        for account in self.accounts.values():
            if account.id not in held:
                continue
            behind = []
            for contract_id, h in held[account.id].items():
                main = held[None].get(contract_id, _Holding()).quantity
                times = self._left.pop((account.id, contract_id), 0) + 1
                if h.quantity and main * h.quantity <= 0:
                    self._left[account.id, contract_id] = times
                    if times > 1:  # not just a fill that is a moment later here
                        behind.append(contract_name(contract_id))
            account.left_open = (
                f"Still open here, although the main account no longer holds it: {', '.join(behind)}. Close it "
                "below if you don't want to keep it."
                if behind
                else None
            )
            if behind:
                self._tell("ORDERS", f"⚠️ {account.name}: {account.left_open}", f"left:{account.id}:{behind}")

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
