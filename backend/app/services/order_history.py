"""Every order in one list: paper, practice and real ones, and what was traded in the Dhan app itself.

An order belongs to a saved strategy, to a trade of the Intraday page, or to nothing that was kept.
Cut-up orders are one line. Dhan's own trades are left out where this app sent the order.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Float,
    Numeric,
    String,
    and_,
    bindparam,
    case,
    cast,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.calendar import IST
from app.core.contracts import parse_contract_id
from app.db.models import (
    BrokerTradeModel,
    IntradayTradeModel,
    LiveOrderModel,
    StrategyModel,
    VirtualOrderModel,
)
from app.schemas.domain import (
    OrderGroupSchema,
    OrderHistoryResponse,
    OrderLineSchema,
    OrderStep,
    OrderTotalsSchema,
)
from app.schemas.guards import LegSlippageSchema, StrategySlippageSchema
from app.services.slippage import slip_pct

INTRADAY, DHAN_APP, LOOSE = "intraday", "dhan", "none"
_NAMES = {INTRADAY: "Assisted Execution", DHAN_APP: "Dhan app", LOOSE: "Not saved as a strategy"}
_MODES = {
    "real": ("DHAN_LIVE", "LIVE"),
    "paper": ("PAPER_LIVE", "PAPER"),
    "sandbox": ("DHAN_SANDBOX", "SANDBOX"),
    "practice": ("SIMULATOR",),
}
_KIND = {mode: kind for kind, modes in _MODES.items() for mode in modes}
_FILLED = ("FILLED", "TRADED")
_REFUSED = ("REJECTED", "CANCELLED", "EXPIRED")
_INTRADAY_DONE = ("CLOSED", "FAILED")
_SLIP = ("price", "spot", "spot_done", "delta")  # see slippage.py
_COPY_EXITS = 3  # exits sent only to copied accounts; more than one or two never happens


@dataclass(slots=True)
class _Intraday:
    """Which Intraday trade an order was for, by the key it was sent under."""

    name: str
    entry: bool
    open: bool
    reason: str | None


@dataclass(slots=True)
class _Filter:
    since: date | None
    until: date | None
    money: str
    strategy: str | None
    open_only: bool


@dataclass(slots=True)
class _Strategy:
    name: str
    open: bool
    earned: Decimal


@dataclass(slots=True)
class _Known:
    """What the orders in the list can belong to."""

    strategies: dict[uuid.UUID, _Strategy] = field(default_factory=dict)
    intraday: dict[str, _Intraday] = field(default_factory=dict)


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), IST).astimezone(UTC)


def _still_open(legs: Iterable[dict[str, Any]], today: date) -> bool:
    return any(
        leg.get("placed_mode") and leg.get("status") == "OPEN" and date.fromisoformat(str(leg["expiry"])[:10]) >= today
        for leg in legs
    )


async def _what_is_known(session: AsyncSession, today: date) -> _Known:
    known = _Known()
    s = StrategyModel
    for sid, name, legs, earned in await session.execute(select(s.id, s.name, s.legs_json, s.realized_pnl)):
        known.strategies[sid] = _Strategy(name, _still_open(legs, today), earned)
    for t in await session.scalars(select(IntradayTradeModel)):
        label = f"Assisted {t.set_name}" if t.set_name else "Assisted Execution trade"
        entry = t.set_id or t.id
        exits = [uuid.uuid5(t.id, f"exit:{n}") for n in range(t.exits + 1)]
        is_open = t.status not in _INTRADAY_DONE
        for account in (None, *t.copy_ids):
            only = [] if account is None else [uuid.uuid5(t.id, f"copies:{n}") for n in range(_COPY_EXITS)]
            for key in (entry, *exits, *only):
                sent = key if account is None else uuid.uuid5(key, f"account:{account}")
                before = known.intraday.get(str(sent))
                # One order opens a whole set, so it counts as open while any of its options is.
                still = is_open or (before is not None and before.open)
                known.intraday[str(sent)] = _Intraday(label, key == entry, still, None if key == entry else t.exit_reason)
    return known


def _all_orders() -> Any:
    """The three tables under the same column names."""

    def own(model: Any, filled: ColumnElement[Any], *more: ColumnElement[Any]) -> Any:
        # A cut-up order is filled in its parts, so only they know where the index was when it was done.
        part = aliased(model)
        in_parts = (
            select(func.max(part.metadata_json["slip", "spot_done"].as_float()))
            .where(part.parent_order_id == model.id)
            .correlate(model)
            .scalar_subquery()
        )
        slip = {name: model.metadata_json["slip", name].as_float() for name in _SLIP}
        slip["spot_done"] = func.coalesce(slip["spot_done"], case((model.total_slices > 1, in_parts)))
        return select(
            cast(model.id, String).label("id"),
            model.account_id.label("account_id"),
            model.strategy_id.label("strategy_id"),
            model.metadata_json["batch_idempotency_key"].as_string().label("batch"),
            literal("app").label("origin"),
            model.trading_mode.label("mode"),
            model.contract_id.label("contract_id"),
            model.side.label("side"),
            model.lots.label("lots"),
            model.quantity.label("quantity"),
            filled.label("filled"),
            cast(model.fill_price, Numeric(12, 2)).label("price"),
            cast(model.limit_price, Numeric(12, 2)).label("limit_price"),
            model.status.label("status"),
            model.total_slices.label("parts"),
            model.broker_order_id.label("broker_order_id"),
            *more,
            *(column.label(f"slip_{name}") for name, column in slip.items()),
            model.created_at.label("at"),
            model.executed_at.label("executed_at"),
        ).where(model.slice_index == 0)

    paper = own(
        VirtualOrderModel,
        case((VirtualOrderModel.status == "FILLED", VirtualOrderModel.quantity), else_=0),
        cast(null(), String).label("problem"),
    )
    real = own(LiveOrderModel, LiveOrderModel.filled_qty, cast(LiveOrderModel.oms_error, String).label("problem"))
    t = BrokerTradeModel
    sent_here = select(LiveOrderModel.id).where(LiveOrderModel.broker_order_id == t.order_id).exists()
    quantity = func.sum(t.quantity)
    at_dhan = (
        select(
            func.min(cast(t.id, String)).label("id"),
            cast(null(), String).label("account_id"),
            cast(null(), LiveOrderModel.strategy_id.type).label("strategy_id"),
            cast(null(), String).label("batch"),
            literal("dhan").label("origin"),
            literal("DHAN_LIVE").label("mode"),
            t.contract_id.label("contract_id"),
            t.side.label("side"),
            literal(0).label("lots"),
            quantity.label("quantity"),
            quantity.label("filled"),
            cast(func.sum(t.price * t.quantity) / quantity, Numeric(12, 2)).label("price"),
            cast(null(), Numeric(12, 2)).label("limit_price"),
            literal("TRADED").label("status"),
            literal(1).label("parts"),
            t.order_id.label("broker_order_id"),
            cast(null(), String).label("problem"),
            *(cast(null(), Float).label(f"slip_{name}") for name in _SLIP),
            func.min(t.traded_at).label("at"),
            func.min(t.traded_at).label("executed_at"),
        )
        .where(~sent_here)
        .group_by(t.order_id, t.contract_id, t.side)
    )
    return union_all(paper, real, at_dhan).subquery("orders")


def _among(column: Any, keys: Iterable[str]) -> ColumnElement[bool]:
    """Written into the text of the query: a year of trades has more keys than a query may have parameters."""
    return column.in_(bindparam(None, list(keys), String, expanding=True, literal_execute=True))


def _conditions(o: Any, want: _Filter, known: _Known) -> list[ColumnElement[bool]]:
    where: list[ColumnElement[bool]] = []
    if want.since is not None:
        where.append(o.c.at >= _midnight(want.since))
    if want.until is not None:
        where.append(o.c.at < _midnight(want.until + timedelta(days=1)))
    if want.money != "all":
        where.append(o.c.mode.in_(_MODES[want.money]))
    if want.open_only:
        strategies = [sid for sid, s in known.strategies.items() if s.open]
        batches = [key for key, trade in known.intraday.items() if trade.open]
        where.append(or_(o.c.strategy_id.in_(strategies), _among(o.c.batch, batches)))
    if want.strategy == INTRADAY:
        where.append(_among(o.c.batch, known.intraday))
    elif want.strategy == DHAN_APP:
        where.append(o.c.origin == "dhan")
    elif want.strategy == LOOSE:
        no_trade = or_(o.c.batch.is_(None), ~_among(o.c.batch, known.intraday))
        where.append(and_(o.c.origin == "app", o.c.strategy_id.is_(None), no_trade))
    elif want.strategy:
        where.append(o.c.strategy_id == uuid.UUID(want.strategy))
    return where


def _slippage(o: Any) -> tuple[ColumnElement[Any], ColumnElement[Any]]:
    """Money lost between command and fill, and the money it is measured against. The sums of both give the per cent."""
    known = and_(o.c.slip_price > 0, o.c.filled > 0, o.c.price > 0)
    moved = func.coalesce(o.c.slip_delta * (o.c.slip_spot_done - o.c.slip_spot), 0.0)
    worse = cast(o.c.price, Float) - o.c.slip_price - moved
    lost = case((o.c.side == "BUY", worse), else_=-worse) * o.c.filled
    return func.sum(case((known, lost))), func.sum(case((known, o.c.slip_price * o.c.filled)))


def _pct(lost: float | None, worth: float | None) -> float | None:
    return round(lost / worth * 100, 2) if worth and lost is not None else None


async def strategy_slippage(session: AsyncSession) -> list[StrategySlippageSchema]:
    """Of every saved strategy, and of every option in it, from all its orders in the main account."""
    o = _all_orders()
    lost, worth = _slippage(o)
    rows = await session.execute(
        select(o.c.strategy_id, o.c.contract_id, lost, worth)
        .where(o.c.strategy_id.is_not(None), o.c.account_id.is_(None), o.c.slip_price > 0)
        .group_by(o.c.strategy_id, o.c.contract_id)
        .order_by(o.c.contract_id)
    )
    found: dict[uuid.UUID, list[tuple[str, float, float]]] = defaultdict(list)
    for strategy_id, contract_id, lost_here, worth_here in rows:
        if worth_here:
            found[strategy_id].append((contract_id, lost_here, worth_here))
    return [
        StrategySlippageSchema(
            strategy_id=strategy_id,
            slippage_pct=_pct(sum(x[1] for x in legs), sum(x[2] for x in legs)) or 0.0,
            legs=[LegSlippageSchema(contract_id=c, slippage_pct=_pct(a, b) or 0.0) for c, a, b in legs],
        )
        for strategy_id, legs in found.items()
    ]


async def _totals(session: AsyncSession, o: Any, where: list[ColumnElement[bool]]) -> list[OrderTotalsSchema]:
    """Real, paper and practice money are never added together."""
    worth = o.c.filled * o.c.price
    lost, measured = _slippage(o)
    rows = await session.execute(
        select(
            o.c.mode,
            func.count(),
            func.sum(case((o.c.filled > 0, 1), else_=0)),
            func.sum(case((and_(o.c.status.in_(_REFUSED), o.c.filled == 0), 1), else_=0)),
            func.sum(case((o.c.side == "BUY", worth), else_=0)),
            func.sum(case((o.c.side == "SELL", worth), else_=0)),
            lost,
            measured,
        )
        .where(*where)
        .group_by(o.c.mode)
    )
    found = {kind: OrderTotalsSchema(money=kind) for kind in _MODES}  # type: ignore[arg-type]
    slips: dict[str, tuple[float, float]] = defaultdict(lambda: (0.0, 0.0))
    for mode, orders, filled, refused, bought, sold, lost_here, measured_here in rows:
        t = found[_KIND.get(mode, "practice")]
        t.orders += orders
        t.filled += filled or 0
        t.not_filled += refused or 0
        t.bought += Decimal(str(bought or 0)).quantize(Decimal("0.01"))
        t.sold += Decimal(str(sold or 0)).quantize(Decimal("0.01"))
        slips[t.money] = (slips[t.money][0] + (lost_here or 0), slips[t.money][1] + (measured_here or 0))
        t.slippage_pct = _pct(*slips[t.money])
    return [t for t in found.values() if t.orders]


async def _groups(session: AsyncSession, o: Any, want: _Filter, known: _Known) -> list[OrderGroupSchema]:
    """What the strategy list offers: everything with an order in the other filters."""
    where = _conditions(o, _Filter(want.since, want.until, want.money, None, want.open_only), known)
    rows = await session.execute(
        select(o.c.origin, o.c.strategy_id, o.c.batch, func.count(), *_slippage(o))
        .where(*where)
        .group_by(o.c.origin, o.c.strategy_id, o.c.batch)
    )
    count: dict[str, int] = defaultdict(int)
    slips: dict[str, tuple[float, float]] = defaultdict(lambda: (0.0, 0.0))
    for origin, strategy_id, batch, orders, lost, worth in rows:
        gid = _group_of(origin, strategy_id, batch, known)
        count[gid] += orders
        slips[gid] = (slips[gid][0] + (lost or 0), slips[gid][1] + (worth or 0))
    groups = []
    for gid, orders in count.items():
        if gid in _NAMES:
            groups.append(OrderGroupSchema(id=gid, name=_NAMES[gid], orders=orders, slippage_pct=_pct(*slips[gid])))
        elif s := known.strategies.get(uuid.UUID(gid)):
            groups.append(OrderGroupSchema(
                id=gid, name=s.name, open=s.open, earned=s.earned, orders=orders, slippage_pct=_pct(*slips[gid])
            ))
    return sorted(groups, key=lambda g: (g.id in _NAMES, not g.open, g.name.lower()))


def _group_of(origin: str, strategy_id: uuid.UUID | None, batch: str | None, known: _Known) -> str:
    if origin == "dhan":
        return DHAN_APP
    if batch in known.intraday:
        return INTRADAY
    return str(strategy_id) if strategy_id is not None else LOOSE


async def _steps(session: AsyncSession, o: Any, strategies: set[uuid.UUID]) -> dict[tuple[str, str], OrderStep]:
    """Whether an order opened, adjusted, partly closed or closed its strategy, from everything sent before it."""
    if not strategies:
        return {}
    rows = await session.execute(
        select(o.c.id, o.c.batch, o.c.strategy_id, o.c.account_id, o.c.mode, o.c.contract_id, o.c.side, o.c.filled, o.c.executed_at)
        .where(o.c.strategy_id.in_(strategies))
        .order_by(o.c.at, o.c.id)
    )
    steps: dict[tuple[str, str], OrderStep] = {}
    books: dict[tuple[Any, ...], dict[str, int]] = defaultdict(dict)
    batches: dict[tuple[Any, ...], list[Any]] = {}
    for row in rows:  # orders sent together are one step
        batches.setdefault((row.strategy_id, row.account_id, row.mode, row.batch or row.id), []).append(row)
    for (strategy_id, account, mode, _), sent in batches.items():
        held = books[strategy_id, account, mode]
        day = _aware(sent[0].executed_at).astimezone(IST).date()
        for contract in [c for c in held if parse_contract_id(c).expiry < day]:
            del held[contract]
        before = dict(held)
        for row in sent:
            left = held.get(row.contract_id, 0) + (row.filled if row.side == "BUY" else -row.filled)
            if left:
                held[row.contract_id] = left
            else:
                held.pop(row.contract_id, None)
        smaller = all(abs(held.get(c, 0)) <= abs(q) for c, q in before.items()) and set(held) <= set(before)
        for row in sent:
            if not row.filled:
                continue
            step: OrderStep = "OPENED" if not before else "CLOSED" if not held else "PART_CLOSED" if smaller else "ADJUSTED"
            steps[row.id, mode] = step
    return steps


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)  # SQLite forgets the zone


async def order_history(
    session: AsyncSession,
    *,
    since: date | None = None,
    until: date | None = None,
    money: str = "all",
    strategy: str | None = None,
    open_only: bool = False,
    limit: int = 50,
    account_names: dict[str, str] | None = None,
    today: date | None = None,
) -> OrderHistoryResponse:
    known = await _what_is_known(session, today or datetime.now(IST).date())
    want = _Filter(since, until, money, strategy, open_only)
    o = _all_orders()
    where = _conditions(o, want, known)
    rows = (await session.execute(select(o).where(*where).order_by(o.c.at.desc(), o.c.id.desc()).limit(limit))).all()
    steps = await _steps(session, o, {r.strategy_id for r in rows if r.strategy_id is not None})
    names = account_names or {}
    lines = []
    for r in rows:
        trade = known.intraday.get(r.batch or "")
        group = _group_of(r.origin, r.strategy_id, r.batch, known)
        name = trade.name if trade else _NAMES[group] if group in _NAMES else known.strategies[r.strategy_id].name
        step = steps.get((r.id, r.mode))
        if trade is not None and r.filled:
            step = "OPENED" if trade.entry else "PART_CLOSED" if trade.open else "CLOSED"
        lines.append(
            OrderLineSchema(
                id=r.id,
                press=r.batch or r.id,
                at=_aware(r.at),
                replayed_at=r.executed_at if r.mode == "SIMULATOR" else None,
                money=_KIND.get(r.mode, "practice"),  # type: ignore[arg-type]
                group_id=group,
                group_name=name,
                step=step,
                reason=trade.reason if trade else None,
                contract_id=r.contract_id,
                side=r.side,
                lots=r.lots or None,
                quantity=r.quantity,
                filled=r.filled or 0,
                price=r.price if r.filled else None,
                limit_price=r.limit_price,
                status=r.status,
                parts=r.parts,
                broker_order_id=r.broker_order_id,
                problem=r.problem,
                account_name=names.get(r.account_id, "Removed account") if r.account_id else None,
                slippage_pct=slip_pct(
                    {"slip": {name: getattr(r, f"slip_{name}") for name in _SLIP}}, r.side, r.price if r.filled else None
                ),
            )
        )
    totals = await _totals(session, o, where)
    return OrderHistoryResponse(
        total=sum(t.orders for t in totals), totals=totals, groups=await _groups(session, o, want, known), orders=lines
    )
