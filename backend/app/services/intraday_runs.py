"""The strategies behind the big buttons: what UP, DOWN and SIDEWAYS open and close.

A run is one strategy from its first press until everything of it is closed. It keeps its own legs, so that it goes on
when another strategy is chosen in Configure. The rules it keeps:
- A press first closes what belongs to the other direction, and then opens what is missing. If something could not
  be closed, nothing new is opened.
- What is running keeps its strikes. New options are chosen at the moment of the press.
- An option that left by its own stop or target is not opened again while the rest of its side still runs.
- The buttons act on every strategy of this index or stock that is ticked to follow them.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import contract_name, parse_contract_id
from app.db.models import IntradayLevelModel, IntradayRunModel, IntradayTradeModel
from app.quant.mock_chain import MockChainData
from app.quant.payoff import PayoffLeg
from app.schemas.domain import (
    IntradayButtonsSchema,
    IntradayOrdersSchema,
    IntradayPlan,
    IntradayPress,
    IntradayRunChange,
    IntradayRunKey,
    IntradayRunLeg,
    IntradayRunMove,
    IntradayRunSchema,
    IntradaySetCreate,
    IntradaySetLeg,
    RunMode,
)
from app.services.automatic import automatic_real
from app.services.intraday_base import IntradayError, aware, reason_of
from app.services.slippage import together

if TYPE_CHECKING:
    from app.services.intraday import IntradayDesk

Side = Literal["UP", "DOWN"]
SWITCHED = "Closed by pressing "
FINISHED = "Everything of this strategy was closed, so this no longer opens by itself."
_DONE = ("CLOSED", "FAILED")
_MARGIN_EVERY_S = 15.0


@dataclass(slots=True)
class Move:
    """What a press means for one strategy."""

    run: IntradayRunModel
    closing: list[IntradayTradeModel] = field(default_factory=list)
    opening: list[tuple[IntradayRunLeg, int]] = field(default_factory=list)  # and how many lots are missing
    staying: list[IntradayTradeModel] = field(default_factory=list)


def legs_of(run: IntradayRunModel) -> list[IntradayRunLeg]:
    return [IntradayRunLeg.model_validate(leg) for leg in run.legs]


def belongs(leg: IntradayRunLeg, button: str) -> bool:
    return button == "SIDEWAYS" or (leg.up if button == "UP" else leg.down)


def is_open(trade: IntradayTradeModel) -> bool:
    return trade.status not in _DONE and trade.closing_since is None


def sides_of(legs: list[IntradayRunLeg], trades: Iterable[IntradayTradeModel]) -> list[Side]:
    """Which direction is running. Options of both directions only count when nothing else is open."""
    known = {leg.id: leg for leg in legs}
    mine = [known[t.leg_id] for t in trades if is_open(t) and t.leg_id in known]
    clear: list[Side] = []
    if any(leg.up and not leg.down for leg in mine):
        clear.append("UP")
    if any(leg.down and not leg.up for leg in mine):
        clear.append("DOWN")
    return clear or (["UP", "DOWN"] if mine else [])


def _lots_held(trade: IntradayTradeModel) -> int:
    """What this trade was opened with, also if a part of it was closed since."""
    return trade.lots if trade.status in ("OPENING", "WAITING") else trade.filled_quantity // trade.lot_size


def _left_by_itself(leg: IntradayRunLeg, trades: list[IntradayTradeModel], legs: dict[str, IntradayRunLeg]) -> bool:
    mine = [t for t in trades if t.leg_id == leg.id and t.status == "CLOSED" and t.closed_at]
    if not mine:
        return False
    last = max(mine, key=lambda t: aware(t.closed_at))  # type: ignore[arg-type]
    if (last.exit_reason or "").startswith(SWITCHED):
        return False
    return any(
        is_open(t)
        and (other := legs.get(t.leg_id or "")) is not None
        and ((leg.up and other.up) or (leg.down and other.down))
        and aware(t.opened_at) <= aware(last.closed_at)  # type: ignore[arg-type]
        for t in trades
    )


def decide(run: IntradayRunModel, button: str, trades: list[IntradayTradeModel], boost: bool) -> Move:
    every = legs_of(run)
    known = {leg.id: leg for leg in every}
    wanted = [leg for leg in every if belongs(leg, button)]
    move = Move(run)
    for trade in trades:
        if is_open(trade):
            leg = known.get(trade.leg_id or "")
            stays = leg is not None and belongs(leg, button)
            (move.staying if stays else move.closing).append(trade)
    for leg in wanted:
        if leg.extra and not (boost and button != "SIDEWAYS"):
            continue
        held = sum(_lots_held(t) for t in move.staying if t.leg_id == leg.id)
        if leg.extra or held >= leg.lots or _left_by_itself(leg, trades, known):
            continue
        move.opening.append((leg, leg.lots - held))
    return move


def _boosted(move: Move, legs: list[IntradayRunLeg], button: str, trades: list[IntradayTradeModel]) -> list[tuple[IntradayRunLeg, int]]:
    """With one option behind the button: the opposite one at the money, so that both are a synthetic future."""
    if button == "SIDEWAYS":
        raise IntradayError("Boost works with UP or DOWN only. Untick it for SIDEWAYS. Nothing was sent.")
    linked = [leg for leg in legs if belongs(leg, button) and not leg.extra]
    if len(linked) != 1:
        raise IntradayError(f"Boost needs exactly one leg behind {button}, and there are {len(linked)}. Nothing was sent.")
    one = linked[0]
    extra = IntradayRunLeg(
        id=f"{one.id[:38]}+x",
        side="SELL" if one.side == "BUY" else "BUY",
        kind="PE" if one.kind == "CE" else "CE",
        offset=0,
        lots=one.lots,
        up=one.up,
        down=one.down,
        extra=True,
    )
    held = sum(_lots_held(t) for t in move.staying if t.leg_id == extra.id)
    if held >= extra.lots or _left_by_itself(extra, trades, {leg.id: leg for leg in [*legs, extra]}):
        return []
    return [(extra, extra.lots - held)]


def choose_strikes(
    legs: list[tuple[IntradayRunLeg, int]],
    chain: MockChainData,
    *,
    basis: str,
    dearer_than: float | None = None,
    other_way: dict[str, str] | None = None,
) -> tuple[list[IntradaySetLeg], list[str]]:
    """The real options for these legs right now, and what the user should know about them.

    `dearer_than`: a sold option goes to the strike out of the money that costs just more than this, and what
    protects it moves along. `other_way`: contracts that are open with the opposite side.
    """
    price = {"fut": chain.futures_price, "synth": chain.forward_price}.get(basis, 0.0)
    price = price if price > 0 else chain.spot
    rows = sorted(chain.rows, key=lambda r: r.strike)
    if not legs:
        raise IntradayError("No legs are linked to this button.")
    if price <= 0 or not rows:
        raise IntradayError("The strike at the money is not known.")
    at = min(range(len(rows)), key=lambda i: abs(rows[i].strike - price))
    notes: list[str] = []
    moved: dict[str, int] = {}

    def ltp(i: int, kind: str) -> float:
        return rows[i].ce_ltp if kind == "CE" else rows[i].pe_ltp

    if dearer_than is not None:
        for leg, _ in legs:
            if leg.side != "SELL" or leg.kind in moved or leg.extra:
                continue
            outside = range(at + 1, len(rows)) if leg.kind == "CE" else range(at)
            fits = [i for i in outside if ltp(i, leg.kind) > dearer_than]
            if fits:
                best = min(fits, key=lambda i: ltp(i, leg.kind))
                moved[leg.kind] = best - (at + leg.offset)
                notes.append(
                    f"{rows[best].strike:g} {leg.kind} at ₹{ltp(best, leg.kind):g} matches the ₹{dearer_than:g} of the running option."
                )
            else:
                moved[leg.kind] = -leg.offset
                notes.append(
                    f"No {leg.kind} out of the money costs more than the running option (₹{dearer_than:g}), so the "
                    "strike at the money is taken."
                )
    chosen: list[IntradaySetLeg] = []
    for leg, lots in legs:
        i = at + leg.offset + (0 if leg.extra else moved.get(leg.kind, 0))
        if not 0 <= i < len(rows):
            raise IntradayError(f"The strike to {leg.side.lower()} the {leg.kind} is not in the list.")
        if ltp(i, leg.kind) <= 0:
            raise IntradayError(f"{rows[i].strike:g} {leg.kind} has no price.")
        contract_id = rows[i].ce_contract_id if leg.kind == "CE" else rows[i].pe_contract_id
        holder = (other_way or {}).get(contract_id)
        if holder is not None and holder != leg.side:
            raise IntradayError(
                f"{contract_name(contract_id)} is already open the other way round. Dhan counts both as one and they "
                "would cancel each other out. Nothing was sent."
            )
        chosen.append(IntradaySetLeg(id=leg.id, contract_id=contract_id, side=leg.side, lots=lots))
    return chosen, notes


class Runs:
    def __init__(self, desk: IntradayDesk) -> None:
        self._desk = desk
        self.busy: set[UUID] = set()  # strategies that a press is changing right now
        self._modes: set[str] = set()
        self._margins: dict[UUID, tuple[object, float]] = {}
        self._asking: dict[UUID, asyncio.Task[None]] = {}

    # --------------------------------------------------------------- Reading

    async def active(self, session: AsyncSession) -> list[IntradayRunModel]:
        rows = await session.scalars(
            select(IntradayRunModel).where(IntradayRunModel.closed_at.is_(None)).order_by(IntradayRunModel.created_at)
        )
        return list(rows.all())

    async def get(self, session: AsyncSession, run_id: UUID) -> IntradayRunModel:
        run = await session.get(IntradayRunModel, run_id, populate_existing=True)
        if run is None:
            raise LookupError("This strategy does not exist.")
        return run

    async def trades(self, session: AsyncSession, run_ids: Iterable[UUID]) -> list[IntradayTradeModel]:
        rows = await session.scalars(
            select(IntradayTradeModel)
            .where(IntradayTradeModel.run_id.in_(list(run_ids)))
            .order_by(IntradayTradeModel.opened_at)
            .execution_options(populate_existing=True)
        )
        return list(rows.all())

    @staticmethod
    def what_happens(run: IntradayRunModel, real_allowed: bool) -> RunMode:
        """Its mode, but with real money the Admin window has the last word on what goes by itself."""
        if run.mode == "AUTOMATIC" and run.trading_mode == "DHAN_LIVE" and not real_allowed:
            return "ASSISTED"
        return run.mode  # type: ignore[return-value]

    @staticmethod
    def _plan(buttons: IntradayButtonsSchema) -> IntradayPlan:
        plan = next((p for p in buttons.plans if p.id == buttons.active), None)
        if plan is None:
            raise IntradayError("Press Configure first and choose the strategy that the buttons should trade.")
        return plan

    # ------------------------------------------------------------ One strategy

    async def current(self, session: AsyncSession, key: IntradayRunKey | IntradayPress, *, new_id: UUID | None = None, peek: bool = False) -> IntradayRunModel:
        """The strategy the page shows, made if there is none. Not committed. `peek`: nothing is written at all."""
        buttons = await self._desk.buttons(session)
        plan = self._plan(buttons)
        now = self._desk.now()
        setup = {"atm_basis": key.atm_basis, "account_ids": key.account_ids, "product_type": buttons.product_type}
        found = [
            r
            for r in await self.active(session)
            if r.plan_id == plan.id and r.symbol == key.symbol and r.trading_mode == key.trading_mode
        ]
        run = found[-1] if found else None
        mine = await self.trades(session, [run.id]) if run is not None else []
        if run is not None and run.used and not any(t.status not in _DONE for t in mine):
            if not peek:
                await self._close(session, run)
            run = None
        if run is None:
            run = IntradayRunModel(
                id=new_id or uuid.uuid4(),
                plan_id=plan.id,
                name=plan.name,
                symbol=key.symbol,
                expiry=key.expiry,
                trading_mode=key.trading_mode,
                legs=[IntradayRunLeg(**leg.model_dump()).model_dump() for leg in plan.legs],
                follows=True,
                mode=buttons.mode,
                setup=setup,
                used=False,
                created_at=now.astimezone(UTC),
            )
            if not peek:
                session.add(run)
                await session.flush()
            return run
        extras = [leg for leg in legs_of(run) if leg.extra]
        new = {leg.id: leg for leg in plan.legs}
        open_legs = [t for t in mine if t.status not in _DONE and t.leg_id]
        fits = all(
            t.leg_id in {e.id for e in extras}
            or ((leg := new.get(t.leg_id or "")) is not None and (leg.side, leg.kind) == (t.side, parse_contract_id(t.contract_id).kind))
            for t in open_legs
        )
        if fits:  # what was changed in Configure counts for what is not open yet
            run.legs = [IntradayRunLeg(**leg.model_dump()).model_dump() for leg in plan.legs] + [e.model_dump() for e in extras]
            run.name = plan.name
        if not open_legs:
            run.expiry = key.expiry
        run.setup = setup
        if not peek:
            await session.flush()
        return run

    async def _close(self, session: AsyncSession, run: IntradayRunModel, why: str = FINISHED) -> None:
        now = self._desk.now().astimezone(UTC)
        run.closed_at = now
        await session.execute(
            update(IntradayLevelModel)
            .where(IntradayLevelModel.run_id == run.id, IntradayLevelModel.status.in_(("WAITING", "ASKING", "REACHED")))
            .values(status="OFF", message=why, acted_at=now)
        )

    async def change(self, session: AsyncSession, run_id: UUID, req: IntradayRunChange) -> None:
        run = await self.get(session, run_id)
        if run.closed_at is not None:
            raise IntradayError("This strategy is already closed.")
        if req.follows is not None:
            run.follows = req.follows
        if req.mode is not None:
            run.mode = req.mode
            if req.mode != "ASSISTED":  # what the app is asking about is now decided by the new mode
                await self._ask_again(session, run)
        await session.commit()
        self._desk.look_soon()

    async def set_mode(self, session: AsyncSession, key: IntradayRunKey, mode: RunMode) -> None:
        """Of the strategy the page shows, and of the next ones."""
        buttons = await self._desk.buttons(session)
        run = await self.current(session, key)
        run.mode = mode
        await self._ask_again(session, run)
        await self._desk.save_buttons(session, buttons.model_copy(update={"mode": mode}))  # commits
        self._desk.look_soon()

    async def _ask_again(self, session: AsyncSession, run: IntradayRunModel) -> None:
        """Levels that were reached are judged once more, by the new mode."""
        await session.execute(
            update(IntradayLevelModel)
            .where(
                IntradayLevelModel.run_id == run.id,
                IntradayLevelModel.kind != "ENTRY",
                IntradayLevelModel.status.in_(("ASKING", "REACHED")),
            )
            .values(status="WAITING", message=None)
        )
        await session.execute(
            update(IntradayTradeModel).where(IntradayTradeModel.run_id == run.id).values(alert=None)
        )

    async def move(self, session: AsyncSession, run_id: UUID, req: IntradayRunMove) -> UUID:
        """Open options of one strategy become part of another. Nothing is ordered."""
        old = await self.get(session, run_id)
        if old.closed_at is not None:
            raise IntradayError("This strategy is already closed.")
        if old.id in self.busy:
            raise IntradayError("This strategy is being changed right now. Try again in a few seconds.")
        buttons = await self._desk.buttons(session)
        plan = next((p for p in buttons.plans if p.id == req.plan_id), None)
        if plan is None:
            raise IntradayError("The chosen strategy is not in the list.")
        legs = {leg.id: leg for leg in plan.legs}
        mine = {t.id: t for t in await self.trades(session, [old.id]) if is_open(t)}
        for item in req.legs:
            trade, leg = mine.get(item.trade_id), legs.get(item.leg_id)
            if trade is None:
                raise IntradayError("One of these options is not open any more. Look again and choose once more.")
            if leg is None or (leg.side, leg.kind) != (trade.side, parse_contract_id(trade.contract_id).kind):
                raise IntradayError(f"{contract_name(trade.contract_id)} does not fit that leg of {plan.name}.")
        if len({i.trade_id for i in req.legs}) != len(req.legs):
            raise IntradayError("One option can stand for one leg only.")
        target = next(
            (
                r
                for r in await self.active(session)
                if r.plan_id == plan.id and r.symbol == old.symbol and r.trading_mode == old.trading_mode and not r.used
            ),
            None,
        )
        if target is None:
            target = IntradayRunModel(
                id=uuid.uuid4(),
                plan_id=plan.id,
                symbol=old.symbol,
                trading_mode=old.trading_mode,
                created_at=self._desk.now().astimezone(UTC),
            )
            session.add(target)
        target.name, target.expiry, target.mode, target.setup = plan.name, old.expiry, old.mode, old.setup
        target.legs = [IntradayRunLeg(**leg.model_dump()).model_dump() for leg in plan.legs]
        target.follows = target.used = True
        await session.flush()
        for item in req.legs:
            mine[item.trade_id].run_id, mine[item.trade_id].leg_id = target.id, item.leg_id
        old.margin = None
        if len(req.legs) == len(mine):  # nothing is left behind, so its levels go along
            await session.execute(
                update(IntradayLevelModel)
                .where(IntradayLevelModel.run_id == old.id, IntradayLevelModel.status.in_(("WAITING", "ASKING", "REACHED")))
                .values(run_id=target.id)
            )
            await self._close(session, old)
        else:
            old.follows = False
        await session.commit()
        self._desk.look_soon()
        return target.id

    # --------------------------------------------------------------- A press

    async def look_ahead(self, req: IntradayPress, run_id: UUID | None = None) -> tuple[list[Move], list[IntradayTradeModel]]:
        """What this press would mean now, and everything that is open. Writes nothing."""
        async with self._desk.sessions() as session:
            with session.no_autoflush:
                moves = await self.moves(session, req, run_id, peek=True)
                rows = await self._desk.open_trades(session)
            session.expunge_all()
        return moves, rows

    async def moves(
        self, session: AsyncSession, req: IntradayPress, run_id: UUID | None = None, peek: bool = False
    ) -> list[Move]:
        """What this press means for every strategy that follows the buttons. Not committed."""
        runs = [
            r
            for r in await self.active(session)
            if r.follows and r.symbol == req.symbol and r.trading_mode == req.trading_mode and (run_id is None or r.id == run_id)
        ]
        buttons = await self._desk.buttons(session)
        if run_id is None and (buttons.active is not None or not any(r.used for r in runs)):
            now = await self.current(session, req, new_id=uuid.uuid5(req.id, "run"), peek=peek)
            runs = [r for r in runs if r.used and r.id != now.id and r.closed_at is None]
            if now.follows:
                runs.append(now)
        if not runs:
            raise IntradayError("No strategy is ticked to follow the buttons. Nothing was sent.")
        trades = await self.trades(session, [r.id for r in runs])
        made = []
        for run in runs:
            legs, mine = legs_of(run), [t for t in trades if t.run_id == run.id]
            if not any(belongs(leg, req.button) for leg in legs):
                raise IntradayError(f"No legs of {run.name} are linked to {req.button}. Change that in Configure. Nothing was sent.")
            move = decide(run, req.button, mine, req.boost)
            if req.boost:
                move.opening += _boosted(move, legs, req.button, mine)
            made.append(move)
        return made

    async def strikes(
        self, rows: list[IntradayTradeModel], move: Move, req: IntradayPress, chain: MockChainData
    ) -> tuple[list[IntradaySetLeg], list[str]]:
        """`rows`: everything that is open."""
        if not move.opening:
            return [], []
        dearer = await self._running_price(move) if req.match_premium else None
        mine = {t.id for t in move.closing}
        other = {t.contract_id: t.side for t in rows if t.trading_mode == req.trading_mode and t.id not in mine}
        return choose_strikes(move.opening, chain, basis=req.atm_basis, dearer_than=dearer, other_way=other)

    async def _running_price(self, move: Move) -> float | None:
        """What the option that is already running costs now. Of several: the dearest one that was sold."""
        sold = [t for t in move.staying if t.side == "SELL"]
        about = sold or (move.staying if len(move.staying) == 1 else [])
        if not about or not any(leg.side == "SELL" for leg, _ in move.opening):
            return None
        quotes = await self._desk.quotes([t.contract_id for t in about])
        return max((q.ltp for q in quotes.values()), default=None)

    async def press(self, session: AsyncSession, req: IntradayPress, run_id: UUID | None = None) -> IntradayOrdersSchema:
        known = await session.scalars(
            select(IntradayTradeModel).where(
                IntradayTradeModel.set_id.in_([self._set_id(req.id, r.id) for r in await self._todays(session)])
            )
        )
        if rows := list(known.all()):  # the same press again: report, never send again
            return IntradayOrdersSchema(trades=await self._desk.show_many(session, rows))
        if req.trading_mode in self._modes:
            raise IntradayError("The last press is still being carried out. Look again in a few seconds.")
        self._modes.add(req.trading_mode)
        try:
            return await self._press(session, req, run_id)
        finally:
            self._modes.discard(req.trading_mode)

    @staticmethod
    def _set_id(press: UUID, run: UUID) -> UUID:
        return uuid.uuid5(press, str(run))

    async def was_pressed(self, session: AsyncSession, press: UUID) -> bool:
        ids = [self._set_id(press, r.id) for r in await self._todays(session)]
        found = await session.scalar(
            select(IntradayTradeModel.id).where(IntradayTradeModel.set_id.in_(ids), IntradayTradeModel.status != "FAILED").limit(1)
        )
        return found is not None

    async def _press(self, session: AsyncSession, req: IntradayPress, run_id: UUID | None) -> IntradayOrdersSchema:
        moves = await self.moves(session, req, run_id)
        work = [m for m in moves if m.closing or m.opening]
        if not work:
            await session.commit()
            return IntradayOrdersSchema(trades=[], problem=f"{req.button} is already running. Nothing was sent.")
        if any(self._desk.is_being_placed(t.id) for m in work for t in [*m.closing, *m.staying]):
            raise IntradayError("An order is still being placed. Try again in a few seconds.")
        ids = {m.run.id for m in work}
        self.busy |= ids
        try:
            picked: dict[UUID, tuple[list[IntradaySetLeg], list[str]]] = {}
            failed: dict[UUID, str] = {}
            rows = await self._desk.open_trades(session)
            for move in work:  # found before anything is closed, so the new side can follow at once
                try:
                    chain = await self._desk.chain_now(move.run.symbol, move.run.expiry) if move.opening else None
                    picked[move.run.id] = await self.strikes(rows, move, req, chain) if chain else ([], [])
                except IntradayError as exc:
                    failed[move.run.id] = reason_of(exc)
            await self._fit_exits(session, work, req.button)
            for move in work:
                if move.opening:
                    move.run.legs = self._with_extras(move)
            await session.commit()
            shown: list[IntradayTradeModel] = []
            said: list[str] = []
            closing = [t for m in work for t in m.closing]
            stuck: dict[UUID | None, list[str]] = {}
            if closing:
                shown += closing
                for trade, why in (await self._desk.leave(closing, f"{SWITCHED}{req.button}")).items():
                    stuck.setdefault(trade.run_id, []).append(f"{contract_name(trade.contract_id)}: {why}")
            for move in work:
                name = f"{move.run.name}: " if len(work) > 1 else ""
                if bad := stuck.get(move.run.id):
                    said.append(f"{name}{' '.join(bad)}" + (f" So {req.button} was not opened. Press again." if move.opening else ""))
                    continue
                if move.run.id in failed:
                    said.append(f"{name}{failed[move.run.id]}" + (" The other side was closed." if move.closing else ""))
                    continue
                legs, notes = picked[move.run.id]
                if not legs:
                    continue
                order = IntradaySetCreate(
                    id=self._set_id(req.id, move.run.id),
                    name=req.button,
                    trading_mode=req.trading_mode,
                    product_type=move.run.setup.get("product_type", "MARGIN"),
                    legs=legs,
                    account_ids=move.run.setup.get("account_ids", []),
                )
                try:
                    async with self._desk.sessions() as own:
                        done = await self._desk.open_set(own, order, run_id=move.run.id)
                except (RuntimeError, ValueError, SQLAlchemyError) as exc:
                    if not closing and len(work) == 1:
                        raise
                    said.append(
                        f"{name}{reason_of(exc)}" + (f" The other side was closed, but {req.button} was not opened." if move.closing else "")
                    )
                    continue
                shown += [t for t in await self.trades(session, [move.run.id]) if t.set_id == order.id]
                await session.execute(
                    update(IntradayRunModel)
                    .where(IntradayRunModel.id == move.run.id)
                    .values(used=IntradayRunModel.used | any(t.status != "FAILED" for t in done.trades))
                )
                await session.commit()
                said += [f"{name}{text}" for text in [done.problem, *notes] if text]
            if failed and not shown and len(work) == len(failed):
                raise IntradayError(" ".join(f"{why}" for why in failed.values()))
            rows = await self.trades(session, ids)
            keep = {t.id for t in shown}
            return IntradayOrdersSchema(
                trades=await self._desk.show_many(session, [t for t in rows if t.id in keep]), problem=" ".join(said) or None
            )
        finally:
            self.busy -= ids
            self._desk.look_soon()

    @staticmethod
    def _with_extras(move: Move) -> list[dict[str, object]]:
        legs = legs_of(move.run)
        new = [leg for leg, _ in move.opening if leg.extra and leg.id not in {k.id for k in legs}]
        return [leg.model_dump() for leg in [*legs, *new]]

    async def _fit_exits(self, session: AsyncSession, work: list[Move], button: str) -> None:
        """An index level that was a loss for UP is a profit for DOWN. It does not count for the new direction."""
        if button == "SIDEWAYS":
            return
        for move in work:
            if not move.opening and not move.closing:
                continue
            target_above = button == "UP"
            wrong = or_(
                (IntradayLevelModel.kind == "TARGET") & (IntradayLevelModel.above.is_not(target_above)),
                (IntradayLevelModel.kind.in_(("STOP", "TRAIL"))) & (IntradayLevelModel.above.is_(target_above)),
            )
            await session.execute(
                update(IntradayLevelModel)
                .where(
                    IntradayLevelModel.run_id == move.run.id,
                    IntradayLevelModel.symbol.is_not(None),
                    IntradayLevelModel.status.in_(("WAITING", "ASKING", "REACHED")),
                    wrong,
                )
                .values(
                    status="OFF",
                    message=f"{button} was pressed, and this level was for the other direction. Set a new one.",
                    acted_at=self._desk.now().astimezone(UTC),
                )
            )

    # -------------------------------------------------------------- The clock

    async def look(self, trades: list[IntradayTradeModel], now: datetime) -> list[IntradayRunModel]:
        """End what is over, and keep the margin of what runs."""
        async with self._desk.sessions() as session:
            runs = await self.active(session)
            still = {t.run_id for t in trades}
            over = [
                r
                for r in runs
                if r.id not in still and r.id not in self.busy and (r.used or aware(r.created_at).astimezone(now.tzinfo).date() < now.date())
            ]
            if over:
                # A press may have added a trade since these were read.
                fresh = {t.run_id for t in await self._desk.open_trades(session)}
                for run in over:
                    if run.id not in fresh and run.id not in self.busy:
                        await self._close(session, run)
                await session.commit()
        running = [r for r in runs if r.id in still]
        for run in running:
            self._ask_margin(run, [t for t in trades if t.run_id == run.id and t.filled_quantity])
        return runs

    def _ask_margin(self, run: IntradayRunModel, trades: list[IntradayTradeModel]) -> None:
        held = [(t, t.filled_quantity - t.closed_quantity - t.outside_quantity) for t in trades]
        held = [(t, q) for t, q in held if q > 0]
        what = tuple(sorted((t.contract_id, t.side, q) for t, q in held))
        known = self._margins.get(run.id)
        clock = asyncio.get_running_loop().time()
        same = known is not None and known[0] == what
        if not held or run.id in self._asking or (same and run.margin is not None) or (same and known is not None and clock - known[1] < _MARGIN_EVERY_S):
            return
        self._margins[run.id] = (what, clock)

        async def ask() -> None:
            try:
                total = await self.margin_of(run.symbol, [(t.contract_id, t.side, q, float(t.entry_price or 0)) for t, q in held])
                if total:
                    async with self._desk.sessions() as session:
                        await session.execute(update(IntradayRunModel).where(IntradayRunModel.id == run.id).values(margin=total))
                        await session.commit()
            except Exception as exc:  # noqa: BLE001 - asked again in a moment
                self._desk.note(f"The margin of a strategy is not known: {reason_of(exc)}")
            finally:
                self._asking.pop(run.id, None)

        self._asking[run.id] = asyncio.create_task(ask())

    async def margin_of(self, symbol: str, held: list[tuple[str, str, int, float]]) -> float | None:
        """What Dhan (or our own estimate) asks for these together. Only bought ones: what they cost."""
        cost = sum(q * price for _, side, q, price in held if side == "BUY")
        if all(side == "BUY" for _, side, _, _ in held):
            return round(cost, 2) or None
        provider = self._desk.margin
        now = self._desk.now()
        spot = await self._desk.live_spot(symbol)
        if provider is None or not spot:
            return None
        quotes = await self._desk.quotes([c for c, *_ in held])
        legs = []
        for contract_id, side, quantity, price in held:
            parsed, quote = parse_contract_id(contract_id), quotes.get(contract_id)
            lot = self._desk.lot_size(contract_id)
            legs.append(
                PayoffLeg(
                    leg_id=contract_id,
                    symbol=parsed.symbol,
                    expiry=parsed.expiry or now.date(),
                    option_type=parsed.kind,  # type: ignore[arg-type]
                    side=side,  # type: ignore[arg-type]
                    lots=max(1, quantity // lot),
                    lot_size=lot,
                    entry_price=quote.ltp if quote else price,
                    entry_iv=quote.iv / 100 if quote and quote.iv > 0 else 0.15,
                    strike=parsed.strike,
                    forward_at_base=quote.forward_price if quote and quote.forward_price > 0 else spot,
                    exchange=parsed.exchange,  # type: ignore[arg-type]
                )
            )
        total = (await provider.estimate_margin(legs, spot, now)).total_margin
        return round(total, 2) if total > 0 else None

    # ------------------------------------------------------------- The screen

    async def _todays(self, session: AsyncSession) -> list[IntradayRunModel]:
        now = self._desk.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        rows = await session.scalars(
            select(IntradayRunModel)
            .where(or_(IntradayRunModel.closed_at.is_(None), IntradayRunModel.closed_at >= midnight))
            .order_by(IntradayRunModel.created_at)
            .execution_options(populate_existing=True)
        )
        return list(rows.all())

    async def show(self, session: AsyncSession, buttons: IntradayButtonsSchema) -> list[IntradayRunSchema]:
        runs = await self._todays(session)
        trades = await self.trades(session, [r.id for r in runs])
        results = await self._desk.results(trades)
        real = await automatic_real(session)
        shown = []
        for run in runs:
            mine = [t for t in trades if t.run_id == run.id]
            if run.closed_at is not None and not any(t.filled_quantity for t in mine):
                continue
            parts = [results[t.id] for t in mine if t.filled_quantity]
            pnl = sum(p for p in parts if p is not None) if parts and all(p is not None for p in parts) else None
            legs = legs_of(run)
            shown.append(
                IntradayRunSchema(
                    id=run.id,
                    plan_id=run.plan_id,
                    name=run.name,
                    symbol=run.symbol,
                    expiry=run.expiry,
                    trading_mode=run.trading_mode,  # type: ignore[arg-type]
                    follows=run.follows,
                    mode=run.mode,  # type: ignore[arg-type]
                    asks=self.what_happens(run, real) != run.mode,
                    legs=legs,
                    running=sides_of(legs, mine),
                    open=any(t.status not in _DONE for t in mine),
                    closed=run.closed_at is not None,
                    current=run.closed_at is None and run.plan_id == buttons.active,
                    pnl=round(pnl, 2) if pnl is not None else None,
                    margin=run.margin,
                    pnl_pct=round(pnl / run.margin * 100, 2) if pnl is not None and run.margin else None,
                    slippage_pct=together(
                        (t.slippage_pct, float(t.entry_price or 0) * t.filled_quantity) for t in mine
                    ),
                )
            )
        return shown
