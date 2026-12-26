"""How real fills compared with the market price at that moment, and with what the tests assume."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import parse_contract_id
from app.db.models import LiveOrderModel
from app.schemas.domain import FillGroupSchema, FillQualityResponse
from app.services.condor import slipped

ENOUGH_FILLS = 20


def _group(label: str, rows: list[tuple[LiveOrderModel, float, float]]) -> FillGroupSchema:
    quantity = sum(row.filled_qty for row, _, _ in rows)
    return FillGroupSchema(
        label=label,
        fills=len(rows),
        real_points=round(sum(real * r.filled_qty for r, real, _ in rows) / quantity, 3),
        assumed_points=round(sum(assumed * r.filled_qty for r, _, assumed in rows) / quantity, 3),
        real_cost=round(sum(real * r.filled_qty for r, real, _ in rows), 2),
        assumed_cost=round(sum(assumed * r.filled_qty for r, _, assumed in rows), 2),
    )


def _price_band(mid: float) -> str:
    if mid < 10:
        return "Options under ₹10"
    return "Options ₹10 to ₹50" if mid < 50 else "Options over ₹50"


async def fill_quality(session: AsyncSession, since: datetime) -> FillQualityResponse:
    orders = await session.scalars(
        select(LiveOrderModel).where(
            LiveOrderModel.account_id.is_(None),
            LiveOrderModel.environment == "LIVE",
            LiveOrderModel.executed_at >= since,
            LiveOrderModel.filled_qty > 0,
            LiveOrderModel.fill_price.is_not(None),
        )
    )
    rows: list[tuple[LiveOrderModel, float, float]] = []
    for order in orders:
        bid, ask = order.metadata_json.get("bid"), order.metadata_json.get("ask")
        if order.metadata_json.get("is_parent") or not bid or not ask or ask < bid:
            continue
        if parse_contract_id(order.contract_id).kind == "FUT":
            continue
        mid = (bid + ask) / 2
        worse = 1 if order.side == "BUY" else -1
        rows.append(
            (
                order,
                (float(order.fill_price or 0) - mid) * worse,
                (slipped(mid, order.side) - mid) * worse,
            )
        )
    if not rows:
        return FillQualityResponse(fills=0, enough=False, overall=None, groups=[])
    groups: dict[str, list[tuple[LiveOrderModel, float, float]]] = defaultdict(list)
    for row in rows:
        order = row[0]
        groups[_price_band((order.metadata_json["bid"] + order.metadata_json["ask"]) / 2)].append(row)
        groups["Buying" if order.side == "BUY" else "Selling"].append(row)
    return FillQualityResponse(
        fills=len(rows),
        enough=len(rows) >= ENOUGH_FILLS,
        overall=_group("All fills", rows),
        groups=[_group(label, group) for label, group in sorted(groups.items())],
    )
