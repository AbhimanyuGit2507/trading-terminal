"""Breakout entries, comparing settings, and paper trading a tested strategy on live prices."""

from __future__ import annotations

import math
import random
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.calendar import IST, ExpiryInfo, get_expiries
from app.db.base import Base
from app.db.models import StrategyRuleLogModel, StrategyRuleModel, StrategyRuleTradeModel
from app.db.session import get_db_session
from app.main import app
from app.quant.mock_chain import MockChainData, MockOptionRow
from app.schemas.domain import (
    BacktestLegRule,
    BacktestRunRequest,
    BreakoutRule,
    CompareRequest,
    NamedRequest,
    TogetherRequest,
    Variation,
)
from app.services import strategy_lab
from app.services.backtest_engine import run_many, run_parquet_backtest
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions
from app.services.live_strategies import StrategyRunner, compare_with_test
from app.services.strategy_lab import compare_settings, run_together, with_setting

DAY = date(2026, 11, 18)
EXPIRY = date(2026, 11, 23)
LOT = 65
STRIKES = [24000.0 + 50 * i for i in range(17)]


def _price(spot: float, strike: float, opt: str) -> float:
    """A smooth made-up premium: enough to have stops, targets and ranges to hit."""
    inside = spot - strike if opt == "CE" else strike - spot
    return round(0.5 * (inside + math.hypot(inside, 200)), 2)


def _bars(day: date, spots: dict[str, float], expiry: date = EXPIRY) -> list[HistoricalOptionBar]:
    bars = []
    for clock, spot in spots.items():
        at = datetime.combine(day, datetime.strptime(clock, "%H:%M").time())
        for strike in STRIKES:
            for opt in ("CE", "PE"):
                px = _price(spot, strike, opt)
                bars.append(
                    HistoricalOptionBar(at, "NIFTY", expiry, strike, opt, px, px, px, px, 1, 1, 0.14, spot, spot, "dhan")  # type: ignore[arg-type]
                )
    return bars


def _path(moves: dict[str, float], start: float = 24400.0) -> dict[str, float]:
    """Every minute of the day, holding each given price until the next one."""
    spots, now = {}, start
    for minute in range(9 * 60 + 15, 15 * 60 + 30):
        clock = f"{minute // 60:02d}:{minute % 60:02d}"
        now = moves.get(clock, now)
        spots[clock] = now
    return spots


def _request(**kw: Any) -> BacktestRunRequest:
    base: dict[str, Any] = {
        "symbol": "NIFTY", "from_date": DAY, "to_date": DAY, "entry_time": "09:15", "exit_time": "15:15",
        "breakout": BreakoutRule(range_until="09:30", last_entry="14:00"),
        "legs": [
            BacktestLegRule(option_type="CE", side="BUY", when="UP"),
            BacktestLegRule(option_type="PE", side="BUY", when="DOWN"),
        ],
    }
    return BacktestRunRequest(**(base | kw))


def _run(tmp_path: Path, moves: dict[str, float], **kw: Any):  # type: ignore[no-untyped-def]
    write_parquet_partitions(tmp_path, _bars(DAY, _path(moves)))
    return run_parquet_backtest(tmp_path, _request(**kw))


RANGE = {"09:16": 24440.0, "09:20": 24380.0, "09:25": 24410.0}  # 24,380 to 24,440


def test_each_side_of_the_range_trades_its_own_leg(tmp_path: Path) -> None:
    up = _run(tmp_path / "up", RANGE | {"09:40": 24440.0, "10:00": 24455.0, "15:15": 24600.0})
    [trade] = up.trades
    assert (trade.entry_time, trade.exit_time, trade.legs_summary[:9]) == ("10:00", "15:15", "B 24450CE")
    down = _run(tmp_path / "down", RANGE | {"11:00": 24370.0})
    assert down.trades[0].legs_summary.startswith("B 24350PE") and down.trades[0].entry_time == "11:00"
    quiet = _run(tmp_path / "quiet", RANGE)
    assert quiet.total_trades == 0 and quiet.days_tested == 1 and "stayed inside" in quiet.warnings[0]
    late = _run(tmp_path / "late", RANGE | {"14:01": 24500.0})
    assert late.total_trades == 0


def test_the_stop_and_target_sit_on_the_index(tmp_path: Path) -> None:
    rule = {"range_until": "09:30", "last_entry": "14:00"}
    moves = RANGE | {"10:00": 24455.0, "10:30": 24409.0, "11:00": 24379.0, "12:00": 24500.0}
    middle = _run(tmp_path, moves, breakout=BreakoutRule(**rule, stop_at="MIDDLE"))
    assert (middle.trades[0].exit_time, middle.trades[0].exit_reason) == ("10:30", "Index Stop")
    other = _run(tmp_path, moves, breakout=BreakoutRule(**rule, stop_at="OTHER_SIDE"))
    assert other.trades[0].exit_time == "11:00"
    target = _run(tmp_path, moves, breakout=BreakoutRule(**rule, target_x=1.0))
    assert (target.trades[0].exit_time, target.trades[0].exit_reason) == ("12:00", "Index Target")
    # The stop on one side is a breakout on the other, and a side needs a return before it trades again.
    turn = _run(tmp_path, moves, breakout=BreakoutRule(**rule, stop_at="OTHER_SIDE", max_trades=5))
    assert [t.entry_time for t in turn.trades] == ["10:00", "11:00", "12:00"]


def test_a_buffer_ignores_small_breaks_and_gaps_in_the_range_skip_the_day(tmp_path: Path) -> None:
    moves = RANGE | {"10:00": 24455.0, "11:00": 24500.0}
    res = _run(tmp_path / "a", moves, breakout=BreakoutRule(range_until="09:30", buffer_pct=0.1))
    assert res.trades[0].entry_time == "11:00"
    spots = {k: v for k, v in _path(moves).items() if not "09:17" <= k <= "09:26"}
    write_parquet_partitions(tmp_path / "b", _bars(DAY, spots))
    res = run_parquet_backtest(tmp_path / "b", _request())
    assert res.skipped_days == {"The range was not fully recorded": 1}


def test_a_breakout_missed_during_a_gap_in_prices_is_not_chased(tmp_path: Path) -> None:
    moves = RANGE | {"10:00": 24455.0, "11:00": 24410.0, "12:00": 24470.0}
    spots = {k: v for k, v in _path(moves).items() if not "09:50" <= k <= "10:20"}
    write_parquet_partitions(tmp_path, _bars(DAY, spots))
    assert run_parquet_backtest(tmp_path, _request()).trades[0].entry_time == "12:00"


def test_a_premium_breakout_waits_for_each_leg(tmp_path: Path) -> None:
    legs = [BacktestLegRule(option_type=o, side="SELL") for o in ("CE", "PE")]  # type: ignore[arg-type]
    rule = BreakoutRule(watch="PREMIUM", range_until="09:30", last_entry="14:00", stop_at="OTHER_SIDE")
    # Rising index: the put falls below its range at 10:00, the call never does before 14:00.
    res = _run(tmp_path, RANGE | {"10:00": 24455.0, "14:30": 24300.0}, legs=legs, breakout=rule)
    [trade] = res.trades
    assert "CE" not in trade.legs_summary and "at 10:00" in trade.legs_summary
    assert trade.exit_reason == "Leg SL" and trade.exit_time == "14:30"


@pytest.mark.parametrize(
    "bad",
    [
        {"breakout": BreakoutRule(range_until="09:10")},
        {"breakout": BreakoutRule(last_entry="15:20")},
        {"breakout": BreakoutRule(watch="PREMIUM", target_x=1.0)},
        {"breakout": BreakoutRule(watch="PREMIUM", stop_at="MIDDLE"),
         "legs": [BacktestLegRule(option_type="CE", side="BUY", when="DOWN")]},
        {"legs": [BacktestLegRule(option_type="CE", side="BUY", wait_trade_pct=5)]},
    ],
)
def test_contradicting_breakout_rules_are_refused(tmp_path: Path, bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        run_parquet_backtest(tmp_path, _request(**bad))


def test_strikes_by_straddle_width_and_a_rising_profit_lock(tmp_path: Path) -> None:
    legs = [BacktestLegRule(option_type="CE", side="BUY", strike_selection="STRADDLE_WIDTH", target_value=1.0)]
    # At 24,400 each ATM option costs 100, so one straddle away is 24,600.
    moves = {"10:00": 24500.0, "11:00": 24600.0, "12:00": 24560.0, "13:00": 24400.0}
    plain = {"breakout": None, "legs": legs, "entry_time": "09:20"}
    assert _run(tmp_path, moves, **plain).trades[0].legs_summary.startswith("B 24600CE")
    lock = {"lock_profit_trigger_inr": 1000, "lock_profit_floor_inr": 500}
    still = _run(tmp_path, moves, **plain, **lock)
    assert still.trades[0].exit_time == "13:00"
    rising = _run(tmp_path, moves, **plain, **lock, lock_profit_step_inr=500, lock_profit_raise_inr=500)
    assert rising.trades[0].exit_time == "12:00" and rising.trades[0].exit_reason == "Locked Profit"


# ------------------------------------------------------------- the strategy lab


def _month(tmp_path: Path) -> list[date]:
    rng = random.Random(3)
    days = [date(2026, 11, d) for d in (2, 3, 4, 5, 6, 9, 11, 12, 13, 16, 17, 18, 19, 20, 23, 25)]
    bars = []
    for day in days:
        expiry = next(e.expiry_date for e in get_expiries("NIFTY", day))
        path = {f"{h:02d}:{m:02d}": 24400.0 + rng.gauss(0, 60) for h in range(10, 15) for m in (0, 30)}
        spots = {k: v for k, v in _path(path).items() if k[-1] in "05"}
        bars += _bars(day, spots, expiry)
    write_parquet_partitions(tmp_path, bars)
    return days


def test_comparing_settings_keeps_later_dates_aside(tmp_path: Path) -> None:
    days = _month(tmp_path)
    base = _request(
        from_date=days[0], to_date=days[-1], breakout=None, entry_time="09:20",
        legs=[BacktestLegRule(option_type=o, side="SELL", stop_loss_pct=25) for o in ("CE", "PE")],  # type: ignore[arg-type]
    )
    res = compare_settings(
        tmp_path,
        CompareRequest(base=base, vary=[Variation(field="stop_loss_pct", values=[25, 50, None]),
                                        Variation(field="exit_time", values=["12:00", "15:15"])]),
    )
    assert len(res.variants) == 6 and [v.is_yours for v in res.variants].index(True) == 1
    assert res.later_from == days[int(len(days) * 0.7)]
    alone = run_parquet_backtest(tmp_path, base)
    yours = res.variants[1]
    assert yours.earlier.net_pnl + yours.later.net_pnl == pytest.approx(alone.total_pnl, abs=0.02)
    assert res.best_earlier is not None
    assert res.variants[res.best_earlier].earlier.net_pnl == max(v.earlier.net_pnl for v in res.variants)
    with pytest.raises(ValueError, match="at most 24"):
        compare_settings(tmp_path, CompareRequest(base=base, vary=[
            Variation(field="stop_loss_pct", values=list(range(10, 20))), Variation(field="exit_time", values=["12:00", "13:00", "14:00"]),
        ]))
    with pytest.raises(ValueError, match="breakout"):
        with_setting(base, "range_until", "10:00")
    with pytest.raises(ValueError):
        with_setting(base, "stop_loss_pct", -5)


def test_strategies_together_add_up_day_by_day(tmp_path: Path) -> None:
    days = _month(tmp_path)
    leg = [BacktestLegRule(option_type="CE", side="SELL")]
    sell = _request(breakout=None, entry_time="09:20", legs=leg)
    buy = _request(breakout=None, entry_time="09:20", legs=[leg[0].model_copy(update={"side": "BUY"})])
    res = run_together(
        tmp_path,
        TogetherRequest(from_date=days[0], to_date=days[-1],
                        strategies=[NamedRequest(name="a", request=sell), NamedRequest(name="b", request=buy)]),
    )
    assert res.combined.net_pnl == pytest.approx(0, abs=0.05) and res.combined.max_drawdown < 1
    assert res.likeness == [[1.0, -1.0], [-1.0, 1.0]] and len(res.equity_curve) == len(days)


# ---------------------------------------------------- paper trading on live prices


class LiveMarket:
    """Dhan's live prices, played from the same made-up day the backtest reads."""

    def __init__(self, spots: dict[str, float], spread: float = 0.0) -> None:
        self.spots, self.spread = spots, spread
        self.now = datetime.combine(DAY, datetime.min.time(), IST)
        self.down = False
        self.missing: set[float] = set()

    async def get_expiries(self, symbol: str, as_of: datetime | None = None, count: int = 8) -> list[ExpiryInfo]:
        return get_expiries(symbol, as_of, count)

    async def live_option_chain(self, symbol: str, expiry: date) -> MockChainData | None:
        if self.down:
            return None
        spot, s = self.spots[f"{self.now:%H:%M}"], self.spread
        rows = []
        for k in STRIKES:
            if k in self.missing:
                continue
            ce, pe = _price(spot, k, "CE"), _price(spot, k, "PE")
            rows.append(MockOptionRow(
                strike=k, ce_contract_id="", pe_contract_id="", ce_ltp=ce, ce_bid=ce - s, ce_ask=ce + s, ce_iv=14,
                ce_delta=0, ce_gamma=0, ce_theta=0, ce_vega=0, ce_oi=0, ce_oi_change=0, pe_ltp=pe, pe_bid=pe - s,
                pe_ask=pe + s, pe_iv=14, pe_delta=0, pe_gamma=0, pe_theta=0, pe_vega=0, pe_oi=0, pe_oi_change=0,
            ))
        return MockChainData(
            symbol=symbol, exchange="NSE_FNO", expiry=expiry, as_of=self.now, spot=spot, futures_price=spot,
            forward_price=spot, india_vix=14, atm_strike=24400, lot_size=LOT, strike_step=50,
            futures_contract_id="", rows=rows, day_open=24400,
        )


@pytest.fixture
async def sessions(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/s.db", poolclass=NullPool)
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(db, expire_on_commit=False)
    await db.dispose()


async def _paper(sessions: async_sessionmaker[AsyncSession], req: BacktestRunRequest) -> StrategyRuleModel:
    async with sessions() as session:
        rule = StrategyRuleModel(
            name="test", request_json=req.model_dump(mode="json"), paper=True, paper_since=datetime(2026, 11, 17, tzinfo=UTC)
        )
        session.add(rule)
        await session.commit()
        return rule


async def _play(
    sessions: async_sessionmaker[AsyncSession], market: LiveMarket, tmp_path: Path, day: date = DAY,
    first: str = "09:15", last: str = "15:32", told: list[str] | None = None, step: int = 1,
) -> None:
    minute = int(first[:2]) * 60 + int(first[3:])
    while minute <= int(last[:2]) * 60 + int(last[3:]):
        market.now = datetime(day.year, day.month, day.day, minute // 60, minute % 60, 5, tzinfo=IST)
        # A new runner every time: nothing may depend on the server's memory.
        await StrategyRunner(sessions, market, tmp_path, told.append if told is not None else None).tick(market.now)  # type: ignore[arg-type]
        minute += step


MOVES = RANGE | {"10:00": 24455.0, "10:30": 24379.0, "11:00": 24300.0, "13:00": 24250.0, "14:00": 24330.0}
STRATEGIES = {
    "breakout": _request(breakout=BreakoutRule(range_until="09:30", stop_at="OTHER_SIDE", max_trades=3)),
    "premium": _request(
        breakout=BreakoutRule(watch="PREMIUM", range_until="09:30", stop_at="OTHER_SIDE"),
        legs=[BacktestLegRule(option_type=o, side="SELL") for o in ("CE", "PE")],  # type: ignore[arg-type]
    ),
    "straddle": _request(
        breakout=None, entry_time="09:20", move_sl_to_cost=True, slippage_pct=0.5,
        legs=[
            BacktestLegRule(option_type=o, side="SELL", stop_loss_pct=20, reentry="COST", max_reentries=2)  # type: ignore[arg-type]
            for o in ("CE", "PE")
        ],
    ),
}


@pytest.mark.parametrize("name", STRATEGIES)
async def test_paper_trading_does_exactly_what_the_backtest_did(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path, name: str
) -> None:
    req, spots = STRATEGIES[name].model_copy(update={"include_charges": True}), _path(MOVES)
    write_parquet_partitions(tmp_path, _bars(DAY, spots))
    tested = run_parquet_backtest(tmp_path, req)
    assert tested.total_trades >= 1
    rule = await _paper(sessions, req)
    spots |= {"15:30": spots["15:29"], "15:31": spots["15:29"], "15:32": spots["15:29"]}
    await _play(sessions, LiveMarket(spots), tmp_path)
    async with sessions() as session:
        rows = (await session.scalars(select(StrategyRuleTradeModel).order_by(StrategyRuleTradeModel.opened_at))).all()
        assert [r.record_json for r in rows] == [t.model_dump(mode="json") for t in tested.trades]
        rule = await session.get_one(StrategyRuleModel, rule.id)
        check = await compare_with_test(session, rule, tmp_path, DAY)
        assert check.paper_total == check.tested_total and len(check.days) == 1


async def test_live_fills_pay_the_spread_and_messages_are_sent(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    told: list[str] = []
    await _paper(sessions, _request(breakout=None, entry_time="09:20", legs=[BacktestLegRule(option_type="CE", side="BUY")]))
    await _play(sessions, LiveMarket(_path({}), spread=1.0), tmp_path, last="15:16", told=told)
    async with sessions() as session:
        [row] = (await session.scalars(select(StrategyRuleTradeModel))).all()
    assert row.record_json["gross_pnl"] == -2 * LOT
    assert told[0] == "Paper trade, test: Bought 1 lot of 24400 CE at 101.00" and "after charges" in told[1]


async def test_missing_prices_are_reported_once_and_never_guessed(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    await _paper(sessions, _request(
        breakout=None, entry_time="09:20", legs=[BacktestLegRule(option_type="CE", side="SELL", stop_loss_pct=20)]
    ))
    market = LiveMarket(_path({"10:00": 24500.0, "10:30": 24400.0, "11:00": 24500.0}))
    await _play(sessions, market, tmp_path, last="09:50")
    market.missing = {24400.0}
    await _play(sessions, market, tmp_path, first="09:51", last="10:10")  # the stop is hit, unseen
    market.missing, market.down = set(), True
    await _play(sessions, market, tmp_path, first="10:11", last="10:35")
    market.down = False
    await _play(sessions, market, tmp_path, first="10:36", last="11:05")
    async with sessions() as session:
        [row] = (await session.scalars(select(StrategyRuleTradeModel))).all()
        log = (await session.scalars(select(StrategyRuleLogModel).where(StrategyRuleLogModel.kind == "PROBLEM"))).all()
    assert row.record_json["exit_time"] == "11:00"
    assert sorted(r.message.split(",")[0] for r in log) == ["No live price for 24400 CE", "No live prices from Dhan"]


async def test_a_failed_step_shows_up_in_the_strategys_notes(
    sessions: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    await _paper(sessions, _request())
    market = LiveMarket(_path({}))

    async def no_expiries(*_: Any, **__: Any) -> list[ExpiryInfo]:
        return []

    monkeypatch.setattr(market, "get_expiries", no_expiries)
    await _play(sessions, market, tmp_path, last="09:20", told=told)
    assert told == ["Paper trade, test: Dhan lists no current expiry for NIFTY"]
    async with sessions() as session:
        assert len((await session.scalars(select(StrategyRuleLogModel))).all()) == 1


async def test_late_starts_pauses_and_nights_off(sessions: async_sessionmaker[AsyncSession], tmp_path: Path) -> None:
    req = _request(breakout=None, entry_time="09:20", legs=[BacktestLegRule(option_type="CE", side="SELL")])
    rule = await _paper(sessions, req)
    market = LiveMarket(_path({}))
    await _play(sessions, market, tmp_path, first="11:00", last="11:03")
    async with sessions() as session:
        [note] = (await session.scalars(select(StrategyRuleLogModel))).all()
        assert note.kind == "SKIPPED" and "entry time had passed" in note.message
    # The next day it trades, is paused at noon, and still leaves on time.
    await _play(sessions, market, tmp_path, day=DAY + timedelta(days=1), last="12:00")
    async with sessions() as session:
        row = await session.get_one(StrategyRuleModel, rule.id)
        assert row.state_json is not None and row.state_json["today"] == "In a trade"
        row.paper = False
        await session.commit()
    await _play(sessions, market, tmp_path, day=DAY + timedelta(days=1), first="12:01", last="15:20")
    await _play(sessions, market, tmp_path, day=DAY + timedelta(days=2), last="09:30")
    async with sessions() as session:
        [trade] = (await session.scalars(select(StrategyRuleTradeModel))).all()
        assert trade.record_json["exit_time"] == "15:15"


async def test_two_servers_do_not_trade_twice(sessions: async_sessionmaker[AsyncSession], tmp_path: Path) -> None:
    import asyncio

    await _paper(sessions, _request(breakout=None, entry_time="09:20", exit_time="09:25", legs=[BacktestLegRule(option_type="CE", side="SELL")]))
    market = LiveMarket(_path({}))
    for minute in range(18, 28):
        market.now = datetime(2026, 11, 18, 9, minute, 5, tzinfo=IST)
        await asyncio.gather(*(StrategyRunner(sessions, market, tmp_path).tick(market.now) for _ in range(2)))  # type: ignore[arg-type]
    async with sessions() as session:
        assert len((await session.scalars(select(StrategyRuleTradeModel))).all()) == 1
        assert len((await session.scalars(select(StrategyRuleLogModel).where(StrategyRuleLogModel.kind == "ENTERED"))).all()) == 1


@pytest.fixture
def client(sessions: async_sessionmaker[AsyncSession]) -> Iterator[TestClient]:
    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as s:
            yield s

    app.dependency_overrides[get_db_session] = session
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_strategies_can_be_saved_started_stopped_and_deleted(client: TestClient) -> None:
    url = "/api/v1/strategy-rules"
    body = {"name": " Morning breakout ", "request": _request().model_dump(mode="json"), "paper": True}
    made = client.post(url, json=body)
    assert made.status_code == 201 and made.json()["name"] == "Morning breakout" and made.json()["paper"]
    assert made.json()["today"] == "Starts at the next market open"
    rule_id = made.json()["id"]
    assert client.patch(f"{url}/{rule_id}", json={"paper": False}).json()["today"] == "Not paper trading"
    assert client.get(url).json()[0]["request"]["breakout"]["range_until"] == "09:30"
    assert client.get(f"{url}/{rule_id}/check").json()["days"] == []
    body["request"]["breakout"]["range_until"] = "09:00"  # type: ignore[index]
    assert client.post(url, json=body).status_code == 400
    assert client.delete(f"{url}/{rule_id}").status_code == 204 and client.get(url).json() == []


def test_nothing_here_can_reach_the_order_code() -> None:
    import app.services.live_strategies as live

    source = Path(live.__file__).read_text()
    assert "dhan_broker" not in source and "execute_orders" not in source and "place_order" not in source


def test_a_backtest_also_shows_worse_fills(tmp_path: Path) -> None:
    write_parquet_partitions(tmp_path, _bars(DAY, _path(MOVES)))
    req = STRATEGIES["breakout"]
    res = strategy_lab.test_strategy(tmp_path, req)
    assert res.worse_fills_pnl == run_parquet_backtest(tmp_path, req.model_copy(update={"slippage_pct": 1.0})).total_pnl
    assert res.worse_fills_pnl < res.total_pnl


def test_running_many_gives_the_same_answers_as_one_by_one(tmp_path: Path) -> None:
    write_parquet_partitions(tmp_path, _bars(DAY, _path(MOVES)))
    reqs = list(STRATEGIES.values())
    assert run_many(tmp_path, reqs) == [run_parquet_backtest(tmp_path, r) for r in reqs]
