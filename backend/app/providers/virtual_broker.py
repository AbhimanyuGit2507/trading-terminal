"""VirtualSimulatorBroker: idempotent, tick-snapped, freeze-sliced ExecutionProvider."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import IST, get_instrument_spec, round_to_tick, tick_of, to_ist
from app.core.config import get_settings
from app.core.contracts import contract_name, parse_contract_id
from app.db.models import VirtualOrderModel
from app.providers.base import MarketDataProvider
from app.schemas.domain import (
    BatchOrderRequest,
    ExecutionResultSchema,
    LegQuoteSchema,
    OrderFillSchema,
)
from app.services.slippage import at_command, slip_pct
from app.services.smart_order import (
    WorkBoard,
    is_wide,
    price_at,
    start_price,
    step_at,
    wait_for_gap,
    worst,
)


class KillSwitchEngagedError(RuntimeError):
    """Raised when execution is attempted while kill switch is active."""


class TradingModeMismatchError(RuntimeError):
    """Raised when live/sandbox execution is requested under simulator mode."""


def _compute_realized_delta(
    action: str,
    order_side: str,
    qty: int,
    fill_price: Decimal,
    entry_price: Decimal | None,
) -> Decimal:
    if entry_price is None or action not in (
        "PARTIAL_EXIT",
        "SQUARE_OFF_ALL",
        "FLIP_SIDE",
        "SETTLED_AT_EXPIRY",
    ):
        return Decimal("0.00")
    # Order side is the closing order side:
    # BUY closes an existing SELL leg -> PnL = (entry - fill) * qty
    # SELL closes an existing BUY leg -> PnL = (fill - entry) * qty
    if order_side == "BUY":
        pnl = (entry_price - fill_price) * Decimal(qty)
    else:
        pnl = (fill_price - entry_price) * Decimal(qty)
    return pnl.quantize(Decimal("0.01"))


class VirtualSimulatorBroker:
    """Simulated ExecutionProvider backed by PostgreSQL virtual_orders ledger."""

    def __init__(self, market_provider: MarketDataProvider, account_id: str | None = None) -> None:
        self._market = market_provider
        self._account_id = account_id  # None is the main account
        self.board = WorkBoard()
        self.look_every_s = 0.3

    async def _work(
        self, req: BatchOrderRequest, quotes: dict[str, LegQuoteSchema], as_of: datetime
    ) -> dict[str, float]:
        """What a smart order would have got: each step counts only once the other side comes to its price."""
        assert req.smart is not None
        rule, opening = req.smart, req.action == "OPEN_LEGS"
        got: dict[str, float] = {}
        for side in ("BUY", "SELL"):  # bought ones first, like with real money
            legs = [i.contract_id for i in req.legs if i.side == side and i.limit_price is None and i.contract_id in quotes]
            works = {c: self.board.begin(c, side, False, opening, start_price(quotes[c])) for c in legs}
            began = time.monotonic()
            gap_until = wait_for_gap(rule) if opening else 0.0
            try:
                while left := [c for c in works if c not in got]:
                    now = time.monotonic() - began
                    fresh = {c: q for c, q in (await self._market.get_contract_quotes(left, as_of=datetime.now(as_of.tzinfo))).items() if q.ltp > 0}
                    for c in left:
                        quote, work = fresh.get(c, quotes[c]), works[c]
                        far = (quote.ask if side == "BUY" else quote.bid) or quote.ltp
                        if work.asked == "CANCEL":
                            raise ValueError("Cancelled by you. Nothing was traded.")
                        if work.asked == "FILL":
                            got[c] = far
                            continue
                        work.waiting = now < gap_until and is_wide(quote, tick_of(c))
                        if work.waiting:
                            continue
                        work.step = step_at(now, rule.patience_s)
                        work.price, limit = price_at(work.step, side, quote), worst(side, start_price(quotes[c]), rule.max_worse_pct)
                        beyond = opening and (work.price > limit if side == "BUY" else work.price < limit)
                        if beyond:
                            work.price = limit
                        if far <= work.price + 1e-9 if side == "BUY" else far >= work.price - 1e-9:
                            got[c] = far
                        elif now >= rule.patience_s:
                            if opening:
                                raise ValueError(
                                    f"{contract_name(c)} moved more than {rule.max_worse_pct:g}% away from the price at your "
                                    "click, so nothing was traded."
                                )
                            got[c] = far
                    if any(c not in got for c in works):
                        await asyncio.sleep(self.look_every_s)
            finally:
                self.board.end(works.values())
        return got

    async def execute_orders(
        self,
        session: AsyncSession,
        req: BatchOrderRequest,
        idempotency_key: UUID,
    ) -> ExecutionResultSchema:
        settings = get_settings()
        exiting = req.action in ("PARTIAL_EXIT", "SQUARE_OFF_ALL")
        if settings.kill_switch_engaged and not exiting:
            raise KillSwitchEngagedError("Execution blocked: global kill switch is engaged.")
        if req.trading_mode == "LIVE" and settings.trading_mode != "LIVE":
            raise TradingModeMismatchError(
                f"Cannot execute LIVE order when backend TRADING_MODE={settings.trading_mode}."
            )

        # 1. Idempotency check against Postgres unique index
        existing_stmt = select(VirtualOrderModel).where(
            VirtualOrderModel.idempotency_key == idempotency_key
        )
        existing_root = (await session.execute(existing_stmt)).scalar_one_or_none()
        if existing_root is not None:
            cached = existing_root.metadata_json.get("cached_result")
            if cached is not None:
                parsed = ExecutionResultSchema.model_validate(cached)
                return parsed.model_copy(update={"deduplicated": True})

        eval_dt = to_ist(req.as_of) if req.as_of is not None else datetime.now(IST)
        contract_ids = [leg.contract_id for leg in req.legs]
        quotes = await self._market.get_contract_quotes(contract_ids, as_of=eval_dt)
        slips = {c: at_command(q, self._market.spot_now(parse_contract_id(c).symbol)) for c, q in quotes.items()}
        worked: dict[str, float] = {}
        if req.smart is not None and req.trading_mode == "PAPER_LIVE" and self._account_id is None:
            worked = await self._work(req, quotes, eval_dt)

        fills: list[OrderFillSchema] = []
        total_realized_delta = Decimal("0.00")
        root_row: VirtualOrderModel | None = None

        for leg_idx, instr in enumerate(req.legs):
            parsed_cid = parse_contract_id(instr.contract_id)
            spec = get_instrument_spec(parsed_cid.symbol, parsed_cid.expiry or eval_dt)
            lot_size = instr.lot_size or spec.lot_size
            total_qty = instr.lots * lot_size

            if instr.limit_price is not None:
                raw_px = float(instr.limit_price)
            elif instr.contract_id in worked:
                raw_px = worked[instr.contract_id]
            elif instr.contract_id in quotes and quotes[instr.contract_id].ltp > 0:
                q = quotes[instr.contract_id]
                if req.trading_mode == "PAPER_LIVE":
                    # Fill at live Bid/Ask (Ask for BUY, Bid for SELL) with LTP fallback
                    raw_px = (q.ask if instr.side == "BUY" and q.ask > 0 else (q.bid if instr.side == "SELL" and q.bid > 0 else q.ltp))
                else:
                    raw_px = q.ltp
            else:
                raise ValueError(
                    f"No price is available for {contract_name(instr.contract_id)} right now, so nothing was "
                    "traded. Try again when prices are back, or enter a price yourself."
                )

            slip = slips.get(instr.contract_id)
            if slip is not None:
                slip = {**slip, "spot_done": self._market.spot_now(parsed_cid.symbol)}
            if req.action == "SETTLED_AT_EXPIRY" and raw_px <= 0.0:
                snapped_px = Decimal("0.00")
            else:
                snapped_px = Decimal(f"{round_to_tick(raw_px, tick_of(instr.contract_id)):.2f}")
            total_realized_delta += _compute_realized_delta(
                req.action, instr.side, total_qty, snapped_px, instr.entry_price
            )

            max_lots_per_slice = max(1, spec.freeze_qty // lot_size)
            needs_slicing = req.slice_if_frozen and total_qty > spec.freeze_qty

            if needs_slicing:
                chunks: list[int] = []
                remaining = instr.lots
                while remaining > 0:
                    take = min(remaining, max_lots_per_slice)
                    chunks.append(take)
                    remaining -= take

                parent_key = (
                    idempotency_key
                    if leg_idx == 0
                    else uuid.uuid5(idempotency_key, f"leg:{leg_idx}:parent")
                )
                parent_row = VirtualOrderModel(
                    account_id=self._account_id,
                    strategy_id=req.strategy_id,
                    idempotency_key=parent_key,
                    parent_order_id=req.parent_order_id,
                    slice_index=0,
                    total_slices=len(chunks),
                    trading_mode=req.trading_mode,
                    contract_id=instr.contract_id,
                    side=instr.side,
                    action=req.action,
                    lots=instr.lots,
                    quantity=total_qty,
                    limit_price=instr.limit_price,
                    fill_price=snapped_px,
                    status="FILLED",
                    metadata_json={
                        "is_parent": True,
                        "batch_idempotency_key": str(idempotency_key),
                        "leg_id": instr.leg_id,
                        "slip": slip,
                    },
                    executed_at=eval_dt,
                )
                session.add(parent_row)
                await session.flush()
                if root_row is None:
                    root_row = parent_row

                fills.append(
                    OrderFillSchema(
                        order_id=parent_row.id,
                        parent_order_id=parent_row.parent_order_id,
                        slice_index=0,
                        total_slices=len(chunks),
                        is_parent=True,
                        contract_id=parent_row.contract_id,
                        side=instr.side,
                        action=req.action,
                        lots=parent_row.lots,
                        quantity=parent_row.quantity,
                        fill_price=snapped_px,
                        filled_qty=parent_row.quantity,
                        status="FILLED",
                        executed_at=eval_dt,
                    )
                )

                for s_idx, slice_lots in enumerate(chunks, start=1):
                    slice_qty = slice_lots * lot_size
                    child_key = uuid.uuid5(idempotency_key, f"leg:{leg_idx}:slice:{s_idx}")
                    child_row = VirtualOrderModel(
                        account_id=self._account_id,
                        strategy_id=req.strategy_id,
                        idempotency_key=child_key,
                        parent_order_id=parent_row.id,
                        slice_index=s_idx,
                        total_slices=len(chunks),
                        trading_mode=req.trading_mode,
                        contract_id=instr.contract_id,
                        side=instr.side,
                        action=req.action,
                        lots=slice_lots,
                        quantity=slice_qty,
                        limit_price=instr.limit_price,
                        fill_price=snapped_px,
                        status="FILLED",
                        metadata_json={
                            "is_parent": False,
                            "batch_idempotency_key": str(idempotency_key),
                            "leg_id": instr.leg_id,
                            "slip": slip,
                        },
                        executed_at=eval_dt,
                    )
                    session.add(child_row)
                    await session.flush()
                    fills.append(
                        OrderFillSchema(
                            order_id=child_row.id,
                            parent_order_id=parent_row.id,
                            slice_index=s_idx,
                            total_slices=len(chunks),
                            is_parent=False,
                            contract_id=child_row.contract_id,
                            side=instr.side,
                            action=req.action,
                            lots=slice_lots,
                            quantity=slice_qty,
                            fill_price=snapped_px,
                            filled_qty=slice_qty,
                            status="FILLED",
                            slippage_pct=slip_pct({"slip": slip}, instr.side, snapped_px),
                            executed_at=eval_dt,
                        )
                    )
            else:
                row_key = (
                    idempotency_key
                    if leg_idx == 0
                    else uuid.uuid5(idempotency_key, f"leg:{leg_idx}:single")
                )
                order_row = VirtualOrderModel(
                    account_id=self._account_id,
                    strategy_id=req.strategy_id,
                    idempotency_key=row_key,
                    parent_order_id=req.parent_order_id,
                    slice_index=0,
                    total_slices=1,
                    trading_mode=req.trading_mode,
                    contract_id=instr.contract_id,
                    side=instr.side,
                    action=req.action,
                    lots=instr.lots,
                    quantity=total_qty,
                    limit_price=instr.limit_price,
                    fill_price=snapped_px,
                    status="FILLED",
                    metadata_json={
                        "is_parent": False,
                        "batch_idempotency_key": str(idempotency_key),
                        "leg_id": instr.leg_id,
                        "slip": slip,
                    },
                    executed_at=eval_dt,
                )
                session.add(order_row)
                await session.flush()
                if root_row is None:
                    root_row = order_row
                fills.append(
                    OrderFillSchema(
                        order_id=order_row.id,
                        parent_order_id=order_row.parent_order_id,
                        slice_index=0,
                        total_slices=1,
                        is_parent=False,
                        contract_id=order_row.contract_id,
                        side=instr.side,
                        action=req.action,
                        lots=order_row.lots,
                        quantity=order_row.quantity,
                        fill_price=snapped_px,
                        filled_qty=order_row.quantity,
                        status="FILLED",
                        slippage_pct=slip_pct({"slip": slip}, instr.side, snapped_px),
                        executed_at=eval_dt,
                    )
                )

        result = ExecutionResultSchema(
            idempotency_key=idempotency_key,
            deduplicated=False,
            trading_mode=req.trading_mode,
            action=req.action,
            realized_pnl_delta=total_realized_delta.quantize(Decimal("0.01")),
            fills=fills,
        )

        if root_row is not None:
            meta = dict(root_row.metadata_json)
            meta["cached_result"] = result.model_dump(mode="json")
            root_row.metadata_json = meta

        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            re_existing = (await session.execute(existing_stmt)).scalar_one_or_none()
            if re_existing is not None and "cached_result" in re_existing.metadata_json:
                parsed = ExecutionResultSchema.model_validate(
                    re_existing.metadata_json["cached_result"]
                )
                return parsed.model_copy(update={"deduplicated": True})
            raise

        return result
