"""Paper trading of saved strategies on live Dhan prices. It has no way to send an order.

Every strategy runs in the backtester's own engine, fed with live prices instead of stored ones,
so a rule cannot behave one way in a test and another way here. What differs is only what live
trading knows better: fills use the real bid and ask. The engine's memory is saved after every
step, so a restart carries on where it left off.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import httpx
from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from app.core.calendar import IST, ExpiryInfo, is_trading_day
from app.core.money import indian
from app.core.security import redact_secrets
from app.db.models import StrategyRuleLogModel, StrategyRuleModel, StrategyRuleTradeModel
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.quant.mock_chain import MockChainData, MockOptionRow
from app.schemas.domain import BacktestRunRequest, PaperCheckDay, PaperCheckResponse
from app.services.backtest_engine import (
    Bar,
    DaySkipped,
    OpenTrade,
    Position,
    StrategyEngine,
    Watch,
    iter_days,
    needs_closes,
    stored_closes,
)

logger = logging.getLogger(__name__)

_OPEN, _CLOSE = time(9, 15), time(15, 30)

LogKind = Literal["ENTERED", "SKIPPED", "EXITED", "PROBLEM", "INFO"]


@dataclass(slots=True)
class EngineState:
    """What is saved between steps."""

    day: date | None = None  # the day that was planned
    last_minute: datetime | None = None
    watch: Watch | None = None
    open: list[OpenTrade] = field(default_factory=list)
    today: str = ""
    no_trade: str = ""  # why there is none today
    open_pnl: float | None = None
    marked_at: datetime | None = None


_STATE = TypeAdapter(EngineState)


def load_state(data: dict[str, Any] | None) -> EngineState:
    return _STATE.validate_python(data) if data else EngineState()


def _quote(row: MockOptionRow, opt: str) -> tuple[float, float, float, float]:
    if opt == "CE":
        return row.ce_ltp, row.ce_bid, row.ce_ask, row.ce_iv / 100
    return row.pe_ltp, row.pe_bid, row.pe_ask, row.pe_iv / 100


class LiveDay:
    """The present moment, shaped like a stored day."""

    def __init__(self, now: datetime, chains: dict[date, MockChainData]) -> None:
        self.day = now.date()
        self.ts = now.replace(second=0, microsecond=0, tzinfo=None)
        self.chains = chains
        self.recorded = set(chains)
        chain = next(iter(chains.values()))
        self.index = {self.ts: (chain.spot, chain.forward_price or chain.spot)}
        self._opened = chain.day_open
        self._rows = {expiry: {r.strike: r for r in c.rows} for expiry, c in chains.items()}

    def open_price(self) -> float | None:
        return self._opened if self._opened > 0 else None

    def quote(self, expiry: date, strike: float, opt: str) -> tuple[float, float, float, float] | None:
        row = self._rows.get(expiry, {}).get(strike)
        found = _quote(row, opt) if row is not None else None
        return found if found is not None and found[0] > 0 else None

    def has_prices(self, expiry: date, ts: datetime) -> bool:
        return bool(self.chain_at(ts, expiry))

    def chain_at(self, ts: datetime, expiry: date) -> list[tuple[float, str, float, float]]:
        return [
            (strike, opt, ltp, iv)
            for strike, row in self._rows.get(expiry, {}).items()
            for opt in ("CE", "PE")
            for ltp, _, _, iv in (_quote(row, opt),)
            if ltp > 0
        ]

    def contract(self, expiry: date, strike: float, opt: str) -> dict[datetime, Bar]:
        quote = self.quote(expiry, strike, opt)
        return {self.ts: Bar(quote[0], quote[0], quote[0], quote[0], quote[3])} if quote else {}


class LiveEngine(StrategyEngine):
    """The backtester's engine, filling at the real bid and ask and keeping notes."""

    def __init__(
        self,
        req: BacktestRunRequest,
        closes: dict[date, tuple[float, float]] | None,
        listed: list[ExpiryInfo],
        state: EngineState,
    ) -> None:
        super().__init__(req.model_copy(update={"include_charges": True}), closes)
        self.listed = listed
        self.open = state.open
        self.watch = state.watch
        self.notes: list[tuple[LogKind, str]] = []
        self.no_trade = state.no_trade
        self.live: LiveDay | None = None
        self._pricing: date | None = None  # expiry of the trade being worked on

    def _listed_expiries(self, day: date) -> list[ExpiryInfo]:
        return [e for e in self.listed if e.expiry_date >= day]

    def note_skip(self, skip: DaySkipped) -> None:
        text = {
            "No prices at the entry time": "the entry time had passed, or no prices arrived then",
            "The range was not fully recorded": "prices did not arrive for the whole range",
            "A leg's strike was not recorded": "a leg's strike had no live price",
        }.get(str(skip), str(skip))
        self.no_trade = f"No trade today: {text}"
        self.notes.append(("SKIPPED", self.no_trade))

    def _price(self, pos: Position, price: float, side: str) -> float:
        if self.live is not None and self._pricing is not None:
            quote = self.live.quote(self._pricing, pos.strike, pos.rule.option_type)
            if quote is not None and quote[2] > quote[1] > 0:
                return quote[2] if side == "BUY" else quote[1]
        return super()._price(pos, price, side)

    def _fill(self, pos: Position, price: float, ts: datetime) -> None:
        super()._fill(pos, price, ts)
        done, lots = "Bought" if pos.sign > 0 else "Sold", f"{pos.lots} lot{'s' if pos.lots > 1 else ''}"
        text = f"{done} {lots} of {pos.strike:g} {pos.rule.option_type} at {pos.entry_price:.2f}"
        self.notes.append(("ENTERED", text))

    def _close(self, pos: Position, price: float, reason: str) -> None:
        super()._close(pos, price, reason)
        self.notes.append(
            ("INFO", f"Closed {pos.strike:g} {pos.rule.option_type} at {pos.exit_price:.2f} ({reason})")
        )

    def _open_trade(self, day: Any, ts: datetime, watch: Watch, side: Any) -> OpenTrade | None:
        self._pricing = watch.expiry
        return super()._open_trade(day, ts, watch, side)

    def advance(self, trade: OpenTrade, day: Any, ts: datetime) -> None:
        self._pricing = trade.expiry
        blind = [
            p for p in trade.positions
            if p.exit_price is None and day.quote(trade.expiry, p.strike, p.rule.option_type) is None
        ]
        if blind:  # never guess a live price
            self.notes.append(
                ("PROBLEM", f"No live price for {blind[0].strike:g} {blind[0].rule.option_type}, so its stops are not being watched")
            )
            return
        super().advance(trade, day, ts)

    def _unpriced(self, trade: OpenTrade) -> bool:
        return False  # a paper trade that happened is never dropped, only marked `old_price`

    def finish(self, trade: OpenTrade, reason: str) -> None:
        self._pricing = trade.expiry
        super().finish(trade, reason)


def legs_text(trade: OpenTrade) -> list[str]:
    lines = []
    for p in trade.positions:
        name = f"{p.strike:g} {p.rule.option_type}"
        if p.waiting:
            wait = f"waiting for {p.trigger:.2f}" if p.trigger else "watching its range"
            lines.append(f"{name}: {wait}")
        elif p.exit_price is not None:
            lines.append(f"{name}: closed at {p.exit_price:.2f} ({p.exit_reason})")
        else:
            side = "Bought" if p.sign > 0 else "Sold"
            lines.append(f"{side} {name} at {p.entry_price:.2f}, now {p.last_price:.2f}")
    return lines


class StrategyRunner:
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
        if not is_trading_day(now.date()) or not _OPEN <= now.time() <= time(15, 40):
            return
        async with self.sessions() as session:
            rules = (
                await session.execute(
                    select(StrategyRuleModel.id, StrategyRuleModel.paper, StrategyRuleModel.state_json)
                )
            ).all()
        for rule_id, paper, state in rules:
            if not paper and not (state or {}).get("open"):
                continue
            # A session each, so a problem with one strategy never holds up the others.
            async with self.sessions() as session:
                try:
                    await self._step(session, rule_id, now)
                except StaleDataError:
                    logger.info("Another copy of the server already did this step")
                except SQLAlchemyError as exc:
                    logger.error("Paper strategy step failed: %s", redact_secrets(str(exc)))
                except (httpx.HTTPError, OSError, ValueError) as exc:
                    logger.error("Paper strategy step failed: %s", redact_secrets(str(exc)))
                    await session.rollback()
                    reason = str(exc) if type(exc) is ValueError else "Could not reach Dhan or the stored prices"
                    await self._report(session, rule_id, now, redact_secrets(reason))

    async def _report(self, session: AsyncSession, rule_id: UUID, now: datetime, problem: str) -> None:
        """Show a failed step in the strategy's own notes, once a day."""
        name = await session.scalar(select(StrategyRuleModel.name).where(StrategyRuleModel.id == rule_id))
        if name is None or await self._said_today(session, rule_id, now.date(), problem):
            return
        session.add(
            StrategyRuleLogModel(
                rule_id=rule_id, day=now.date(), at=now.astimezone(UTC), kind="PROBLEM", message=problem
            )
        )
        await session.commit()
        if self._tell is not None:
            self._tell(f"Paper trade, {name}: {problem}")

    async def _step(self, session: AsyncSession, rule_id: UUID, now: datetime) -> None:
        rule = await session.get(StrategyRuleModel, rule_id)
        if rule is None:
            return
        req = BacktestRunRequest.model_validate(rule.request_json)
        state = load_state(rule.state_json)
        today, new_day = now.date(), state.day != now.date()
        if new_day and now.time() > _CLOSE and not state.open:
            return
        listed = await self.provider.get_expiries(req.symbol, as_of=datetime.combine(today, _OPEN, IST), count=12)
        closes = (
            await asyncio.to_thread(stored_closes, self.parquet_dir)
            if new_day and rule.paper and needs_closes(req)
            else None
        )
        engine = LiveEngine(req, closes, listed, state)

        try:
            wanted = engine.entry_expiry(today) if new_day and rule.paper else None
        except (StopIteration, IndexError):
            raise ValueError(f"Dhan lists no {req.expiry_rule.lower()} expiry for {req.symbol}") from None
        if new_day:
            state.watch = engine.watch = None
            engine.no_trade = ""
        elif engine.watch is not None and not engine.watch.done:
            if rule.paper:
                wanted = engine.watch.expiry
            else:
                engine.watch = None  # paused: open nothing new, but see an open trade through
        needed = {t.expiry for t in engine.open if t.expiry >= today} | ({wanted} if wanted else set())
        if not new_day and not needed:
            return
        chains: dict[date, MockChainData] = {}
        for expiry in sorted(needed):
            chain = await self.provider.live_option_chain(req.symbol, expiry)
            if chain is None or chain.spot <= 0:
                if now.time() <= _CLOSE:
                    await self._save(session, rule, engine, state, now, [("PROBLEM", "No live prices from Dhan")])
                    return
                continue
            chains[expiry] = chain

        if new_day and not self._start_day(engine, state, now, chains):
            await self._save(session, rule, engine, state, now, engine.notes)
            return
        if chains:
            day = engine.live = LiveDay(now, chains)
            if now.time() > _CLOSE:
                engine.end_day(day)  # type: ignore[arg-type]
                state.last_minute = day.ts
            elif state.last_minute != day.ts:
                engine.run_minute(day, day.ts)  # type: ignore[arg-type]
                state.last_minute = day.ts
            else:
                # Between minutes only the legs' own stops, targets and waiting prices are looked at.
                engine.minute_closed = False
                for trade in list(engine.open):
                    engine.advance(trade, day, day.ts)
        elif now.time() > _CLOSE:
            for trade in [t for t in engine.open if t.exit_day == today]:
                trade.old_price = True
                engine.finish(trade, "Last price seen before the close")
            engine.watch = None
        await self._save(session, rule, engine, state, now, engine.notes)

    def _start_day(
        self, engine: LiveEngine, state: EngineState, now: datetime, chains: dict[date, MockChainData]
    ) -> bool:
        """Plan the day. False when prices it needs are missing, so that it is tried again."""
        today = now.date()
        for trade in list(engine.open):
            if trade.expiry < today:
                trade.old_price = True
                engine.finish(trade, "Last price seen before expiry: the server was off at the exit")
            elif trade.exit_day is None:
                trade.exit_day = today
        state.day, state.last_minute = today, None
        expiry = engine.entry_expiry(today)
        if expiry not in chains:
            engine.no_trade = "Not one of its trading days"
            return True
        day = LiveDay(now, chains)
        try:
            engine.watch = engine.plan_day(day)  # type: ignore[arg-type]
        except DaySkipped as skip:
            if skip.missing and now.time() < time(engine.entry_min // 60, engine.entry_min % 60):
                engine.notes.append(("PROBLEM", f"Waiting for data: {skip}"))
                state.day = None
                return bool(engine.open)
            engine.note_skip(skip)
        return True

    async def _save(
        self,
        session: AsyncSession,
        rule: StrategyRuleModel,
        engine: LiveEngine,
        state: EngineState,
        now: datetime,
        notes: list[tuple[LogKind, str]],
    ) -> None:
        """Store the engine's memory, finished trades and notes together, then send the notes."""
        state.open, state.watch, state.no_trade = engine.open, engine.watch, engine.no_trade
        held = [t for t in engine.open if any(not p.waiting for p in t.positions)]
        state.open_pnl = round(sum(p.pnl() for t in held for p in t.positions), 2) if held else None
        state.marked_at = now.astimezone(UTC)
        state.today = _today_text(engine) if state.day == now.date() else "Waiting for prices"
        rule.state_json = _STATE.dump_python(state, mode="json")
        for _, record in engine.done:
            opened = datetime.combine(record.trade_date, time.fromisoformat(record.entry_time), IST)
            session.add(
                StrategyRuleTradeModel(
                    rule_id=rule.id,
                    opened_at=opened.astimezone(UTC),
                    closed_at=now.astimezone(UTC),
                    record_json=record.model_dump(mode="json"),
                    net_pnl=Decimal(str(record.net_pnl)),
                )
            )
            notes = [*notes, ("EXITED", f"Trade finished ({record.exit_reason}): ₹{indian(record.net_pnl)} after charges")]
        fresh = []
        for kind, message in notes:
            if kind == "PROBLEM" and await self._said_today(session, rule.id, now.date(), message):
                continue
            fresh.append((kind, message))
            session.add(
                StrategyRuleLogModel(
                    rule_id=rule.id, day=now.date(), at=now.astimezone(UTC), kind=kind, message=message
                )
            )
        await session.commit()
        if fresh and self._tell is not None:
            self._tell(f"Paper trade, {rule.name}: " + ". ".join(message for _, message in fresh))

    @staticmethod
    async def _said_today(session: AsyncSession, rule_id: UUID, day: date, message: str) -> bool:
        found = await session.scalar(
            select(StrategyRuleLogModel.id)
            .where(
                StrategyRuleLogModel.rule_id == rule_id,
                StrategyRuleLogModel.day == day,
                StrategyRuleLogModel.message == message,
            )
            .limit(1)
        )
        return found is not None


def _today_text(engine: LiveEngine) -> str:
    watch = engine.watch
    if engine.open:
        waiting = all(p.waiting for t in engine.open for p in t.positions)
        return "Waiting for its entry price" if waiting else "In a trade"
    if watch is None or watch.done:
        return engine.no_trade or "Finished for today"
    if watch.high is not None and watch.low is not None:
        what = "Watching for a breakout of" if watch.ready else "Measuring the range, so far"
        return f"{what} {watch.low:,.0f} to {watch.high:,.0f}"
    return f"Waiting for {engine.req.entry_time}"


async def compare_with_test(
    session: AsyncSession, rule: StrategyRuleModel, parquet_dir: str | Path, today: date
) -> PaperCheckResponse:
    """Run the backtest on the days that were paper traded and put both results side by side."""
    trades = (
        await session.scalars(select(StrategyRuleTradeModel).where(StrategyRuleTradeModel.rule_id == rule.id))
    ).all()
    paper: dict[date, float] = {}
    for t in trades:
        day = date.fromisoformat(t.record_json["trade_date"])
        paper[day] = paper.get(day, 0.0) + float(t.net_pnl)
    if not paper:
        return PaperCheckResponse(days=[], paper_total=0, tested_total=0, days_without_prices=0)
    req = BacktestRunRequest.model_validate(rule.request_json).model_copy(
        update={"from_date": min(paper), "to_date": today, "include_charges": True}
    )
    tested = await asyncio.to_thread(_test_days, parquet_dir, req)
    # A day only one of the two traded counts too: that difference matters most.
    last = max(paper)
    days = [
        PaperCheckDay(day=d, paper=round(paper.get(d, 0.0), 2), tested=round(value, 2))
        for d, value in sorted(tested.items())
        if d <= last and (d in paper or value)
    ]
    return PaperCheckResponse(
        days=days,
        paper_total=round(sum(d.paper for d in days), 2),
        tested_total=round(sum(d.tested for d in days), 2),
        days_without_prices=len(paper.keys() - tested.keys()),
    )


def _test_days(parquet_dir: str | Path, req: BacktestRunRequest) -> dict[date, float]:
    """The test's result by entry day, for every day with recorded prices."""
    engine = StrategyEngine(req, stored_closes(parquet_dir) if needs_closes(req) else None)
    result: dict[date, float] = {}
    for day in iter_days(Path(parquet_dir) / f"symbol={req.symbol}", req.from_date, req.to_date):
        engine.run_day(day)
        if day.recorded:
            result[day.day] = 0.0
    for record in engine.result().trades:
        if record.trade_date in result:
            result[record.trade_date] += record.net_pnl
    return result
