"""DhanHQ v2 execution: hedge-first baskets, freeze slicing, super orders and honest order status.

Rules this module keeps, because real money depends on them:
- An order is written to the database before it is sent, and is never sent twice. If Dhan does not
  answer, the order is looked up by its correlation ID instead of being resent.
- What is reported is what Dhan says happened (status, filled quantity, average price).
- Exits are checked against the positions Dhan really holds, so an "exit" can never open a trade.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, get_args
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import IST, InstrumentSpec, get_instrument_spec, round_to_tick, tick_of
from app.core.config import get_settings
from app.core.contracts import contract_name, parse_contract_id
from app.core.network import create_dhan_httpx_client
from app.core.security import redact_secrets
from app.db.models import LiveOrderModel, StrategyModel
from app.providers.base import MarketDataProvider
from app.providers.virtual_broker import KillSwitchEngagedError
from app.schemas.domain import (
    BatchOrderRequest,
    BrokerActionResponse,
    BrokerOrderRecordSchema,
    BrokerPositionRecordSchema,
    BrokerReconcileResponse,
    ExecutionResultSchema,
    FundLimitResponse,
    LegQuoteSchema,
    OrderFillSchema,
    OrderLegInstruction,
    OrderStatus,
    SmartRule,
)
from app.services.dhan_auth import DhanAuthError, DhanTokenManager
from app.services.dhan_errors import RATE_LIMIT_CODES, parse_dhan_error
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.slippage import at_command, slip_pct
from app.services.smart_order import (
    Work,
    WorkBoard,
    is_wide,
    price_at,
    start_price,
    step_at,
    wait_for_gap,
    worst,
)

if TYPE_CHECKING:
    from app.services.risk_guard import RiskGuardService

logger = logging.getLogger(__name__)

DhanEnv = Literal["SANDBOX", "LIVE"]

DHAN_LIVE_BASE = "https://api.dhan.co/v2"
DHAN_SANDBOX_BASE = "https://sandbox.dhan.co/v2"

EXIT_ACTIONS = frozenset({"PARTIAL_EXIT", "SQUARE_OFF_ALL"})
FINAL_STATUSES = frozenset({"TRADED", "FILLED", "REJECTED", "CANCELLED", "EXPIRED"})
WORKING_STATUSES = frozenset({"PENDING", "TRANSIT", "PART_TRADED"})

# Exits must get filled, so they are priced at least this far through the best bid/ask.
_EXIT_BUFFER_FRACTION = 0.01
# Dhan allows 10 order requests per second.
_MIN_ORDER_GAP_S = 0.11
# An order that is not in Dhan's order book this long after it was sent never arrived.
_LOST_AFTER = timedelta(seconds=20)
_MARKET_FILLS_WITHIN_S = 2.0
_MOST_CHANGES = 6  # of one smart order's price
_EXIT_PRICE_WAIT_S = 3.0
_SPOT_WITHIN = timedelta(minutes=2)  # later the index tells nothing about this fill
_PRICE_WITHIN = timedelta(minutes=5)  # Dhan may report a fill a moment before its price


def _age(moment: datetime) -> timedelta:
    return datetime.now(UTC) - (moment if moment.tzinfo else moment.replace(tzinfo=UTC))


def _never_arrived(row: LiveOrderModel, book: list[BrokerOrderRecordSchema]) -> bool:
    """Dhan's complete order book does not hold this order, nor one that could be it."""
    if row.broker_order_id or row.status in FINAL_STATUSES or _age(row.created_at) < _LOST_AFTER:
        return False
    return not any(
        o.correlation_id == row.correlation_id
        or (
            not o.correlation_id
            and o.security_id == row.security_id
            and o.transaction_type == row.side
            and o.quantity == row.quantity
        )
        for o in book
    )


class DhanBrokerError(RuntimeError):
    """Raised when Dhan Trading API rejects an order or request."""


def resolve_dhan_env(trading_mode: str) -> DhanEnv:
    if trading_mode in ("DHAN_LIVE", "LIVE"):
        return "LIVE"
    return "SANDBOX"


def base_url_for_env(env: DhanEnv) -> str:
    return DHAN_LIVE_BASE if env == "LIVE" else DHAN_SANDBOX_BASE


_STATUS_ALIASES: dict[str, OrderStatus] = {
    "COMPLETE": "TRADED",
    "COMPLETED": "TRADED",
    "FILLED": "TRADED",
    "CLOSED": "TRADED",  # super order: entry and exit both done
    "TRIGGERED": "TRADED",  # super order: a target/stop leg has fired, so the entry had filled
    "FAILED": "REJECTED",
    "CANCELED": "CANCELLED",
    "MODIFIED": "PENDING",
}


def normalize_status(raw_status: str | None) -> OrderStatus:
    up = (raw_status or "PENDING").strip().upper()
    if up in _STATUS_ALIASES:
        return _STATUS_ALIASES[up]
    return up if up in get_args(OrderStatus) else "PENDING"  # type: ignore[return-value]


def _as_items(payload: Any) -> list[dict[str, Any]]:
    """Dhan lists come back either bare or wrapped in {"data": [...]}."""
    if isinstance(payload, dict):
        payload = payload.get("data", [])
    return [i for i in payload if isinstance(i, dict)] if isinstance(payload, list) else []


def is_super_instruction(instr: OrderLegInstruction) -> bool:
    return any((instr.target_price, instr.stop_loss_price, instr.trailing_jump))


@dataclass(slots=True)
class _OrderState:
    status: OrderStatus
    broker_order_id: str | None = None
    filled_qty: int = 0
    avg_price: float = 0.0
    error: str | None = None


@dataclass(slots=True)
class _PlannedLeg:
    index: int
    instr: OrderLegInstruction
    spec: InstrumentSpec
    segment: str
    security_id: str
    price: Decimal
    order_type: str
    product: str
    is_super: bool
    chunks: list[int] = field(default_factory=list)
    start: float = 0.0  # the middle price at the command, for a smart order
    # Super order (order id, leg) pairs that must go before this exit can be sent.
    release: list[tuple[str, str]] = field(default_factory=list)


def _state_from_record(item: dict[str, Any]) -> _OrderState:
    status = normalize_status(item.get("orderStatus"))
    qty = int(float(item.get("quantity") or 0))
    filled = int(float(item.get("filledQty") or item.get("filled_qty") or 0))
    if status == "TRADED" and filled == 0:
        filled = qty
    return _OrderState(
        status=status,
        broker_order_id=str(item.get("orderId") or "") or None,
        filled_qty=filled,
        avg_price=float(item.get("averageTradedPrice") or item.get("tradedPrice") or 0.0),
        error=item.get("omsErrorDescription") or None,
    )


class DhanExecutionProvider:
    """ExecutionProvider calling DhanHQ v2 Sandbox/Live Trading APIs."""

    def __init__(
        self,
        token_manager: DhanTokenManager,
        scrip_master: DhanScripMaster,
        market_provider: MarketDataProvider,
        risk_guard: RiskGuardService | None = None,
        http_client: httpx.AsyncClient | None = None,
        poll_timeout_s: float = 4.0,
        poll_interval_s: float = 0.3,
        account_id: str | None = None,
    ) -> None:
        self._account_id = account_id  # None is the main account
        self._tokens = token_manager
        self._scrip = scrip_master
        self._market = market_provider
        self._risk_guard = risk_guard
        self._http_client = http_client
        self._poll_timeout_s = poll_timeout_s
        self._poll_interval_s = poll_interval_s
        self._busy: dict[str | UUID, asyncio.Event] = {}  # contracts and batches being worked on
        self._entry_lock = asyncio.Lock()  # one new trade is checked at a time
        self._last_order_ts = 0.0
        self.board = WorkBoard()

    # ------------------------------------------------------------------ HTTP

    def _auth_headers(self) -> tuple[str, dict[str, str]]:
        cid = self._tokens.client_id
        tok = self._tokens.access_token
        if not cid or not tok or self._tokens.token_expired:
            raise DhanAuthError(
                "Connect your Dhan account first: this needs a valid client ID and access token."
            )
        return cid, {
            "access-token": tok,
            "client-id": cid,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _raw_request(
        self, method: str, url: str, json_body: dict[str, Any] | None = None
    ) -> httpx.Response:
        _, headers = self._auth_headers()
        if self._http_client is not None:
            return await self._http_client.request(method, url, headers=headers, json=json_body)
        async with create_dhan_httpx_client(orders=True, timeout=15.0) as client:
            return await client.request(method, url, headers=headers, json=json_body)

    async def _request(
        self, method: str, url: str, json_body: dict[str, Any] | None = None
    ) -> httpx.Response:
        try:
            return await self._raw_request(method, url, json_body)
        except httpx.HTTPError as exc:
            raise DhanBrokerError(
                f"Could not reach Dhan ({method}): {redact_secrets(str(exc)) or exc.__class__.__name__}"
            ) from exc

    async def _explain(self, resp: httpx.Response, env: DhanEnv) -> str:
        """Readable reason for an error answer; also updates the token state for the live API."""
        err = parse_dhan_error(resp)
        verdict = "UNKNOWN"
        if env == "LIVE":  # a sandbox answer says nothing about the live token
            verdict = await self._tokens.handle_rejection(
                resp, data_api=False, http_client=self._http_client
            )
        if verdict == "TOKEN_EXPIRED":
            return "Your Dhan token has expired. Paste a fresh one and try again."
        if verdict == "RATE_LIMITED":
            return "Dhan is rate limiting requests. Wait a few seconds and try again."
        code = f"{err.code}: " if err.code else ""
        return f"Dhan HTTP {resp.status_code}: {code}{err.message}".strip()

    async def _get_json(self, url: str, env: DhanEnv) -> Any:
        resp = await self._request("GET", url)
        if resp.status_code >= 400:
            reason = await self._explain(resp, env)
            if self._tokens.token_expired and env == "LIVE":
                raise DhanAuthError(reason)
            raise DhanBrokerError(reason)
        try:
            return resp.json()
        except ValueError as exc:
            raise DhanBrokerError("Dhan returned an unreadable answer.") from exc

    # ----------------------------------------------------------------- Reads

    async def fetch_fund_limits(self, env: DhanEnv) -> FundLimitResponse:
        data = await self._get_json(f"{base_url_for_env(env)}/fundlimit", env)
        if not isinstance(data, dict):
            raise DhanBrokerError("Dhan /v2/fundlimit returned unexpected format.")
        # Dhan's API spells this 'availabelBalance'; accept the correct spelling as well.
        avail = data.get("availabelBalance")
        if avail is None:
            avail = data.get("availableBalance")
        return FundLimitResponse(
            available_balance=float(avail or 0.0),
            utilized_amount=float(data.get("utilizedAmount") or 0.0),
            collateral_amount=float(data.get("collateralAmount") or 0.0),
            environment=env,
            source="dhan_api",
        )

    async def _list_super_orders(self, env: DhanEnv) -> list[dict[str, Any]]:
        if env == "SANDBOX":
            return []  # Dhan's sandbox has no super orders
        return _as_items(await self._get_json(f"{base_url_for_env(env)}/super/orders", env))

    async def fetch_orders(self, env: DhanEnv) -> list[BrokerOrderRecordSchema]:
        normal = _as_items(await self._get_json(f"{base_url_for_env(env)}/orders", env))
        supers = await self._list_super_orders(env)
        super_ids = {str(i.get("orderId")) for i in supers}
        orders: list[BrokerOrderRecordSchema] = []
        for item, is_super in [
            *((i, False) for i in normal if str(i.get("orderId")) not in super_ids),
            *((i, True) for i in supers),
        ]:
            if not item.get("orderId"):
                continue
            state = _state_from_record(item)
            segment = str(item.get("exchangeSegment") or "NSE_FNO")
            security_id = str(item.get("securityId") or "")
            orders.append(
                BrokerOrderRecordSchema(
                    order_id=str(item["orderId"]),
                    correlation_id=item.get("correlationId"),
                    order_status=str(item.get("orderStatus") or "PENDING"),
                    transaction_type=str(item.get("transactionType") or "BUY"),
                    exchange_segment=segment,
                    security_id=security_id,
                    contract_id=self._scrip.to_contract(segment, security_id),
                    trading_symbol=item.get("tradingSymbol"),
                    product_type=item.get("productType"),
                    order_type=item.get("orderType"),
                    quantity=int(float(item.get("quantity") or 0)),
                    filled_qty=state.filled_qty,
                    price=float(item.get("price") or 0.0),
                    average_traded_price=state.avg_price,
                    is_super_order=is_super,
                    oms_error_description=state.error,
                    create_time=item.get("createTime"),
                )
            )
        return orders

    async def fetch_positions(self, env: DhanEnv) -> list[BrokerPositionRecordSchema]:
        items = _as_items(await self._get_json(f"{base_url_for_env(env)}/positions", env))
        positions: list[BrokerPositionRecordSchema] = []
        for item in items:
            segment = str(item.get("exchangeSegment") or "NSE_FNO")
            security_id = str(item.get("securityId") or "")
            contract_id = self._scrip.to_contract(segment, security_id)
            lot_size: int | None = None
            if contract_id is not None:
                pcid = parse_contract_id(contract_id)
                if pcid.expiry is not None:
                    lot_size = get_instrument_spec(pcid.symbol, pcid.expiry).lot_size
            positions.append(
                BrokerPositionRecordSchema(
                    trading_symbol=str(item.get("tradingSymbol") or security_id),
                    exchange_segment=segment,
                    security_id=security_id,
                    product_type=str(item.get("productType") or "MARGIN"),
                    net_qty=int(float(item.get("netQty") or 0)),
                    buy_avg=float(item.get("buyAvg") or 0.0),
                    sell_avg=float(item.get("sellAvg") or 0.0),
                    realized_profit=float(item.get("realizedProfit") or 0.0),
                    unrealized_profit=float(item.get("unrealizedProfit") or 0.0),
                    multiplier=int(float(item.get("multiplier") or 1)),
                    contract_id=contract_id,
                    lot_size=lot_size,
                )
            )
        return positions

    def contract_of(self, segment: str, security_id: str) -> str | None:
        return self._scrip.to_contract(segment, security_id) if security_id else None

    async def fetch_trades_today(self) -> list[dict[str, Any]]:
        """Today's executions in the real account, wherever the orders were placed."""
        return _as_items(await self._get_json(f"{base_url_for_env('LIVE')}/trades", "LIVE"))

    async def fetch_trade_history(self, first: date, last: date, page: int) -> list[dict[str, Any]]:
        url = f"{base_url_for_env('LIVE')}/trades/{first.isoformat()}/{last.isoformat()}/{page}"
        return _as_items(await self._get_json(url, "LIVE"))

    async def reconcile_orders(self, session: AsyncSession, env: DhanEnv) -> BrokerReconcileResponse:
        """Bring our order log in line with Dhan's order book."""
        orders = await self.fetch_orders(env)
        positions = await self.fetch_positions(env)
        by_id = {o.order_id: o for o in orders}
        by_corr = {o.correlation_id: o for o in orders if o.correlation_id}
        now_ist = datetime.now(IST)
        today = now_ist.date()

        rows = (
            (
                await session.execute(
                    select(LiveOrderModel).where(
                        LiveOrderModel.account_id == self._account_id,
                        LiveOrderModel.environment == env,
                        LiveOrderModel.executed_at >= now_ist - timedelta(days=7),
                    )
                )
            )
            .scalars()
            .all()
        )
        updated = 0
        parents: dict[UUID, list[LiveOrderModel]] = {}
        for row in rows:
            if row.metadata_json.get("is_parent"):
                continue
            if row.parent_order_id is not None:
                parents.setdefault(row.parent_order_id, []).append(row)
            match = by_id.get(row.broker_order_id or "") or by_corr.get(row.correlation_id or "")
            if match is not None:
                state = _OrderState(
                    status=normalize_status(match.order_status),
                    broker_order_id=match.order_id,
                    filled_qty=match.filled_qty,
                    avg_price=match.average_traded_price,
                    error=match.oms_error_description,
                )
                updated += self._apply_state(row, state)
            elif row.status not in FINAL_STATUSES:
                placed = row.executed_at
                placed_day = (
                    placed.astimezone(IST) if placed.tzinfo else placed.replace(tzinfo=IST)
                ).date()
                if placed_day < today:  # day orders never survive the session
                    row.status = "EXPIRED"
                    updated += 1
                elif _never_arrived(row, orders):
                    row.status, row.oms_error = "REJECTED", "Dhan never received this order."
                    updated += 1
        for row in rows:
            if row.metadata_json.get("is_parent") and row.id in parents:
                updated += self._roll_up_parent(row, parents[row.id])
        if updated:
            await session.commit()

        return BrokerReconcileResponse(
            environment=env, updated_orders=updated, orders=orders, positions=positions
        )

    async def has_unsettled_orders(self, session: AsyncSession, env: DhanEnv) -> bool:
        stmt = (
            select(LiveOrderModel.id)
            .where(
                LiveOrderModel.account_id == self._account_id,
                LiveOrderModel.environment == env,
                LiveOrderModel.executed_at >= datetime.now(IST) - timedelta(days=7),
                LiveOrderModel.status.not_in(tuple(FINAL_STATUSES)),
            )
            .limit(1)
        )
        return (await session.execute(stmt)).scalar_one_or_none() is not None

    def _apply_state(self, row: LiveOrderModel, state: _OrderState) -> bool:
        before = (row.status, row.filled_qty, row.fill_price, row.oms_error, row.broker_order_id)
        row.status = state.status
        row.filled_qty = max(row.filled_qty or 0, state.filled_qty)
        if state.avg_price > 0:
            row.fill_price = Decimal(f"{state.avg_price:.2f}")
        if state.error:
            row.oms_error = state.error
        elif state.status == "TRADED":
            row.oms_error = None
        if state.broker_order_id:
            row.broker_order_id = state.broker_order_id
        slip = row.metadata_json.get("slip")
        if row.filled_qty and slip and slip["spot_done"] is None and _age(row.created_at) < _SPOT_WITHIN:
            spot = self._market.spot_now(parse_contract_id(row.contract_id).symbol)
            row.metadata_json = {**row.metadata_json, "slip": {**slip, "spot_done": spot}}
        return before != (
            row.status, row.filled_qty, row.fill_price, row.oms_error, row.broker_order_id
        )

    @staticmethod
    def _roll_up_parent(parent: LiveOrderModel, children: list[LiveOrderModel]) -> bool:
        """A sliced order is done only when every slice is, and shows the average fill price."""
        before = (parent.status, parent.filled_qty, parent.fill_price)
        filled = sum(c.filled_qty for c in children)
        parent.filled_qty = filled
        if filled:
            value = sum((c.fill_price or Decimal(0)) * c.filled_qty for c in children)
            parent.fill_price = (value / filled).quantize(Decimal("0.01"))
        statuses = [c.status for c in children]
        if filled >= parent.quantity:
            parent.status = "TRADED"
        elif any(s not in FINAL_STATUSES for s in statuses):
            open_now = [s for s in statuses if s not in FINAL_STATUSES]
            parent.status = "PART_TRADED" if filled else open_now[0]
        elif filled:
            parent.status = "PART_TRADED"
        else:
            parent.status = statuses[-1]
        return before != (parent.status, parent.filled_qty, parent.fill_price)

    # ----------------------------------------------------------- Order actions

    async def cancel_order(self, env: DhanEnv, order_id: str) -> BrokerActionResponse:
        """Cancel a working order. A super order is cancelled through its live legs."""
        base = base_url_for_env(env)
        for item in await self._list_super_orders(env):
            if str(item.get("orderId")) == order_id:
                legs = self.super_legs_to_cancel(item)
                if not legs:
                    raise DhanBrokerError("Nothing left to cancel on this super order.")
                for leg in legs:
                    await self._delete(f"{base}/super/orders/{order_id}/{leg}", env)
                return BrokerActionResponse(order_id=order_id, order_status="CANCELLED")
        await self._delete(f"{base}/orders/{order_id}", env)
        return BrokerActionResponse(order_id=order_id, order_status="CANCELLED")

    @staticmethod
    def super_legs_to_cancel(item: dict[str, Any]) -> list[str]:
        """Cancelling ENTRY_LEG removes every leg, but only while the entry is still working."""
        if normalize_status(item.get("orderStatus")) in WORKING_STATUSES:
            return ["ENTRY_LEG"]
        return [
            str(leg.get("legName"))
            for leg in item.get("legDetails") or []
            if isinstance(leg, dict)
            and leg.get("legName") in ("TARGET_LEG", "STOP_LOSS_LEG")
            and str(leg.get("orderStatus") or "").upper() in WORKING_STATUSES
        ]

    async def _delete(self, url: str, env: DhanEnv) -> None:
        await self._pace()
        resp = await self._request("DELETE", url)
        if resp.status_code >= 400:
            raise DhanBrokerError(await self._explain(resp, env))

    async def modify_order(
        self, env: DhanEnv, order_id: str, price: Decimal, quantity: int | None = None
    ) -> BrokerActionResponse:
        client_id, _ = self._auth_headers()
        base = base_url_for_env(env)
        items = _as_items(await self._get_json(f"{base}/orders", env))
        current = next((i for i in items if str(i.get("orderId")) == order_id), None)
        if current is None:
            raise DhanBrokerError("That order is not in today's Dhan order book.")
        if normalize_status(current.get("orderStatus")) not in WORKING_STATUSES:
            raise DhanBrokerError(
                f"Order is already {current.get('orderStatus')} and cannot be changed."
            )
        now_quantity = int(float(current.get("quantity") or 0))
        if quantity is not None and quantity > now_quantity:
            raise DhanBrokerError(
                "An order can only be made smaller here. To trade more, place a new order, so your "
                "limits and rules are checked."
            )
        contract = self.contract_of(str(current.get("exchangeSegment") or ""), str(current.get("securityId") or ""))
        await self._pace()
        resp = await self._request(
            "PUT",
            f"{base}/orders/{order_id}",
            {
                "dhanClientId": client_id,
                "orderId": order_id,
                "orderType": "LIMIT",
                "legName": "",
                "quantity": quantity or now_quantity,
                "price": round_to_tick(float(price), tick_of(contract) if contract else 0.05),
                "disclosedQuantity": 0,
                "triggerPrice": 0.0,
                "validity": "DAY",
            },
        )
        if resp.status_code >= 400:
            raise DhanBrokerError(await self._explain(resp, env))
        return BrokerActionResponse(order_id=order_id, order_status="MODIFIED")

    async def configure_pnl_exit(
        self, env: DhanEnv, loss_value: float, profit_value: float | None = None
    ) -> str:
        """Ask Dhan itself to exit everything at a loss limit, so it works if this app is offline."""
        client_id, _ = self._auth_headers()
        body: dict[str, Any] = {
            "dhanClientId": client_id,
            "lossValue": round(loss_value, 2),
            "productType": ["INTRADAY", "DELIVERY"],
            "enableKillSwitch": False,
        }
        if profit_value:
            body["profitValue"] = round(profit_value, 2)
        resp = await self._request("POST", f"{base_url_for_env(env)}/pnlExit", body)
        if resp.status_code >= 400:
            raise DhanBrokerError(await self._explain(resp, env))
        data = resp.json()
        return str(data.get("pnlExitStatus") or "") if isinstance(data, dict) else ""

    # ------------------------------------------------------- Sending one order

    async def _pace(self) -> None:
        now = time.monotonic()
        # The turn is taken before waiting for it, so two orders never go out in the same one.
        self._last_order_ts = max(now, self._last_order_ts + _MIN_ORDER_GAP_S)
        await asyncio.sleep(self._last_order_ts - now)

    async def _lookup(
        self, env: DhanEnv, *, order_id: str | None, correlation_id: str | None, is_super: bool
    ) -> _OrderState | None:
        """Current state of one order at Dhan; None when Dhan does not know it (yet)."""
        base = base_url_for_env(env)
        if is_super:
            for item in await self._list_super_orders(env):
                if (order_id and str(item.get("orderId")) == order_id) or (
                    correlation_id and item.get("correlationId") == correlation_id
                ):
                    return _state_from_record(item)
            return None
        path = f"orders/{order_id}" if order_id else f"orders/external/{correlation_id}"
        resp = await self._request("GET", f"{base}/{path}")
        if resp.status_code >= 400:
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        items = _as_items(data) or ([data] if isinstance(data, dict) else [])
        return _state_from_record(items[0]) if items and items[0].get("orderId") else None

    async def _resolve_unknown(
        self, env: DhanEnv, correlation_id: str, is_super: bool, tries: int = 3
    ) -> _OrderState:
        """Dhan never answered: find out whether the order exists. It is never sent again."""
        for attempt in range(tries):
            await asyncio.sleep(self._poll_interval_s * (attempt + 1))
            try:
                found = await self._lookup(
                    env, order_id=None, correlation_id=correlation_id, is_super=is_super
                )
            except (DhanBrokerError, DhanAuthError):
                continue
            if found is not None:
                return found
        return _OrderState(
            status="UNKNOWN",
            error="Dhan did not confirm this order. Check the Dhan app before placing it again.",
        )

    async def _submit(
        self,
        env: DhanEnv,
        plan: _PlannedLeg,
        quantity: int,
        correlation_id: str,
        is_exit: bool = False,
    ) -> _OrderState:
        """Send one order. Always answers with a state, so a sent order is never forgotten."""
        guard = self._risk_guard
        if guard is not None:
            guard.orders_in_flight += 1  # an emergency exit waits for these
        try:
            return await self._submit_once(env, plan, quantity, correlation_id, is_exit)
        except DhanAuthError as exc:  # raised before anything is sent
            return _OrderState(status="REJECTED", error=f"Not sent: {exc}")
        except (DhanBrokerError, httpx.HTTPError, ValueError):
            return await self._resolve_unknown(env, correlation_id, plan.is_super)
        finally:
            if guard is not None:
                guard.orders_in_flight -= 1

    async def _submit_once(
        self, env: DhanEnv, plan: _PlannedLeg, quantity: int, correlation_id: str, is_exit: bool
    ) -> _OrderState:
        client_id, _ = self._auth_headers()
        payload: dict[str, Any] = {
            "dhanClientId": client_id,
            "correlationId": correlation_id,
            "transactionType": plan.instr.side,
            "exchangeSegment": plan.segment,
            "productType": plan.product,
            "orderType": plan.order_type,
            "validity": "DAY",
            "securityId": plan.security_id,
            "quantity": quantity,
            "disclosedQuantity": 0,
            "price": 0.0 if plan.order_type == "MARKET" else float(plan.price),
            "triggerPrice": 0.0,
            "afterMarketOrder": False,
        }
        endpoint = "orders"
        if plan.is_super:
            tick = tick_of(plan.instr.contract_id)
            endpoint = "super/orders"
            payload["price"] = float(plan.price)
            payload["targetPrice"] = round_to_tick(float(plan.instr.target_price or 0), tick)
            payload["stopLossPrice"] = round_to_tick(float(plan.instr.stop_loss_price or 0), tick)
            payload["trailingJump"] = round_to_tick(float(plan.instr.trailing_jump or 0), tick)
        url = f"{base_url_for_env(env)}/{endpoint}"

        for attempt in range(3):
            await self._pace()
            if self._halted(is_exit):
                return _OrderState(status="REJECTED", error="Not sent: the kill switch was pressed.")
            try:
                resp = await self._raw_request("POST", url, payload)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError) as exc:
                # The connection was never made, so the order cannot have reached Dhan.
                return _OrderState(
                    status="REJECTED",
                    error=f"Not sent: could not reach Dhan ({exc.__class__.__name__}).",
                )
            except httpx.HTTPError:
                return await self._resolve_unknown(env, correlation_id, plan.is_super)
            if resp.status_code >= 500:
                return await self._resolve_unknown(env, correlation_id, plan.is_super)
            if resp.status_code >= 400:
                limited = (
                    resp.status_code == 429 or parse_dhan_error(resp).code in RATE_LIMIT_CODES
                )
                if limited and attempt < 2:
                    await asyncio.sleep(1.0)  # refused outright, so sending again is safe
                    continue
                return _OrderState(status="REJECTED", error=await self._explain(resp, env))
            break

        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not data.get("orderId"):
            return await self._resolve_unknown(env, correlation_id, plan.is_super)
        state = _state_from_record(data)
        if state.status == "TRADED":
            state.filled_qty = quantity
        return state

    async def _wait_for_fills(
        self, session: AsyncSession, env: DhanEnv, rows: list[LiveOrderModel], within_s: float | None = None
    ) -> None:
        """Poll Dhan until every order is finished or the time limit passes."""
        deadline = time.monotonic() + (self._poll_timeout_s if within_s is None else within_s)
        waiting = [r for r in rows if r.broker_order_id and r.status not in FINAL_STATUSES]
        while waiting and time.monotonic() < deadline:
            await asyncio.sleep(max(self._poll_interval_s, 0.06 * len(waiting)))
            for row in list(waiting):
                try:
                    state = await self._lookup(
                        env,
                        order_id=row.broker_order_id,
                        correlation_id=None,
                        is_super=row.is_super_order,
                    )
                except (DhanBrokerError, DhanAuthError):
                    continue
                if state is not None:
                    self._apply_state(row, state)
                    if row.status in FINAL_STATUSES:
                        waiting.remove(row)
            await session.commit()

    # ----------------------------------------------------------- Basket checks

    async def _plan_legs(
        self,
        req: BatchOrderRequest,
        env: DhanEnv,
        quotes: dict[str, LegQuoteSchema],
        now_ist: datetime,
    ) -> list[_PlannedLeg]:
        """Check every leg before anything is sent. BUY legs come first for margin safety."""
        is_exit = req.action in EXIT_ACTIONS
        plans: list[_PlannedLeg] = []
        for index, instr in enumerate(req.legs):
            pcid = parse_contract_id(instr.contract_id)
            spec = get_instrument_spec(pcid.symbol, pcid.expiry or now_ist)
            if instr.lot_size is not None and instr.lot_size != spec.lot_size:
                raise DhanBrokerError(
                    f"Invalid lot_size={instr.lot_size} for {contract_name(instr.contract_id)} "
                    f"(expected {spec.lot_size})."
                )
            mapped = self._scrip.to_dhan(instr.contract_id)
            if mapped is None:
                raise DhanBrokerError(
                    f"{contract_name(instr.contract_id)} is not in Dhan's instrument list for today."
                )
            order_type = instr.order_type or req.order_type or "LIMIT"
            price, order_type = self._price_leg(req, instr, env, quotes, order_type, is_exit)
            is_super = is_super_instruction(instr) and not is_exit
            if is_super:
                self._check_super(instr, env, price)
            max_lots = max(1, spec.freeze_qty // spec.lot_size)
            chunks = [instr.lots]
            if req.slice_if_frozen and instr.lots > max_lots:
                full, rest = divmod(instr.lots, max_lots)
                chunks = [max_lots] * full + ([rest] if rest else [])
            plans.append(
                _PlannedLeg(
                    index=index,
                    instr=instr,
                    spec=spec,
                    segment=mapped[0],
                    security_id=mapped[1],
                    price=price,
                    order_type=order_type,
                    product=instr.product_type or req.product_type or "MARGIN",
                    is_super=is_super,
                    chunks=chunks,
                )
            )
        return sorted(plans, key=lambda p: p.instr.side != "BUY")

    @staticmethod
    def _price_leg(
        req: BatchOrderRequest,
        instr: OrderLegInstruction,
        env: DhanEnv,
        quotes: dict[str, LegQuoteSchema],
        order_type: str,
        is_exit: bool,
    ) -> tuple[Decimal, str]:
        tick = tick_of(instr.contract_id)

        def snap(px: float) -> Decimal:
            return Decimal(f"{round_to_tick(max(tick, px), tick):.2f}")

        if instr.limit_price is not None:
            return snap(float(instr.limit_price)), order_type
        quote = quotes.get(instr.contract_id)
        # Real money is only ever priced from a price Dhan just gave us, never a modelled one.
        if quote is None or (env == "LIVE" and not quote.is_live):
            if is_exit:
                return snap(float(instr.entry_price or tick)), "MARKET"
            raise DhanBrokerError(
                f"No live Dhan price for {contract_name(instr.contract_id)}. Enter a limit price yourself, or "
                "wait until live prices are back."
            )
        if req.smart is not None:
            return snap(start_price(quote)), order_type
        best = quote.ask if instr.side == "BUY" else quote.bid
        ref = best if best > 0 else quote.ltp
        ticks = req.limit_buffer_ticks if req.limit_buffer_ticks is not None else 2
        buffer = max(ticks * tick, ref * (req.limit_buffer_pct or 0) / 100)
        if is_exit:
            buffer = max(buffer, ref * _EXIT_BUFFER_FRACTION)
        return snap(ref + buffer if instr.side == "BUY" else ref - buffer), order_type

    @staticmethod
    def _check_super(instr: OrderLegInstruction, env: DhanEnv, price: Decimal) -> None:
        if env == "SANDBOX":
            raise DhanBrokerError("Dhan's sandbox does not support target/stop-loss super orders.")
        target, stop = instr.target_price, instr.stop_loss_price
        if not target or not stop:
            raise DhanBrokerError(
                "A Dhan super order needs both a target and a stop loss. Fill in both, or clear both."
            )
        good = stop < price < target if instr.side == "BUY" else target < price < stop
        if not good:
            want = "stop < price < target" if instr.side == "BUY" else "target < price < stop"
            raise DhanBrokerError(
                f"Target/stop are on the wrong side for a {instr.side}: need {want} "
                f"(got target {target}, price {price}, stop {stop})."
            )

    async def _check_exits(self, plans: list[_PlannedLeg], env: DhanEnv) -> None:
        """An exit may only reduce what Dhan says is open, in that position's own product type."""
        try:
            # Orders first: an exit that fills in between then shows up as a smaller position.
            # The other way round it would be missed and the position closed twice.
            orders = await self.fetch_orders(env)
            positions = await self.fetch_positions(env)
        except (DhanBrokerError, DhanAuthError):
            if env == "SANDBOX":
                return
            raise
        if env == "SANDBOX" and not positions:
            return
        supers = await self._list_super_orders(env)
        used: dict[tuple[str, str], int] = {}
        for plan in plans:
            sign = -1 if plan.instr.side == "BUY" else 1  # BUY closes a short, SELL closes a long
            held = [
                p
                for p in positions
                if p.security_id == plan.security_id
                and p.exchange_segment == plan.segment
                and p.net_qty * sign > 0
            ]
            name = plan.instr.contract_id
            if not held:
                raise DhanBrokerError(
                    f"Dhan shows no open position to exit for {name}. It may already be closed."
                )
            preferred = [p for p in held if p.product_type == plan.instr.product_type]
            position = (preferred or held)[0]
            plan.product = position.product_type
            key = (plan.security_id, plan.product)
            need = plan.instr.lots * plan.spec.lot_size
            in_flight = sum(
                o.quantity - o.filled_qty
                for o in orders
                if not o.is_super_order
                and o.security_id == plan.security_id
                and o.transaction_type == plan.instr.side
                and normalize_status(o.order_status) in WORKING_STATUSES
            )
            free = abs(position.net_qty) - in_flight - used.get(key, 0)
            if need > free:
                waiting = f", with {in_flight} already in pending exit orders" if in_flight else ""
                raise DhanBrokerError(
                    f"Cannot exit {need} of {name}: Dhan holds {abs(position.net_qty)}{waiting}."
                )
            used[key] = used.get(key, 0) + need
            for item in supers:
                if str(item.get("securityId")) != plan.security_id:
                    continue
                legs = self.super_legs_to_cancel(item)
                if not legs or legs == ["ENTRY_LEG"]:
                    continue
                if need < abs(position.net_qty):
                    raise DhanBrokerError(
                        f"{name} is protected by a super order, so it can only be exited in full. "
                        "Cancel the super order's target and stop first to exit part of it."
                    )
                # The stop goes last, so a failure half way still leaves it in place.
                plan.release += [(str(item["orderId"]), leg) for leg in sorted(legs, reverse=True)]

    # --------------------------------------------------------------- Execution

    async def execute_orders(
        self, session: AsyncSession, req: BatchOrderRequest, idempotency_key: UUID
    ) -> ExecutionResultSchema:
        contracts = {leg.contract_id for leg in req.legs}
        if req.action in EXIT_ACTIONS:
            async with self._alone(idempotency_key, *contracts):
                return await self._execute_orders_locked(session, req, idempotency_key)
        # Checking a new trade can wait for Dhan's history or for Telegram. An exit must not wait
        # behind that, so its contracts are taken only once it is time to send.
        async with self._entry_lock:
            if await self._root_row(session, idempotency_key) is None:
                await self._check_entry(session, req)
            async with self._alone(idempotency_key, *contracts):
                return await self._execute_orders_locked(session, req, idempotency_key)

    @contextlib.asynccontextmanager
    async def _alone(self, *names: str | UUID) -> AsyncIterator[None]:
        """One at a time per contract, until its orders are finished or have waited long enough.

        Two exits of one contract at once could both see the position open and close it twice. Other
        contracts don't wait: a stop loss must not stand behind an order that takes its time to fill.
        """
        while taken := [self._busy[n] for n in names if n in self._busy]:
            await taken[0].wait()
        done = asyncio.Event()
        self._busy |= dict.fromkeys(names, done)
        try:
            yield
        finally:
            for name in dict.fromkeys(names):
                del self._busy[name]
            done.set()

    async def _root_row(self, session: AsyncSession, key: UUID) -> LiveOrderModel | None:
        stmt = select(LiveOrderModel).where(LiveOrderModel.idempotency_key == key)
        return (await session.execute(stmt)).scalar_one_or_none()

    def _check_connection(self, env: DhanEnv) -> None:
        self._auth_headers()
        if env != "LIVE":
            return
        if self._tokens.force_mock_override:
            raise DhanAuthError("Dhan is disconnected in this app. Reconnect to place orders.")
        _, proxy_error = get_settings().egress_proxy_status()
        if proxy_error:
            raise DhanBrokerError(
                f"Order not sent: the static IP proxy is not set up correctly. {proxy_error}"
            )

    async def _check_entry(self, session: AsyncSession, req: BatchOrderRequest) -> None:
        env = resolve_dhan_env(req.trading_mode)
        self._check_connection(env)
        await self._scrip.ensure_loaded()
        if self._risk_guard is not None:
            await self._risk_guard.validate_pre_trade(
                session=session,
                req=req,
                env=env,
                fund_fetcher=self.fetch_fund_limits,
                position_fetcher=self.fetch_positions,
            )

    @staticmethod
    def _batch_ref(idempotency_key: UUID) -> str:
        return idempotency_key.hex[:20]  # correlation IDs are limited to 30 characters

    async def _batch_rows(self, session: AsyncSession, key: UUID) -> list[LiveOrderModel]:
        stmt = (
            select(LiveOrderModel)
            .where(LiveOrderModel.correlation_id.like(f"{self._batch_ref(key)}-%"))
            .order_by(LiveOrderModel.created_at)
        )
        return list((await session.execute(stmt)).scalars().all())

    async def _replay(
        self, session: AsyncSession, req: BatchOrderRequest, key: UUID, root: LiveOrderModel
    ) -> ExecutionResultSchema:
        """Same request again: report what happened to the first one. Nothing is sent."""
        rows = await self._refresh_batch(session, key, resolve_dhan_env(root.trading_mode))
        sent = {row.metadata_json.get("leg_index") for row in rows}
        result = self._build_result(req, key, rows, [i for i in range(len(req.legs)) if i not in sent])
        result.deduplicated = True
        return result

    async def batch_status(self, session: AsyncSession, key: UUID) -> ExecutionResultSchema | None:
        """What Dhan says now about every order sent under this key, or None if there was none."""
        async with self._alone(key):  # never read a batch that is still being sent
            root = (
                await session.execute(
                    select(LiveOrderModel).where(LiveOrderModel.idempotency_key == key)
                )
            ).scalar_one_or_none()
            if root is None:
                return None
            rows = await self._refresh_batch(session, key, resolve_dhan_env(root.trading_mode))
        req = BatchOrderRequest.model_construct(
            trading_mode=root.trading_mode, action=root.action, legs=[]
        )
        result = self._build_result(req, key, rows, [])
        result.deduplicated = True
        return result

    async def _refresh_batch(
        self, session: AsyncSession, key: UUID, env: DhanEnv
    ) -> list[LiveOrderModel]:
        rows = await self._batch_rows(session, key)
        for row in rows:
            unpriced = row.filled_qty and not row.fill_price and _age(row.created_at) < _PRICE_WITHIN
            if row.status in FINAL_STATUSES and not unpriced:
                continue
            try:
                state = await self._lookup(
                    env,
                    order_id=row.broker_order_id,
                    correlation_id=row.correlation_id,
                    is_super=row.is_super_order,
                )
            except (DhanBrokerError, DhanAuthError):
                state = None
            if state is not None:
                self._apply_state(row, state)
            elif row.status == "SUBMITTING":
                row.status = "UNKNOWN"
        if any(not r.broker_order_id and r.status == "UNKNOWN" and _age(r.created_at) >= _LOST_AFTER for r in rows):
            with contextlib.suppress(DhanBrokerError, DhanAuthError):
                book = await self.fetch_orders(env)
                for row in rows:
                    if _never_arrived(row, book):
                        row.status, row.oms_error = "REJECTED", "Dhan never received this order."
        await session.commit()
        return rows

    def _build_result(
        self,
        req: BatchOrderRequest,
        key: UUID,
        rows: list[LiveOrderModel],
        unsent: list[int],
        note: str | None = None,
    ) -> ExecutionResultSchema:
        fills: list[OrderFillSchema] = []
        realized = Decimal("0.00")
        for row in rows:
            status = normalize_status(row.status)
            fills.append(
                OrderFillSchema(
                    order_id=row.id,
                    parent_order_id=row.parent_order_id,
                    slice_index=row.slice_index,
                    total_slices=row.total_slices,
                    is_parent=False,
                    contract_id=row.contract_id,
                    side=row.side,  # type: ignore[arg-type]
                    action=row.action,
                    lots=row.lots,
                    quantity=row.quantity,
                    fill_price=row.fill_price or row.limit_price or Decimal(0),
                    price_known=bool(row.fill_price),
                    filled_qty=row.filled_qty,
                    status=status,
                    broker_order_id=row.broker_order_id,
                    is_super_order=row.is_super_order,
                    product_type=row.product_type,
                    oms_error=row.oms_error,
                    slippage_pct=slip_pct(row.metadata_json, row.side, row.fill_price) if row.filled_qty else None,
                    executed_at=row.executed_at,
                )
            )
            entry = row.metadata_json.get("entry_price")
            if req.action in EXIT_ACTIONS and entry is not None and row.filled_qty:
                diff = (row.fill_price or Decimal(0)) - Decimal(str(entry))
                realized += (diff if row.side == "SELL" else -diff) * row.filled_qty

        problems = [f for f in fills if f.status != "TRADED"]
        message = note
        if message is None and problems:
            message = "; ".join(
                f"{f.side} {contract_name(f.contract_id)}: {f.status}"
                + (f" ({f.filled_qty}/{f.quantity} filled)" if f.filled_qty else "")
                + (f" - {f.oms_error}" if f.oms_error else "")
                for f in problems[:4]
            )
        if message is None and unsent:
            message = f"{len(unsent)} leg(s) were not sent."
        return ExecutionResultSchema(
            idempotency_key=key,
            deduplicated=False,
            trading_mode=req.trading_mode,
            action=req.action,
            realized_pnl_delta=realized.quantize(Decimal("0.01")),
            fills=fills,
            complete=not problems and not unsent,
            message=message,
        )

    async def know_contracts(self, session: AsyncSession, contracts: set[str]) -> None:
        """Dhan's ids for contracts we hold. From our own orders when the full list is not there yet."""
        missing = {c for c in contracts if self._scrip.to_dhan(c) is None}
        if missing:
            rows = await session.execute(
                select(LiveOrderModel.contract_id, LiveOrderModel.exchange_segment, LiveOrderModel.security_id)
                .where(LiveOrderModel.environment == "LIVE", LiveOrderModel.contract_id.in_(missing))
                .distinct()
            )
            for contract_id, segment, security_id in rows.all():
                self._scrip.learn(contract_id, segment, security_id)
        if any(self._scrip.to_dhan(c) is None for c in contracts):
            await self._scrip.ensure_loaded()

    async def _known_ids(self, session: AsyncSession, req: BatchOrderRequest) -> tuple[Any, Any]:
        """Unknown strategy/parent links are dropped so a database error can't follow a live order."""
        strategy_id = req.strategy_id
        if strategy_id and await session.get(StrategyModel, strategy_id) is None:
            strategy_id = None
        parent_id = req.parent_order_id
        if parent_id and await session.get(LiveOrderModel, parent_id) is None:
            parent_id = None
        return strategy_id, parent_id

    def _halted(self, is_exit: bool) -> bool:
        """Entries stop with the kill switch. Exits stop only while an emergency exit is already
        closing everything, because both would close the same position."""
        guard = self._risk_guard
        if guard is None:
            return False
        return guard.exit_running if is_exit else guard.daily_kill_switch_active

    async def _execute_orders_locked(
        self, session: AsyncSession, req: BatchOrderRequest, idempotency_key: UUID
    ) -> ExecutionResultSchema:
        if self._account_id is not None or req.order_type == "MARKET":
            req = req.model_copy(update={"smart": None})
        root = await self._root_row(session, idempotency_key)
        if root is not None:
            return await self._replay(session, req, idempotency_key, root)

        env = resolve_dhan_env(req.trading_mode)
        is_exit = req.action in EXIT_ACTIONS
        if is_exit:
            self._auth_headers()
        else:
            self._check_connection(env)
        if self._risk_guard is not None:
            if is_exit:
                self._risk_guard.arm(env)
            else:  # things may have changed while the checks ran
                self._risk_guard.check_entries_allowed(env)

        now_ist = datetime.now(IST)
        wanted = [leg.contract_id for leg in req.legs]
        quotes: dict[str, LegQuoteSchema] = {}
        if is_exit:
            await self.know_contracts(session, set(wanted))
            try:  # without a price it goes out as a market order
                async with asyncio.timeout(_EXIT_PRICE_WAIT_S):
                    quotes = await self._market.get_contract_quotes(wanted, as_of=now_ist)
            except Exception as exc:  # noqa: BLE001 - whatever is wrong with prices, an exit goes on
                logger.warning("Exit without a price: %s", exc.__class__.__name__)
        else:
            await self._scrip.ensure_loaded()
            quotes = await self._market.get_contract_quotes(wanted, as_of=now_ist)
        plans = await self._plan_legs(req, env, quotes, now_ist)
        if is_exit:
            await self._check_exits(plans, env)
        strategy_id, parent_link = await self._known_ids(session, req)

        slips = {c: at_command(q, self._market.spot_now(parse_contract_id(c).symbol)) for c, q in quotes.items()}
        smart = None if req.smart is None else _Smart(self, session, env, req.smart, is_exit, plans)
        rows: list[LiveOrderModel] = []
        root_used = False

        def next_key(label: str) -> UUID:
            nonlocal root_used
            if not root_used:
                root_used = True
                return idempotency_key
            return uuid.uuid5(idempotency_key, label)

        def new_row(plan: _PlannedLeg, lots: int, **extra: Any) -> LiveOrderModel:
            entry = plan.instr.entry_price
            quote = quotes.get(plan.instr.contract_id)
            live = quote is not None and quote.is_live
            return LiveOrderModel(
                account_id=self._account_id,
                strategy_id=strategy_id,
                trading_mode=req.trading_mode,
                environment=env,
                contract_id=plan.instr.contract_id,
                exchange_segment=plan.segment,
                security_id=plan.security_id,
                side=plan.instr.side,
                action=req.action,
                product_type=plan.product,
                order_type=plan.order_type,
                is_super_order=plan.is_super,
                lots=lots,
                quantity=lots * plan.spec.lot_size,
                limit_price=plan.price,
                target_price=plan.instr.target_price,
                stop_loss_price=plan.instr.stop_loss_price,
                trailing_jump=plan.instr.trailing_jump,
                status="SUBMITTING",
                filled_qty=0,
                executed_at=now_ist,
                metadata_json={
                    "is_parent": "correlation_id" not in extra,
                    "batch_idempotency_key": str(idempotency_key),
                    "leg_id": plan.instr.leg_id,
                    "leg_index": plan.index,
                    "entry_price": str(entry) if entry is not None else None,
                    # The market when the order was sent, to judge the fill by later.
                    "bid": quote.bid if quote is not None and live else None,
                    "ask": quote.ask if quote is not None and live else None,
                    "slip": slips.get(plan.instr.contract_id) if live else None,
                },
                **extra,
            )

        released: set[tuple[str, str]] = set()

        def finish(done: int, note: str | None) -> ExecutionResultSchema:
            if smart is not None:
                self.board.end(smart.works)
            unsent = [p.index for p in plans[done:]]
            result = self._build_result(req, idempotency_key, rows, unsent, note)
            closed = {
                cid: all(r.status == "TRADED" for r in rows if r.contract_id == cid)
                for cid in {r.contract_id for r in rows}
            }
            bare = {
                p.instr.contract_id
                for p in plans
                if released.intersection(p.release) and not closed.get(p.instr.contract_id, False)
            }
            if bare:
                warning = (
                    f"{', '.join(sorted(bare))} has NO stop loss at Dhan now: it was removed for "
                    "this exit, which has not filled. Exit again or place a new stop."
                )
                result.message = f"{result.message} {warning}" if result.message else warning
            return result

        needs_hedge_check = any(p.instr.side == "SELL" for p in plans)
        for position, plan in enumerate(plans):
            if self._halted(is_exit):
                if not rows:
                    raise KillSwitchEngagedError(
                        "The emergency exit is still closing everything, so nothing was sent. Look again in a few seconds."
                        if is_exit
                        else "Kill switch was pressed; nothing was sent."
                    )
                return finish(position, "Kill switch was pressed; the remaining legs were not sent.")

            # Leftover target/stop legs would open a fresh position after the exit.
            try:
                for order_id, leg_name in plan.release:
                    if (order_id, leg_name) not in released:
                        await self._delete(
                            f"{base_url_for_env(env)}/super/orders/{order_id}/{leg_name}", env
                        )
                        released.add((order_id, leg_name))
            except (DhanBrokerError, DhanAuthError) as exc:
                why = f"{contract_name(plan.instr.contract_id)} was not exited: could not remove its stop ({exc})."
                if not rows:
                    raise DhanBrokerError(why) from exc
                return finish(position, why)

            parent: LiveOrderModel | None = None
            if len(plan.chunks) > 1:
                parent = new_row(
                    plan,
                    plan.instr.lots,
                    idempotency_key=next_key(f"leg:{plan.index}:parent"),
                    parent_order_id=parent_link,
                    slice_index=0,
                    total_slices=len(plan.chunks),
                )
                session.add(parent)
                await session.flush()

            leg_rows: list[LiveOrderModel] = []
            stopped = False
            if smart is not None:
                await smart.ready(plan)
            for number, lots in enumerate(plan.chunks, start=1):
                if number > 1 and self._halted(is_exit):
                    stopped = True
                    break
                corr = f"{self._batch_ref(idempotency_key)}-{plan.index}-{number}"
                row = new_row(
                    plan,
                    lots,
                    idempotency_key=next_key(f"leg:{plan.index}:slice:{number}"),
                    parent_order_id=parent.id if parent is not None else parent_link,
                    slice_index=number if parent is not None else 0,
                    total_slices=len(plan.chunks),
                    correlation_id=corr,
                )
                session.add(row)
                try:
                    await session.commit()  # on record before Dhan hears about it
                except IntegrityError:
                    # Another request is placing this order. Answered as 409, which the screen
                    # looks up instead of treating as "nothing was sent".
                    await session.rollback()
                    raise
                self._apply_state(row, await self._submit(env, plan, row.quantity, corr, is_exit))
                leg_rows.append(row)
                rows.append(row)
                if smart is not None:
                    smart.sent(plan, row)
                await session.commit()
                if row.status in ("REJECTED", "UNKNOWN"):
                    stopped = number < len(plan.chunks)
                    break  # the next slice would meet the same problem

            is_hedge = plan.instr.side == "BUY" and needs_hedge_check
            if is_hedge:
                if smart is not None:
                    await smart.work(leg_rows)
                await self._wait_for_fills(session, env, leg_rows)
                if not is_exit:
                    await self._cancel_unfilled(session, env, leg_rows)
            if parent is not None:
                self._roll_up_parent(parent, leg_rows)
                await session.commit()

            hedge_failed = is_hedge and (stopped or any(r.status != "TRADED" for r in leg_rows))
            if hedge_failed:
                bad = next((r for r in leg_rows if r.status != "TRADED"), leg_rows[-1])
                filled = sum(r.filled_qty for r in leg_rows)
                name = contract_name(plan.instr.contract_id)
                why = bad.oms_error or (
                    "The price moved away" if bad.status == "CANCELLED" else "Dhan has not confirmed it"
                )
                note = f"{name} could not be bought{' completely' if filled else ''}, so nothing was sold. {why.rstrip('.')}."
                if filled:
                    note += f" {filled} of it did fill."
                return finish(position + 1, note)

        if smart is not None:
            await smart.work(rows)
        await self._wait_for_fills(session, env, rows)
        await self._refresh_parents(session, rows)
        return finish(len(plans), None)

    async def reprice(self, env: DhanEnv, row: LiveOrderModel, price: float | None) -> bool:
        """Change the price of an order that is still waiting; None makes it a market order."""
        client_id, _ = self._auth_headers()
        px = None if price is None else round_to_tick(max(price, tick_of(row.contract_id)), tick_of(row.contract_id))
        await self._pace()
        body = {
            "dhanClientId": client_id,
            "orderId": row.broker_order_id,
            "orderType": "MARKET" if px is None else "LIMIT",
            "legName": "",
            "quantity": row.quantity,
            "price": px or 0.0,
            "disclosedQuantity": 0,
            "triggerPrice": 0.0,
            "validity": "DAY",
        }
        try:
            resp = await self._request("PUT", f"{base_url_for_env(env)}/orders/{row.broker_order_id}", body)
        except DhanBrokerError as exc:
            logger.info("A price was not changed: %s", exc)
            return False
        if resp.status_code >= 400:
            logger.info("A price was not changed: %s", await self._explain(resp, env))
            return False
        row.limit_price = row.limit_price if px is None else Decimal(f"{px:.2f}")
        return True

    async def _refresh_parents(self, session: AsyncSession, rows: list[LiveOrderModel]) -> None:
        grouped: dict[UUID, list[LiveOrderModel]] = {}
        for row in rows:
            if row.slice_index >= 1 and row.parent_order_id is not None:
                grouped.setdefault(row.parent_order_id, []).append(row)
        for parent_id, children in grouped.items():
            parent = await session.get(LiveOrderModel, parent_id)
            if parent is not None:
                self._roll_up_parent(parent, children)
        await session.commit()

    async def _cancel_unfilled(
        self, session: AsyncSession, env: DhanEnv, rows: list[LiveOrderModel]
    ) -> None:
        """Withdraw a hedge that did not fill, so it cannot fill alone later."""
        working = [r for r in rows if r.status in WORKING_STATUSES and r.broker_order_id]
        for row in working:
            leg = "/ENTRY_LEG" if row.is_super_order else ""
            path = "super/orders" if row.is_super_order else "orders"
            url = f"{base_url_for_env(env)}/{path}/{row.broker_order_id}{leg}"
            try:
                await self._delete(url, env)
            except (DhanBrokerError, DhanAuthError) as exc:
                row.oms_error = f"Could not cancel: {exc}"
        if working:
            await self._wait_for_fills(session, env, working)  # it may have filled just in time
            await session.commit()


class _Smart:
    """Works the price of the orders of one request, see services/smart_order."""

    def __init__(
        self,
        broker: DhanExecutionProvider,
        session: AsyncSession,
        env: DhanEnv,
        rule: SmartRule,
        is_exit: bool,
        plans: list[_PlannedLeg],
    ) -> None:
        self._broker, self._session, self._env, self._rule, self._is_exit = broker, session, env, rule, is_exit
        self._plans: dict[UUID, _PlannedLeg] = {}
        self._changes: dict[UUID, int] = {}
        self.works: list[Work] = []
        self._began = time.monotonic()
        for plan in plans:
            plan.start = float(plan.price)

    async def _quotes(self, contracts: set[str]) -> dict[str, LegQuoteSchema]:
        try:
            quotes = await self._broker._market.get_contract_quotes(sorted(contracts), as_of=datetime.now(IST))
        except Exception as exc:  # noqa: BLE001 - without prices the order goes on as it is
            logger.warning("Smart order without a price: %s", exc.__class__.__name__)
            return {}
        return {c: q for c, q in quotes.items() if q.is_live and q.ltp > 0}

    def _within(self, plan: _PlannedLeg, price: float) -> float:
        if self._is_exit or not plan.start:
            return price
        limit = worst(plan.instr.side, plan.start, self._rule.max_worse_pct)
        return min(price, limit) if plan.instr.side == "BUY" else max(price, limit)

    async def ready(self, plan: _PlannedLeg) -> None:
        """Right before it is sent: the price of this moment, and for a new trade a little time for a wide gap."""
        cid, side = plan.instr.contract_id, plan.instr.side
        if plan.order_type == "MARKET" or plan.instr.limit_price is not None or plan.is_super:
            return
        board, tick = self._broker.board, tick_of(cid)
        work = board.begin(cid, side, self._env == "LIVE", not self._is_exit, float(plan.price))
        self.works.append(work)
        try:
            while True:
                quote = (await self._quotes({cid})).get(cid)
                if quote is not None:
                    plan.price = Decimal(f"{round_to_tick(self._within(plan, start_price(quote)), tick):.2f}")
                    work.price = float(plan.price)
                left = self._began + wait_for_gap(self._rule) - time.monotonic()
                if self._is_exit or work.asked or left <= 0 or not is_wide(quote, tick) or self._broker._halted(False):
                    break
                work.waiting = True
                await asyncio.sleep(min(left, self._broker._poll_interval_s))
            work.waiting = False
        except BaseException:
            board.end([work])
            raise

    def sent(self, plan: _PlannedLeg, row: LiveOrderModel) -> None:
        if plan.order_type != "MARKET" and plan.instr.limit_price is None and not plan.is_super:
            self._plans[row.id] = plan

    async def work(self, rows: list[LiveOrderModel]) -> None:
        mine = [r for r in rows if r.id in self._plans]
        contracts = {r.contract_id: self._plans[r.id].instr.side for r in mine}
        board, live = self._broker.board, self._env == "LIVE"
        works = {
            c: board.of(c, live) or board.begin(c, side, live, not self._is_exit, self._plans[next(r.id for r in mine if r.contract_id == c)].start)
            for c, side in contracts.items()
        }
        began, patience = time.monotonic(), self._rule.patience_s
        try:
            while waiting := [r for r in mine if r.broker_order_id and r.status not in FINAL_STATUSES]:
                elapsed = time.monotonic() - began
                if self._broker._halted(self._is_exit):
                    return
                asked = {c: w.asked for c, w in works.items()}
                over = [r for r in waiting if elapsed >= patience or asked[r.contract_id]]
                if over:
                    await self._finish(over, asked)
                    waiting = [r for r in waiting if r not in over]
                    mine = [r for r in mine if r not in over]
                    continue
                quotes = await self._quotes({r.contract_id for r in waiting})
                for row in waiting:
                    if (quote := quotes.get(row.contract_id)) is not None:
                        await self._step(row, quote, works[row.contract_id], step_at(elapsed, patience))
                await asyncio.sleep(max(self._broker._poll_interval_s, 0.06 * len(waiting)))
                await self._look(waiting)
        finally:
            board.end(works.values())

    async def _look(self, rows: list[LiveOrderModel]) -> None:
        for row in rows:
            with contextlib.suppress(DhanBrokerError, DhanAuthError):
                state = await self._broker._lookup(
                    self._env, order_id=row.broker_order_id, correlation_id=None, is_super=False
                )
                if state is not None:
                    self._broker._apply_state(row, state)
        await self._session.commit()

    async def _step(self, row: LiveOrderModel, quote: LegQuoteSchema, work: Work, step: int) -> None:
        plan, tick = self._plans[row.id], tick_of(row.contract_id)
        wanted = round_to_tick(self._within(plan, price_at(step, row.side, quote)), tick)
        now, way = float(row.limit_price or 0), 1 if row.side == "BUY" else -1
        new_step, work.step = step > work.step, max(step, work.step)
        # A better price fills at once anyway, and Dhan allows only so many changes of one order.
        if (wanted - now) * way < tick * 0.99:
            return
        if self._changes.get(row.id, 0) >= (_MOST_CHANGES if new_step else _MOST_CHANGES - 2):
            return
        self._changes[row.id] = self._changes.get(row.id, 0) + 1
        if await self._broker.reprice(self._env, row, wanted):
            work.price = wanted
        await self._session.commit()

    async def _finish(self, rows: list[LiveOrderModel], asked: dict[str, str]) -> None:
        """Out of time, or the user decided. An exit gets done; a new trade is given up."""
        give_up = [r for r in rows if asked[r.contract_id] == "CANCEL" or (not self._is_exit and asked[r.contract_id] != "FILL")]
        now = [r for r in rows if r not in give_up]
        as_market = [r for r in now if await self._broker.reprice(self._env, r, None)]
        if as_market:
            await self._broker._wait_for_fills(self._session, self._env, as_market, min(_MARKET_FILLS_WITHIN_S, self._broker._poll_timeout_s))
        # Refused as a market order, or accepted and still not done: a limit past the other side does the same.
        left = [r for r in now if r.status not in FINAL_STATUSES]
        for row in left:
            quote = (await self._quotes({row.contract_id})).get(row.contract_id)
            if quote is not None:
                far = quote.ask if row.side == "BUY" else quote.bid
                await self._broker.reprice(self._env, row, worst(row.side, far or quote.ltp, 5))
        await self._session.commit()
        if left:
            await self._broker._wait_for_fills(self._session, self._env, left)
        if give_up:
            await self._broker._cancel_unfilled(self._session, self._env, give_up)
            for row in give_up:
                if row.status == "CANCELLED" and not row.oms_error:
                    row.oms_error = (
                        "Cancelled by you"
                        if asked[row.contract_id] == "CANCEL"
                        else f"It did not fill within {self._rule.max_worse_pct:g}% of the price at your click"
                    )
            await self._session.commit()


class CompositeExecutionProvider:
    """Routes SIMULATOR/PAPER_LIVE to VirtualSimulatorBroker and DHAN_* to DhanExecutionProvider."""

    def __init__(
        self,
        virtual_broker: Any,
        dhan_broker: DhanExecutionProvider,
        risk_guard: RiskGuardService | None = None,
    ) -> None:
        self._virtual = virtual_broker
        self._virtual.board = dhan_broker.board
        self._dhan = dhan_broker
        self._risk_guard = risk_guard

    async def execute_orders(
        self, session: AsyncSession, req: BatchOrderRequest, idempotency_key: UUID
    ) -> ExecutionResultSchema:
        if req.trading_mode in ("DHAN_SANDBOX", "SANDBOX", "DHAN_LIVE", "LIVE"):
            return await self._dhan.execute_orders(session, req, idempotency_key)
        if self._risk_guard is not None and req.trading_mode == "PAPER_LIVE":
            await self._risk_guard.validate_paper_trade(req)
            if self._risk_guard.discipline is not None and req.action not in EXIT_ACTIONS:
                await self._risk_guard.discipline.check(session, req, live=False)
        return await self._virtual.execute_orders(session, req, idempotency_key)
