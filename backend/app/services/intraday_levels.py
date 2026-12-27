"""Levels for the buttons of the Intraday page: where to enter, take the profit or get out.

A level is a price of the index or share, or (for everything together) a profit or loss in rupees. When it is
reached the app trades at once or only tells, as the user chose for that level. The rules it keeps:
- A level works once, on one day. Its own id is the id of the trade it opens, so it can't open two.
- It opens a real trade only if the user confirmed that for this level.
- An entry needs the price to cross the level while the app is watching. If the market opens beyond it, or the
  app was not looking, nothing is traded and the user is told.
- An exit closes whenever the price is beyond its level, and goes on until everything is closed.
- After EXIT ALL, the overall limits or the kill switch no waiting level opens anything.
- Without a live price nothing is traded, and the user is told when that lasts.
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.calendar import IST, future_contract_for, is_trading_day, options_close
from app.core.contracts import build_spot_contract_id
from app.core.money import indian
from app.db.models import IntradayLevelModel, IntradayTradeModel
from app.quant.mock_chain import MockChainData
from app.schemas.domain import (
    IntradayLevelCreate,
    IntradayLevelSchema,
    IntradayPlanLeg,
    IntradaySetCreate,
    IntradaySetLeg,
)
from app.services.intraday_base import IntradayError, aware, reason_of

if TYPE_CHECKING:
    from app.services.intraday import IntradayDesk

logger = logging.getLogger(__name__)

_OPEN = time(9, 15)
_SEEN_WITHIN = timedelta(seconds=60)  # an entry counts only if the other side was seen this recently
_ANSWER_WITHIN_S = 4.0  # a slow price must not hold up the stops of other trades
_LOST_AFTER = timedelta(minutes=2)
_BLIND_AFTER = timedelta(minutes=1)
_FAR_OFF = 0.5  # an option this far from the wanted price is not what was meant
_MOST = 60
_NEAR_PCT = 1.0  # this close to an entry, its options are streamed already
_PREPARE_EVERY = timedelta(seconds=20)
_CHAIN_KEPT = timedelta(seconds=60)
_TICK_WITHIN_S = 2.5  # how long an order waits for the first streamed price of its options
_AT_WORK = ("BUSY", "CLOSING")
CLOSED_ALL = "Everything was closed, so this no longer opens by itself."


def choose_legs(
    legs: list[IntradayPlanLeg], chain: MockChainData, *, boost: int, match_premium: bool, basis: str
) -> list[IntradaySetLeg]:
    """The real options behind a button right now. The same choice as chooseLegs on the page."""
    price = {"fut": chain.futures_price, "synth": chain.forward_price}.get(basis, 0.0)
    price = price if price > 0 else chain.spot
    rows = sorted(chain.rows, key=lambda r: r.strike)
    if not legs:
        raise IntradayError("No legs are linked to this button.")
    if price <= 0 or not rows:
        raise IntradayError("The strike at the money is not known.")
    at = min(range(len(rows)), key=lambda i: abs(rows[i].strike - price))
    chosen: list[IntradaySetLeg] = []
    taken: set[tuple[str, float]] = set()
    for leg in legs:
        prices = {r.strike: (r.ce_ltp if leg.kind == "CE" else r.pe_ltp) for r in rows}
        row = rows[at + leg.offset] if 0 <= at + leg.offset < len(rows) else None
        if match_premium and leg.premium:
            wanted = leg.premium
            free = [r for r in rows if prices[r.strike] > 0 and (leg.kind, r.strike) not in taken]
            row = min(free, key=lambda r: abs(prices[r.strike] - wanted), default=None)
            if row is None or abs(prices[row.strike] - wanted) > wanted * _FAR_OFF:
                raise IntradayError(f"No {leg.kind} costs about ₹{wanted:g}.")
        if row is None:
            raise IntradayError(f"The strike to {leg.side.lower()} the {leg.kind} is not in the list.")
        if prices[row.strike] <= 0:
            raise IntradayError(f"{row.strike:g} {leg.kind} has no price.")
        taken.add((leg.kind, row.strike))
        contract_id = row.ce_contract_id if leg.kind == "CE" else row.pe_contract_id
        chosen.append(IntradaySetLeg(id=leg.id, contract_id=contract_id, side=leg.side, lots=leg.lots * boost))
    return chosen


def legs_text(legs: list[IntradaySetLeg]) -> str:
    parts = [
        f"{leg.side.lower()} {' '.join(leg.contract_id.split(':')[3:])}{f' × {leg.lots}' if leg.lots > 1 else ''}"
        for leg in sorted(legs, key=lambda leg: leg.side != "BUY")
    ]
    return ", ".join(parts)


def moved(above: bool, level: float, trail: float | None, mark: float | None, value: float) -> tuple[float, float]:
    """The level and its mark after this price: for every `trail` points away from the level, it follows as far."""
    mark = value if mark is None else mark
    if not trail:
        return level, mark
    way = -1 if above else 1  # a level above follows a falling price, one below a rising price
    steps = math.floor((value - mark) * way / trail + 1e-9)
    if steps < 1:
        return level, mark
    return round(level + way * steps * trail, 2), round(mark + way * steps * trail, 2)


def _beyond(above: bool, level: float, value: float) -> bool:
    return value >= level if above else value <= level


def _show(value: float) -> str:
    return f"{value:,.2f}".removesuffix(".00")


class LevelWatch:
    def __init__(self, desk: IntradayDesk) -> None:
        self._desk = desk
        self._near: dict[UUID, datetime] = {}  # when an entry's price was last seen short of its level
        self._sending: dict[UUID, asyncio.Task[None]] = {}
        self._blind: dict[UUID, datetime] = {}
        self._likely: dict[UUID, list[str]] = {}  # the options that an entry would trade
        self._prepared: dict[UUID, datetime] = {}
        self._preparing: dict[UUID, asyncio.Task[None]] = {}
        self._chains: dict[tuple[str, str], tuple[datetime, MockChainData]] = {}
        self._changing = asyncio.Lock()
        self.watching = False  # a price has to be looked at every second
        self.streams: set[str] = set()
        self.covers: set[UUID] = set()  # trades that a level may close

    # ------------------------------------------------------------ The screen

    def _day(self, now: datetime) -> date:
        """Today, or the next trading day once today's market is over."""
        day = now.date()
        if is_trading_day(day) and now.time() < options_close(day):
            return day
        day += timedelta(days=1)
        while not is_trading_day(day):
            day += timedelta(days=1)
        return day

    async def show(self, session: AsyncSession, now: datetime) -> list[IntradayLevelSchema]:
        rows = await session.scalars(
            select(IntradayLevelModel)
            .where(or_(IntradayLevelModel.day >= now.date(), IntradayLevelModel.status.in_(_AT_WORK)))
            .order_by(IntradayLevelModel.created_at)
            .execution_options(populate_existing=True)
        )
        return [self._schema(r) for r in rows]

    @staticmethod
    def _schema(row: IntradayLevelModel) -> IntradayLevelSchema:
        return IntradayLevelSchema(
            id=row.id,
            day=row.day,
            trading_mode=row.trading_mode,  # type: ignore[arg-type]
            button=row.button,  # type: ignore[arg-type]
            kind=row.kind,  # type: ignore[arg-type]
            symbol=row.symbol,
            above=row.above,
            first_level=row.first_level,
            level=row.level,
            trail=row.trail,
            passed=row.kind == "TARGET" and row.mark is not None,
            trades=row.trades,
            boost=bool(row.setup.get("boost")),
            match_premium=bool(row.setup.get("match_premium")),
            expiry=row.setup.get("expiry"),
            status=row.status,  # type: ignore[arg-type]
            message=row.message,
            acted_at=aware(row.acted_at) if row.acted_at else None,
        )

    async def save(self, session: AsyncSession, req: IntradayLevelCreate) -> None:
        """A new level. It takes the place of the one that was set for the same thing."""
        if await session.get(IntradayLevelModel, req.id) is not None:
            return  # the same request again, after its answer was lost
        now = self._desk.now()
        day, live = self._day(now), req.trading_mode == "DHAN_LIVE"
        if req.kind == "ENTRY" and req.trades and live and not req.confirmed:
            raise IntradayError("Confirm first that the app may open this real trade by itself.")
        value = await self._desk.live_spot(req.symbol) if req.symbol and self._is_open(now) else None
        above = req.above
        if req.kind == "ENTRY":
            assert req.symbol is not None and req.expiry is not None
            last = value or (await self._desk.last_spot(req.symbol, req.expiry))
            if not last:
                raise IntradayError(f"The price of {req.symbol} is not known right now. Try again in a moment.")
            if last == req.level:
                raise IntradayError(f"{req.symbol} is at {_show(last)} right now. Choose a level above or below it.")
            above = req.level > last
            if req.trades:
                await self._desk.can_open(session, req.button, req.expiry, day)
        elif req.button in ("UP", "DOWN"):
            above = (req.kind == "TARGET") == (req.button == "UP")
        elif req.symbol is None:
            above = req.kind == "TARGET"
        assert above is not None
        level = -req.level if req.symbol is None and req.kind == "STOP" else req.level
        if live and req.trades and day == now.date():
            self._desk.check_login(req.account_ids, datetime.combine(day, options_close(day), IST))
        if req.kind != "ENTRY" and value is not None and _beyond(above, level, value):
            open_rows = await self._desk.open_trades(session)
            if self._scope(req.button, req.symbol, req.trading_mode, open_rows):
                raise IntradayError(
                    f"{req.symbol} is at {_show(value)}, already {'above' if above else 'below'} {_show(level)}. "
                    "Choose another level, or close the trade now."
                )
        async with self._changing:
            slot = [
                IntradayLevelModel.trading_mode == req.trading_mode,
                IntradayLevelModel.button == req.button,
                IntradayLevelModel.kind == req.kind,
                IntradayLevelModel.symbol.is_(None) if req.symbol is None else IntradayLevelModel.symbol == req.symbol,
                IntradayLevelModel.status.not_in(_AT_WORK),
            ]
            if req.button in ("SIDEWAYS", "ALL") and req.kind != "ENTRY":
                slot.append(IntradayLevelModel.above == above)
            await session.execute(delete(IntradayLevelModel).where(*slot))
            await session.execute(
                delete(IntradayLevelModel).where(
                    IntradayLevelModel.day < now.date(), IntradayLevelModel.status.not_in(_AT_WORK)
                )
            )
            if len((await session.scalars(select(IntradayLevelModel.id))).all()) >= _MOST:
                raise IntradayError("There are too many levels. Remove some first.")
            session.add(
                IntradayLevelModel(
                    id=req.id,
                    day=day,
                    trading_mode=req.trading_mode,
                    button=req.button,
                    kind=req.kind,
                    symbol=req.symbol,
                    above=above,
                    first_level=level,
                    level=level,
                    trail=req.trail,
                    mark=value if req.kind == "ENTRY" else None,
                    trades=req.trades,
                    setup={
                        "expiry": req.expiry.isoformat() if req.expiry else None,
                        "boost": req.boost,
                        "match_premium": req.match_premium,
                        "atm_basis": req.atm_basis,
                        "account_ids": req.account_ids,
                    },
                    used=False,
                    status="WAITING",
                    created_at=now.astimezone(UTC),
                )
            )
            await session.commit()
        if req.kind == "ENTRY" and value is not None:
            self._near[req.id] = now
        self._desk.look_soon()

    async def remove(self, session: AsyncSession, level_id: UUID) -> None:
        async with self._changing:
            done = await session.execute(
                delete(IntradayLevelModel).where(
                    IntradayLevelModel.id == level_id, IntradayLevelModel.status.not_in(_AT_WORK)
                )
            )
            await session.commit()
        if not done.rowcount and await session.get(IntradayLevelModel, level_id) is not None:  # type: ignore[attr-defined]
            raise IntradayError("This level was just reached, so it can't be removed any more. See your trades.")
        self._near.pop(level_id, None)

    # --------------------------------------------------------- By the buttons

    async def check_press(self, session: AsyncSession, req: IntradaySetCreate, symbol: str) -> None:
        """A trade whose own exit level is already passed would be closed the moment it is open."""
        rows = await session.scalars(
            select(IntradayLevelModel).where(
                IntradayLevelModel.status == "WAITING",
                IntradayLevelModel.day == self._desk.now().date(),
                IntradayLevelModel.trading_mode == req.trading_mode,
                IntradayLevelModel.kind != "ENTRY",
                IntradayLevelModel.trades.is_(True),
                IntradayLevelModel.symbol == symbol,
                IntradayLevelModel.button.in_((req.name, "ALL")),
            )
        )
        levels = [r for r in rows if not r.used]
        value = await self._desk.live_spot(symbol) if levels else None
        for row in levels:
            if value is not None and _beyond(row.above, row.level, value):
                raise IntradayError(
                    f"{symbol} is at {_show(value)}, but {self._name(row)} is set to close "
                    f"{'above' if row.above else 'below'} {_show(row.level)}. Change or remove that level first. "
                    "Nothing was sent."
                )

    async def call_off(self, session: AsyncSession, mode: str, why: str, symbol: str | None = None) -> None:
        """Nothing may open by itself any more."""
        found = [
            IntradayLevelModel.trading_mode == mode,
            IntradayLevelModel.kind == "ENTRY",
            IntradayLevelModel.trades.is_(True),
            IntradayLevelModel.status == "WAITING",
        ]
        if symbol is not None:
            found.append(IntradayLevelModel.symbol == symbol)
        await session.execute(
            update(IntradayLevelModel).where(*found).values(status="OFF", message=why, acted_at=self._desk.now().astimezone(UTC))
        )
        await session.commit()

    # -------------------------------------------------------------- The clock

    @staticmethod
    def _prices_of(row: IntradayLevelModel) -> list[str]:
        """What has to be streamed for this level: its index or share, and the future if that decides the strike."""
        if row.symbol is None:
            return []
        needed = [build_spot_contract_id(row.symbol)]
        if row.kind == "ENTRY" and row.trades and row.setup.get("atm_basis") == "fut":
            needed.append(future_contract_for(row.symbol, date.fromisoformat(row.setup["expiry"])))
        return needed

    @staticmethod
    def _is_open(now: datetime) -> bool:
        return is_trading_day(now.date()) and _OPEN <= now.time() < options_close(now.date())

    @staticmethod
    def _name(row: IntradayLevelModel) -> str:
        if row.button != "ALL":
            return row.button
        return f"all {row.symbol} trades" if row.symbol else "everything"

    @staticmethod
    def _scope(button: str, symbol: str | None, mode: str, rows: Iterable[IntradayTradeModel]) -> list[IntradayTradeModel]:
        """The open trades a level is about."""
        return [
            t
            for t in rows
            if t.trading_mode == mode
            and (button == "ALL" or t.set_name == button)
            and (symbol is None or t.contract_id.split(":")[1] == symbol)
        ]

    async def _set(self, row: IntradayLevelModel, *, was: str = "WAITING", **values: Any) -> bool:
        """Change a level, unless the user removed it or another copy of the server got there first."""
        async with self._desk.sessions() as session:
            done = await session.execute(
                update(IntradayLevelModel)
                .where(IntradayLevelModel.id == row.id, IntradayLevelModel.status == was)
                .values(**values)
            )
            await session.commit()
        return bool(done.rowcount)  # type: ignore[attr-defined]

    async def look(self, trades: list[IntradayTradeModel], now: datetime) -> None:
        async with self._desk.sessions() as session:
            rows = list(
                await session.scalars(
                    select(IntradayLevelModel).where(IntradayLevelModel.status.in_(("WAITING", *_AT_WORK)))
                )
            )
        today = [r for r in rows if r.day == now.date()]
        is_open = self._is_open(now)
        self.watching = is_open and bool(today)
        self.streams = {c for r in today for c in self._prices_of(r)} if is_open else set()
        here = {r.id for r in rows}
        for memory in (self._near, self._blind, self._likely, self._prepared):
            for gone in [k for k in memory if k not in here]:
                del memory[gone]  # type: ignore[attr-defined]
        self.streams |= {c for ids in self._likely.values() for c in ids} if is_open else set()
        self.covers = set()
        for row in rows:
            if row.status == "BUSY":
                await self._after_restart(row, now)
            elif row.day < now.date() or (row.day == now.date() and now.time() >= options_close(row.day)):
                await self._set(row, was=row.status, status="OFF", message="The market closed.", acted_at=now.astimezone(UTC))
        if not is_open:
            return
        waiting = [r for r in today if r.status != "BUSY"]
        symbols = sorted({r.symbol for r in waiting if r.symbol})
        found = await asyncio.gather(*(asyncio.wait_for(self._desk.live_spot(s), _ANSWER_WITHIN_S) for s in symbols), return_exceptions=True)
        prices = {s: p for s, p in zip(symbols, found, strict=True) if isinstance(p, float) and p > 0}
        stopped = self._desk.stopped_at
        for row in waiting:
            if row.kind == "ENTRY":
                await self._look_entry(row, prices.get(row.symbol or ""), stopped, now)
            else:
                await self._look_exit(row, prices.get(row.symbol or ""), trades, now)

    def _say(self, row: IntradayLevelModel, text: str, tag: str = "") -> None:
        live = row.trading_mode == "DHAN_LIVE"
        kind = "PRICE" if not row.trades else "ORDERS" if live else "PAPER"
        self._desk.tell("RISK" if tag and live else kind, text, f"intraday-level:{row.id}{tag}")

    def _is_blind(self, row: IntradayLevelModel, blind: bool, what: str, now: datetime) -> bool:
        if not blind:
            self._blind.pop(row.id, None)
            return False
        since = self._blind.setdefault(row.id, now)
        if now - since >= _BLIND_AFTER:
            self._say(
                row,
                f"⚠️ There is no live price since {since:%H:%M}, so {what} is NOT being watched. Check the Dhan connection.",
                f":blind:{since:%H%M}",
            )
        return True

    async def _look_entry(self, row: IntradayLevelModel, price: float | None, stopped: datetime | None, now: datetime) -> None:
        if row.trades and stopped is not None and aware(row.created_at) < stopped:
            await self._set(row, status="OFF", message="Trading was stopped.", acted_at=now.astimezone(UTC))
            return
        if self._is_blind(row, price is None, f"your level to enter {row.button}", now) or price is None:
            return
        if not _beyond(row.above, row.level, price):
            self._near[row.id] = now
            self._prepare(row, price, now)
            level, mark = moved(row.above, row.level, row.trail, row.mark, price)
            if (level, mark) != (row.level, row.mark):
                await self._set(row, level=level, mark=mark)
            return
        at = f"{row.symbol} {'rose' if row.above else 'fell'} to {_show(row.level)}"
        if not row.trades:
            text = f"{at}: your level for {row.button}."
            if await self._set(row, status="REACHED", message=f"{text} Nothing was traded.", acted_at=now.astimezone(UTC)):
                self._say(row, f"🔔 {text} It is now at {_show(price)}. Nothing was traded.")
            return
        seen = self._near.get(row.id)
        if seen is None or now - seen > _SEEN_WITHIN:
            text = (
                f"{row.symbol} was already past {_show(row.level)} when the app could look (now {_show(price)}), so "
                f"{row.button} was not traded. Press the button if you still want it."
            )
            if await self._set(row, status="FAILED", message=text, acted_at=now.astimezone(UTC)):
                self._say(row, f"⚠️ {text}")
            return
        if await self._set(row, status="BUSY", acted_at=now.astimezone(UTC)):
            self._sending[row.id] = asyncio.create_task(self._enter(row, at))

    def _prepare(self, row: IntradayLevelModel, price: float, now: datetime) -> None:
        """Near its level: find out what would be traded there, so that these prices are streamed by then."""
        close = abs(row.level - price) <= price * _NEAR_PCT / 100
        due = now - self._prepared.get(row.id, now - _PREPARE_EVERY) >= _PREPARE_EVERY
        if not row.trades or not close or not due or row.id in self._preparing:
            return
        self._prepared[row.id] = now

        async def find() -> None:
            try:
                chain = await self.chain(row, new=True)
                self._likely[row.id] = [leg.contract_id for leg in await self._desk.legs_at(row, chain, row.level)]
            except Exception as exc:  # noqa: BLE001 - only a head start; the real choice is made at the level
                logger.info("Could not prepare a level: %s", reason_of(exc))
            finally:
                self._preparing.pop(row.id, None)

        self._preparing[row.id] = asyncio.create_task(find())

    async def chain(self, row: IntradayLevelModel, new: bool) -> MockChainData:
        """The option chain for an entry. A minute old is good enough for its strikes, not for its prices."""
        assert row.symbol is not None
        key, now = (row.symbol, row.setup["expiry"]), self._desk.now()
        kept = self._chains.get(key)
        if not new and kept is not None and now - kept[0] <= _CHAIN_KEPT:
            return kept[1]
        chain = await self._desk.live_chain(row.symbol, date.fromisoformat(row.setup["expiry"]))
        if chain is None:
            raise IntradayError("The live option prices are missing.")
        self._chains = {k: v for k, v in self._chains.items() if now - v[0] <= _CHAIN_KEPT} | {key: (now, chain)}
        return chain

    async def stream(self, row: IntradayLevelModel, contract_ids: list[str]) -> None:
        """Wait a moment for the streamed price of these: a limit from an older one may not fill."""
        self._likely[row.id] = contract_ids
        self.streams |= set(contract_ids)
        self._desk.look_soon()
        end = asyncio.get_running_loop().time() + _TICK_WITHIN_S
        while not self._desk.is_streamed(contract_ids) and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.1)

    async def _enter(self, row: IntradayLevelModel, at: str) -> None:
        try:
            try:
                said = await self._desk.open_by_level(row)
                status, message = "DONE", f"{at}. {said}"
            except Exception as exc:  # noqa: BLE001 - whatever went wrong, the user must hear about it
                why = reason_of(exc)
                logger.warning("A level could not open its trade: %s", why)
                status, message = "FAILED", f"{at}, but {row.button} was not opened. {why}"
            await self._set(row, was="BUSY", status=status, message=message)
            self._say(row, f"{'⚠️ ' if status == 'FAILED' else ''}{message}")
        finally:
            self._sending.pop(row.id, None)

    async def _after_restart(self, row: IntradayLevelModel, now: datetime) -> None:
        """The server stopped while this level was opening its trade. It is never sent a second time."""
        if row.id in self._sending or (row.acted_at and now - aware(row.acted_at) < _LOST_AFTER):
            return
        opened = await self._desk.was_opened(row.id)
        text = (
            f"The app restarted while it opened {row.button} at {_show(row.level)}. "
            + ("Check the trade below." if opened else "Nothing was sent.")
        )
        if await self._set(row, was="BUSY", status="DONE" if opened else "FAILED", message=text):
            self._say(row, f"⚠️ {text}", ":restart")

    async def _look_exit(
        self, row: IntradayLevelModel, price: float | None, trades: list[IntradayTradeModel], now: datetime
    ) -> None:
        about = self._scope(row.button, row.symbol, row.trading_mode, trades)
        self.covers |= {t.id for t in about}
        still = [t for t in about if t.closing_since is None]
        if row.status == "CLOSING":
            before = aware(row.acted_at) if row.acted_at else now
            if old := [t.id for t in still if aware(t.opened_at) <= before]:
                await self._desk.order_out(old, row.message or "Level reached")
            else:
                await self._set(row, was="CLOSING", status="DONE")
            return
        if not any(t.filled_quantity for t in still):
            if row.used and not still:
                await self._set(row, status="OFF", message="The trade was closed.", acted_at=now.astimezone(UTC))
            self._blind.pop(row.id, None)
            return
        value = price if row.symbol else await self._desk.result_of(still, now)
        if self._is_blind(row, value is None, f"your exit level for {self._name(row)}", now) or value is None:
            return
        level, mark, hit = row.level, row.mark, False
        if row.kind == "TARGET":
            if mark is None:
                hit = _beyond(row.above, level, value)
                if hit and row.trail:  # let it run, and leave once this much is given back
                    mark, hit = value, False
            else:
                mark = max(mark, value) if row.above else min(mark, value)
                hit = (mark - value if row.above else value - mark) >= (row.trail or 0)
        else:
            hit = _beyond(row.above, level, value)
            if not hit:
                level, mark = moved(row.above, level, row.trail, mark, value)
        if not hit:
            if (level, mark, True) != (row.level, row.mark, row.used):
                await self._set(row, level=level, mark=mark, used=True)
            return
        text = self._why(row, value, mark)
        if not row.trades:
            if await self._set(row, status="REACHED", used=True, message=f"{text}. Nothing was closed.", acted_at=now.astimezone(UTC)):
                self._say(row, f"🔔 {text}: your exit level for {self._name(row)}. Nothing was closed.")
            return
        if await self._set(row, status="CLOSING", used=True, message=text, acted_at=now.astimezone(UTC)):
            await self._desk.order_out([t.id for t in still], text)
            if row.button == "ALL":
                async with self._desk.sessions() as session:
                    await self.call_off(session, row.trading_mode, CLOSED_ALL, row.symbol)

    @staticmethod
    def _why(row: IntradayLevelModel, value: float, mark: float | None) -> str:
        if row.symbol is None:
            if row.kind == "TARGET":
                back = f", then gave back ₹{indian(row.trail)}" if row.trail else ""
                return f"Overall target of ₹{indian(row.level)} reached{back}"
            return f"Overall stop loss at ₹{indian(row.level)} reached" if row.level < 0 else f"Overall trailing stop at ₹{indian(row.level)} reached"
        if row.kind == "TARGET":
            back = f", then came back {row.trail:g} points from {_show(mark)}" if row.trail and mark is not None else ""
            return f"{row.symbol} target {_show(row.level)} reached{back}"
        return f"{row.symbol} {'rose' if row.above else 'fell'} to {_show(row.level)}"


def set_id_of(level_id: UUID) -> UUID:
    """The id of the set that a level opens: always the same, so it can be opened only once."""
    return uuid.uuid5(level_id, "set")
