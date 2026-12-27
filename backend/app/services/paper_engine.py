"""Paper trading of condor rules on live Dhan prices. It has no way to send an order.

It copies the test in condor.py on purpose: one decision a day in the last ten minutes, stops
checked once a day in the same window, and settlement at NSE's official close. Everything is kept
in the database, so a restart carries on where it left off.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.calendar import IST, get_instrument_spec, is_trading_day, options_close
from app.core.money import indian
from app.core.security import redact_secrets
from app.db.models import PaperLogModel, PaperRuleModel, PaperTradeModel
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.quant.mock_chain import MockChainData
from app.schemas.domain import CondorRule
from app.services.condor import (
    CondorPlan,
    Fill,
    MissingData,
    NoTrade,
    closing_fills,
    condor_charges,
    exit_signal,
    plan_condor,
    read_market,
    realised_vol,
    settlement_fills,
    slipped,
)
from app.services.eod_history import load_index_closes

logger = logging.getLogger(__name__)

DECISION_FROM = time(15, 20)
DECISION_UNTIL = time(15, 29)
_OPEN = time(9, 15)


def trading_days_between(day: date, expiry: date) -> int:
    """Trading days after `day` up to and including `expiry`."""
    return sum(is_trading_day(day + timedelta(days=i)) for i in range(1, (expiry - day).days + 1))


def previous_trading_day(day: date) -> date:
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def chain_prices(chain: MockChainData) -> dict[tuple[float, str], float]:
    prices: dict[tuple[float, str], float] = {}
    for row in chain.rows:
        if row.ce_ltp > 0:
            prices[(row.strike, "CE")] = row.ce_ltp
        if row.pe_ltp > 0:
            prices[(row.strike, "PE")] = row.pe_ltp
    return prices


def chain_fill(chain: MockChainData) -> Fill:
    """Buy at the ask and sell at the bid; assume slippage where Dhan sent no spread."""
    rows = {row.strike: row for row in chain.rows}

    def fill(contract: tuple[float, str], side: str) -> float:
        row = rows[contract[0]]
        ltp, bid, ask = (
            (row.ce_ltp, row.ce_bid, row.ce_ask)
            if contract[1] == "CE"
            else (row.pe_ltp, row.pe_bid, row.pe_ask)
        )
        if ask > bid > 0:
            return ask if side == "BUY" else bid
        return slipped(ltp, side)

    return fill


def _plan_of(trade: PaperTradeModel) -> CondorPlan:
    return CondorPlan(
        legs=tuple((leg["option_type"], leg["side"], leg["strike"]) for leg in trade.legs_json),
        entry=tuple(leg["entry_price"] for leg in trade.legs_json),
        credit=float(trade.credit),
    )


class PaperEngine:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        provider: DhanLiveMarketProvider,
        parquet_dir: str | Path,
        tell: Callable[[str], None] | None = None,
    ) -> None:
        self.sessions = sessions
        self.provider = provider
        self.parquet_dir = parquet_dir
        self._tell = tell

    async def tick(self, now: datetime | None = None) -> None:
        now = (now or datetime.now(IST)).astimezone(IST)
        async with self.sessions() as session:
            open_ids = (
                await session.scalars(select(PaperTradeModel.id).where(PaperTradeModel.status == "OPEN"))
            ).all()
            rule_ids = (
                await session.scalars(select(PaperRuleModel.id).where(PaperRuleModel.active.is_(True)))
            ).all()
        # A session each, so a problem with one rule or trade never holds up the others.
        for trade_id in open_ids:
            async with self.sessions() as session:
                trade = await session.get(PaperTradeModel, trade_id)
                rule = await session.get(PaperRuleModel, trade.rule_id) if trade else None
                if trade is not None and rule is not None:
                    await self._guarded(self._manage(session, rule, trade, now))
        if DECISION_FROM <= now.time() <= DECISION_UNTIL and is_trading_day(now.date()):
            for rule_id in rule_ids:
                async with self.sessions() as session:
                    rule = await session.get(PaperRuleModel, rule_id)
                    if rule is not None:
                        await self._guarded(self._consider_entry(session, rule, now))

    @staticmethod
    async def _guarded(step: Awaitable[None]) -> None:
        try:
            await step
        except (httpx.HTTPError, SQLAlchemyError, duckdb.Error, OSError, ValueError) as exc:
            logger.error("Paper trading step failed: %s", redact_secrets(str(exc)))

    # ------------------------------------------------------------ open trades

    async def _manage(
        self, session: AsyncSession, rule: PaperRuleModel, trade: PaperTradeModel, now: datetime
    ) -> None:
        today = now.date()
        plan = _plan_of(trade)
        if trade.expiry < today or (trade.expiry == today and now.time() > time(15, 30)):
            closes = {day: spot for day, spot, _ in load_index_closes(self.parquet_dir)}
            if trade.expiry in closes:  # NSE publishes it in the evening
                fills = settlement_fills(plan, closes[trade.expiry])
                await self._close(session, rule, trade, plan, fills, "Held to expiry", now, True)
            return
        if not is_trading_day(today) or not _OPEN <= now.time() <= options_close(today):
            return
        chain = await self.provider.live_option_chain("NIFTY", trade.expiry)
        in_window = DECISION_FROM <= now.time() <= DECISION_UNTIL
        fills = (
            closing_fills(plan, chain_prices(chain), chain_fill(chain)) if chain is not None else None
        )
        if fills is None:
            if in_window:
                await self._log(session, rule, now, "PROBLEM", "Could not check the open trade: no live Dhan prices for its strikes")
            return
        cost = plan.closing_cost(fills)
        trade.open_pnl = Decimal(str(round((plan.credit - cost) * trade.quantity, 2)))
        trade.marked_at = now.astimezone(UTC)
        await session.commit()
        opened = trade.opened_at if trade.opened_at.tzinfo else trade.opened_at.replace(tzinfo=UTC)
        # The test looks at stops from the day after entry until the day before expiry.
        if in_window and opened.astimezone(IST).date() < today < trade.expiry:
            reason = exit_signal(CondorRule.model_validate(rule.rule_json), plan, cost)
            if reason is not None:
                await self._close(session, rule, trade, plan, fills, reason, now, False)

    async def _close(
        self,
        session: AsyncSession,
        rule: PaperRuleModel,
        trade: PaperTradeModel,
        plan: CondorPlan,
        fills: tuple[float, ...],
        reason: str,
        now: datetime,
        settled: bool,
    ) -> None:
        gross = (plan.credit - plan.closing_cost(fills)) * trade.quantity
        charges = condor_charges(plan, fills, trade.quantity, settled, on=trade.expiry)
        net = round(gross - charges, 2)
        trade.legs_json = [
            {**leg, "exit_price": px} for leg, px in zip(trade.legs_json, fills, strict=True)
        ]
        trade.status = "CLOSED"
        trade.closed_at = now.astimezone(UTC)
        trade.exit_reason = reason
        trade.charges = Decimal(str(charges))
        trade.net_pnl = Decimal(str(net))
        trade.open_pnl = None
        await self._log(
            session, rule, now, "EXITED", f"{trade.expiry:%d %b} condor closed ({reason}): ₹{indian(net)} after charges"
        )

    # ---------------------------------------------------------------- entries

    async def _consider_entry(
        self, session: AsyncSession, model: PaperRuleModel, now: datetime
    ) -> None:
        rule = CondorRule.model_validate(model.rule_json)
        today = now.date()
        decided = await session.scalar(
            select(PaperLogModel.id).where(
                PaperLogModel.rule_id == model.id,
                PaperLogModel.day == today,
                PaperLogModel.kind.in_(("ENTERED", "SKIPPED")),
            )
        )
        if decided is not None:
            return
        try:
            expiries = await self.provider.get_expiries("NIFTY", as_of=now, count=4)
            expiry = next(
                (
                    e.expiry_date
                    for e in expiries
                    if trading_days_between(today, e.expiry_date) == rule.days_before_expiry
                ),
                None,
            )
            if expiry is None:
                return  # not an entry day
            trade = await self._build_trade(model, rule, expiry, now)
        except MissingData as exc:
            await self._log(session, model, now, "PROBLEM", f"No decision yet: {exc}")
            return
        except NoTrade as exc:
            await self._log(session, model, now, "SKIPPED", f"No trade for {expiry:%d %b}: {exc}")
            return
        session.add(trade)
        strikes = " / ".join(
            f"{'Sell' if leg['side'] == 'SELL' else 'Buy'} {leg['strike']:g} {leg['option_type']}"
            for leg in trade.legs_json
        )
        try:
            await self._log(
                session, model, now, "ENTERED",
                f"{expiry:%d %b} condor for {trade.credit} points. {strikes}. "
                f"Options priced {trade.edge} points above recent movement",
            )
        except IntegrityError:  # the other copy of the server got there first
            await session.rollback()

    async def _build_trade(
        self, model: PaperRuleModel, rule: CondorRule, expiry: date, now: datetime
    ) -> PaperTradeModel:
        today = now.date()
        history = [row for row in load_index_closes(self.parquet_dir) if row[0] < today]
        needed = previous_trading_day(today)
        if not history or history[-1][0] < needed:
            raise MissingData(
                f"NSE's daily prices for {needed:%d %b} are not stored. "
                "If the market was closed that day, add it as a holiday under Admin"
            )
        chain = await self.provider.live_option_chain("NIFTY", expiry)
        if chain is None:
            raise MissingData("no live prices from Dhan")
        prices = chain_prices(chain)
        market = read_market(prices, chain.spot, rule.days_before_expiry)
        recent = realised_vol([row[1] for row in history] + [chain.spot])
        plan = plan_condor(rule, prices, market, recent, self.provider.live_vix(), chain_fill(chain))
        return PaperTradeModel(
            rule_id=model.id,
            expiry=expiry,
            status="OPEN",
            quantity=rule.lots * get_instrument_spec("NIFTY", expiry).lot_size,
            credit=Decimal(str(plan.credit)),
            edge=Decimal(str(round(market.implied_vol - (recent or market.implied_vol), 2))),
            legs_json=[
                {"option_type": o, "side": s, "strike": k, "entry_price": e}
                for (o, s, k), e in zip(plan.legs, plan.entry, strict=True)
            ],
            spot_entry=Decimal(str(chain.spot)),
            opened_at=now.astimezone(UTC),
        )

    async def _log(
        self, session: AsyncSession, rule: PaperRuleModel, now: datetime, kind: str, message: str
    ) -> None:
        """Commit the pending change with its log line. A repeated problem is noted once a day."""
        if kind == "PROBLEM":
            seen = await session.scalar(
                select(PaperLogModel.id).where(
                    PaperLogModel.rule_id == rule.id,
                    PaperLogModel.day == now.date(),
                    PaperLogModel.message == message,
                )
            )
            if seen is not None:
                return
            logger.warning("Paper rule %s: %s", rule.name, message)
        session.add(
            PaperLogModel(
                rule_id=rule.id, day=now.date(), at=now.astimezone(UTC), kind=kind, message=message
            )
        )
        await session.commit()
        if self._tell is not None:
            self._tell(f"Paper trade, {rule.name}: {message}")
