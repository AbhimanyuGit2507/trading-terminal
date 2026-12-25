"""The condor rule, its closing-price test, NSE file parsing and the paper-trading engine."""

from __future__ import annotations

import io
import math
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.calendar import IST, ExpiryInfo, is_trading_day
from app.db.base import Base
from app.db.models import PaperLogModel, PaperRuleModel, PaperTradeModel
from app.quant.black76 import greeks_black76_scalar
from app.quant.mock_chain import MockChainData, MockOptionRow
from app.schemas.domain import CondorRule
from app.services import paper_engine
from app.services.condor import (
    MissingData,
    NoTrade,
    edge_history,
    plan_condor,
    read_market,
    realised_vol,
    run_condor_test,
)
from app.services.eod_history import (
    EodDay,
    EodOption,
    EodSyncStatus,
    load_eod_days,
    load_index_closes,
    parse_fo_file,
    save_eod_days,
    sync_eod_history,
)
from app.services.paper_engine import PaperEngine

EXPIRIES = [date(2026, 11, 3), date(2026, 11, 9), date(2026, 11, 17), date(2026, 11, 23), date(2026, 12, 1)]


def _price(spot: float, strike: float, opt: str, vol: float, days: int) -> float:
    t = days / 252
    return max(0.05, round(greeks_black76_scalar(spot, strike, t, vol, opt, r=0.0).price, 2))  # type: ignore[arg-type]


def _days(start: date, end: date) -> list[date]:
    out = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return [d for d in out if is_trading_day(d)]


def _store(tmp_path: Path, spots: dict[date, float] | None = None, vol: float = 0.15) -> Path:
    """NIFTY near 25,000 moving about 6% a year, with options priced at `vol`."""
    days = _days(date(2026, 9, 21), date(2026, 12, 1))
    stored: list[EodDay] = []
    for i, day in enumerate(days):
        spot = (spots or {}).get(day, 25000.0 + (50 if i % 2 else -50))
        options = []
        for expiry in EXPIRIES:
            left = sum(1 for d in days if day < d <= expiry)
            if day <= expiry and (expiry - day).days <= 14:
                for k in range(23000, 27050, 50):
                    for opt in ("CE", "PE"):
                        px = _price(spot, k, opt, vol, left) if left else max(0.05, spot - k)
                        options.append(EodOption(expiry, float(k), opt, px, px, 100, 100))
        if not options:
            options = [EodOption(EXPIRIES[0], 25000.0, "CE", 1.0, 1.0, 1, 1)]
        stored.append(EodDay(day, spot, 14.0, options))
    save_eod_days(tmp_path, stored)
    return tmp_path


# ------------------------------------------------------------------- NSE's files


def test_both_nse_layouts_give_the_same_rows() -> None:
    old = (
        "INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,CONTRACTS,"
        "VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,\n"
        "OPTIDX,NIFTY,11-Jul-2024,24500,CE,1,1,1,55.5,56,10,0,650,0,08-JUL-2024,\n"
        "OPTIDX,BANKNIFTY,11-Jul-2024,24500,CE,1,1,1,9,9,10,0,650,0,08-JUL-2024,\n"
        "OPTIDX,NIFTY,11-Jul-2024,30000,CE,1,1,1,9,9,10,0,650,0,08-JUL-2024,\n"
        "OPTIDX,NIFTY,11-Jul-2024,24600,CE,1,1,1,9,9,0,0,0,0,08-JUL-2024,\n"
    )
    new = (
        "TradDt,FinInstrmTp,TckrSymb,XpryDt,StrkPric,OptnTp,ClsPric,SttlmPric,OpnIntrst,TtlTradgVol\n"
        "2024-07-08,IDO,NIFTY,2024-07-11,24500.00,CE,55.50,56.00,650,10\n"
        "2024-07-08,IDO,NIFTYNXT50,2024-07-11,24500.00,CE,9,9,650,10\n"
        "2024-07-08,IDF,NIFTY,2024-07-25,,,9,9,650,10\n"
    )
    day = date(2024, 7, 8)
    expected = [EodOption(date(2024, 7, 11), 24500.0, "CE", 55.5, 56.0, 10, 650)]
    assert parse_fo_file(old.splitlines(), day, 24300.0) == expected
    assert parse_fo_file(new.splitlines(), day, 24300.0) == expected


async def test_download_saves_trading_days_and_does_not_ask_twice(tmp_path: Path) -> None:
    asked: list[str] = []
    closed = {date(2024, 8, 3), date(2024, 8, 4), date(2024, 8, 6)}

    def nse(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[1]
        asked.append(name)
        if name.startswith("ind_close_all_"):
            day = datetime.strptime(name[14:22], "%d%m%Y").date()
            if day in closed:
                return httpx.Response(404)
            return httpx.Response(
                200,
                text="Index Name,Closing Index Value\nNifty 50,24300\nIndia VIX,13.5\n",
            )
        body = io.BytesIO()
        with zipfile.ZipFile(body, "w") as zf:
            zf.writestr(
                "f.csv",
                "TradDt,FinInstrmTp,TckrSymb,XpryDt,StrkPric,OptnTp,ClsPric,SttlmPric,OpnIntrst,TtlTradgVol\n"
                "x,IDO,NIFTY,2024-08-29,24300,CE,100,100,10,10\n"
                "x,OPT,NIFTY,2024-08-29,24300,CE,100,100,10,10\n",
            )
        return httpx.Response(200, content=body.getvalue())

    status = EodSyncStatus()
    async with httpx.AsyncClient(transport=httpx.MockTransport(nse)) as client:
        saved = await sync_eod_history(
            tmp_path, date(2024, 8, 1), date(2024, 8, 9), client=client, status=status
        )
        assert saved == status.saved_days == 6
        asked.clear()
        assert await sync_eod_history(tmp_path, date(2024, 8, 1), date(2024, 8, 9), client=client) == 0
        assert asked == []
    assert load_index_closes(tmp_path)[0] == (date(2024, 8, 1), 24300.0, 13.5)
    assert len(load_eod_days(tmp_path, date(2024, 8, 1), date(2024, 8, 9))) == 6


# --------------------------------------------------------------------- the rule


def test_expected_move_and_vol_are_read_from_option_prices() -> None:
    prices = {
        (float(k), o): _price(25000, k, o, 0.15, 3) for k in range(24000, 26050, 50) for o in ("CE", "PE")
    }
    view = read_market(prices, 25000, 3)
    assert view.implied_vol == pytest.approx(15.0, abs=0.1)
    assert view.points == pytest.approx(25000 * 0.15 * math.sqrt(3 / 252), rel=0.01)  # 409 points
    plan = plan_condor(CondorRule(), prices, view, recent_vol=10.0, vix=14.0)
    strikes = {(o, s): k for o, s, k in plan.legs}
    # 1.5 x 409 = 614 away, rounded outwards, hedges 200 further.
    assert strikes[("CE", "SELL")] == 25650 and strikes[("PE", "SELL")] == 24350
    assert strikes[("CE", "BUY")] == 25850 and strikes[("PE", "BUY")] == 24150


def test_rule_says_why_it_will_not_trade() -> None:
    prices = {
        (float(k), o): _price(25000, k, o, 0.10, 3) for k in range(24000, 26050, 50) for o in ("CE", "PE")
    }
    view = read_market(prices, 25000, 3)
    with pytest.raises(NoTrade, match="too cheap"):
        plan_condor(CondorRule(), prices, view, recent_vol=12.0, vix=14.0)
    with pytest.raises(NoTrade, match="above the limit"):
        plan_condor(CondorRule(max_vix=12.0), prices, view, recent_vol=5.0, vix=14.0)
    with pytest.raises(MissingData, match="not available"):
        plan_condor(CondorRule(max_vix=12.0), prices, view, recent_vol=5.0, vix=None)
    with pytest.raises(MissingData, match="had no trades"):
        plan_condor(CondorRule(wing_points=1000), prices, view, recent_vol=5.0, vix=14.0)


def test_realised_vol_needs_enough_days() -> None:
    assert realised_vol([100.0] * 20) is None
    closes = [100.0 * math.exp(0.01 * (i % 2)) for i in range(21)]
    assert realised_vol(closes) == pytest.approx(0.01 * math.sqrt(20 / 19 * 252) * 100, rel=1e-6)


# --------------------------------------------------------------------- the test


def test_quiet_weeks_keep_the_credit(tmp_path: Path) -> None:
    result = run_condor_test(_store(tmp_path), CondorRule())
    assert [t.expiry for t in result.trades] == EXPIRIES
    for t in result.trades:
        assert t.exit_reason == "Held to expiry" and t.exit_date == t.expiry
        assert all(leg.exit_price == 0 for leg in t.legs)
        assert t.gross_pnl == pytest.approx(t.credit * 65, abs=0.01)
        assert 0 < t.charges and t.net_pnl == pytest.approx(t.gross_pnl - t.charges, abs=0.01)
    assert result.overall.wins == 5
    assert result.worse_fills.net_pnl < result.overall.net_pnl
    # 4 x 4 x 3 settings, with and without the filter.
    assert len(result.variants) == 96
    same = next(
        v
        for v in result.variants
        if (v.days_before_expiry, v.strike_distance, v.wing_points, v.filtered) == (3, 1.5, 200, True)
    )
    assert same.earlier_pnl + same.last_year_pnl == pytest.approx(result.overall.net_pnl, abs=0.05)


def test_crash_at_expiry_costs_the_whole_hedged_width(tmp_path: Path) -> None:
    result = run_condor_test(_store(tmp_path, {date(2026, 11, 17): 23500.0}), CondorRule())
    trade = next(t for t in result.trades if t.expiry == date(2026, 11, 17))
    assert trade.gross_pnl == pytest.approx(-trade.max_risk, abs=0.01)
    assert trade.max_risk == pytest.approx((200 - trade.credit) * 65, abs=0.01)


def test_stop_closes_at_that_days_prices_not_at_the_stop(tmp_path: Path) -> None:
    # The index drops two days before the 17 Nov expiry and stays there.
    spots = {date(2026, 11, 13): 24350.0, date(2026, 11, 16): 24350.0, date(2026, 11, 17): 24350.0}
    rule = CondorRule(min_iv_edge=None)
    result = run_condor_test(_store(tmp_path, spots), rule)
    trade = next(t for t in result.trades if t.expiry == date(2026, 11, 17))
    assert trade.exit_reason == "Stop loss" and trade.exit_date == date(2026, 11, 13)
    assert trade.gross_pnl < -2 * trade.credit * 65  # it jumped past the stop


def test_filter_skips_weeks_when_options_are_cheap(tmp_path: Path) -> None:
    result = run_condor_test(_store(tmp_path, vol=0.05), CondorRule())
    assert result.trades == [] and result.skipped == {"Options too cheap to sell": 5}
    assert result.without_filter.trades == 5


def test_edge_history_uses_an_expiry_with_time_left(tmp_path: Path) -> None:
    rows = edge_history(_store(tmp_path))
    assert rows and all(row[1] > row[0] for row in rows)
    assert all(row[2].implied_vol == pytest.approx(15.0, abs=0.3) for row in rows)
    before_expiry = next(row for row in rows if row[0] == date(2026, 11, 16))
    assert before_expiry[1] == date(2026, 11, 23)  # one day before 17 Nov it looks at the next


# ---------------------------------------------------------------- paper trading


class FakeFeed:
    """Stands in for Dhan's live prices."""

    def __init__(self) -> None:
        self.spot = 25000.0
        self.vol = 0.15
        self.live = True

    async def get_expiries(self, symbol: str, as_of: datetime, count: int) -> list[ExpiryInfo]:
        return [
            ExpiryInfo(e, "", True, False, (e - as_of.date()).days, 65)
            for e in EXPIRIES
            if e >= as_of.date()
        ][:count]

    def live_vix(self) -> float | None:
        return 14.0 if self.live else None

    async def live_option_chain(self, symbol: str, expiry: date) -> MockChainData | None:
        if not self.live:
            return None
        rows = []
        for k in range(23500, 26550, 50):
            ce, pe = (_price(self.spot, k, o, self.vol, 3) for o in ("CE", "PE"))
            greeks = {f"{o}_{g}": 0.0 for o in ("ce", "pe") for g in ("iv", "delta", "gamma", "theta", "vega")}
            rows.append(
                MockOptionRow(
                    strike=float(k), ce_contract_id="", pe_contract_id="",
                    ce_ltp=ce, ce_bid=ce - 0.05, ce_ask=ce + 0.05,
                    pe_ltp=pe, pe_bid=pe - 0.05, pe_ask=pe + 0.05,
                    ce_oi=1, ce_oi_change=0, pe_oi=1, pe_oi_change=0, **greeks,
                )
            )
        return MockChainData(
            "NIFTY", "NSE_FNO", expiry, datetime.now(IST), self.spot, self.spot, self.spot, 14.0,
            self.spot, 65, 50, "", rows,
        )


async def _engine(tmp_path: Path, rule: CondorRule | None = None):
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/paper.db")
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(db, expire_on_commit=False)
    async with sessions() as session:
        session.add(
            PaperRuleModel(name="Condor", rule_json=(rule or CondorRule()).model_dump(mode="json"))
        )
        await session.commit()
    feed = FakeFeed()
    return PaperEngine(sessions, feed, tmp_path), feed, sessions  # type: ignore[arg-type]


def _at(day: date, hour: int, minute: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def _history_until(tmp_path: Path, last: date) -> None:
    """Keep only what NSE would have published by the evening of `last`."""
    days = load_eod_days(tmp_path, date(2026, 1, 1), last)
    for f in tmp_path.rglob("data.parquet"):
        f.unlink()
    save_eod_days(tmp_path, days)


async def _all(sessions, model):
    async with sessions() as session:
        return (await session.scalars(select(model))).all()


async def test_paper_trade_from_entry_to_official_settlement(tmp_path: Path) -> None:
    store = _store(tmp_path)
    full = load_eod_days(store, date(2026, 1, 1), date(2026, 12, 31))
    _history_until(store, date(2026, 11, 11))
    engine, feed, sessions = await _engine(tmp_path)
    entry_day = date(2026, 11, 12)  # three trading days before Tuesday 17 November

    await engine.tick(_at(entry_day, 15, 10))
    assert await _all(sessions, PaperTradeModel) == []  # too early
    await engine.tick(_at(entry_day, 15, 20))
    await engine.tick(_at(entry_day, 15, 21))  # the next minute must not open a second one
    (trade,) = await _all(sessions, PaperTradeModel)
    assert trade.expiry == date(2026, 11, 17) and trade.quantity == 65
    sold = {leg["option_type"]: leg for leg in trade.legs_json if leg["side"] == "SELL"}
    assert sold["CE"]["strike"] == 25650
    # Sold at the bid, not at the last price.
    assert sold["CE"]["entry_price"] == pytest.approx(_price(25000, 25650, "CE", 0.15, 3) - 0.05)

    await engine.tick(_at(date(2026, 11, 16), 11, 0))
    (trade,) = await _all(sessions, PaperTradeModel)
    assert trade.open_pnl is not None and trade.status == "OPEN"

    # After the close it waits for NSE's official closing price, however long that takes.
    await engine.tick(_at(date(2026, 11, 17), 15, 40))
    assert (await _all(sessions, PaperTradeModel))[0].status == "OPEN"
    save_eod_days(store, [d for d in full if d.day <= date(2026, 11, 17)])
    # A new engine, as after a restart.
    await PaperEngine(sessions, feed, tmp_path).tick(_at(date(2026, 11, 17), 19, 0))  # type: ignore[arg-type]
    (trade,) = await _all(sessions, PaperTradeModel)
    assert trade.status == "CLOSED" and trade.exit_reason == "Held to expiry"
    assert float(trade.net_pnl) == pytest.approx(
        float(trade.credit) * 65 - float(trade.charges), abs=0.01
    )
    assert [row.kind for row in await _all(sessions, PaperLogModel)] == ["ENTERED", "EXITED"]


async def test_paper_trade_stops_out_near_the_close_only(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _history_until(store, date(2026, 11, 11))
    engine, feed, sessions = await _engine(tmp_path)
    await engine.tick(_at(date(2026, 11, 12), 15, 22))
    feed.spot = 24300.0
    await engine.tick(_at(date(2026, 11, 13), 11, 0))
    assert (await _all(sessions, PaperTradeModel))[0].status == "OPEN"
    await engine.tick(_at(date(2026, 11, 13), 15, 20))
    (trade,) = await _all(sessions, PaperTradeModel)
    assert trade.exit_reason == "Stop loss" and float(trade.net_pnl) < 0


async def test_paper_engine_will_not_guess(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _history_until(store, date(2026, 11, 11))
    engine, feed, sessions = await _engine(tmp_path)
    day = date(2026, 11, 12)
    feed.live = False
    await engine.tick(_at(day, 15, 20))
    await engine.tick(_at(day, 15, 21))
    assert await _all(sessions, PaperTradeModel) == []
    (note,) = await _all(sessions, PaperLogModel)  # the same problem is noted once
    assert note.kind == "PROBLEM" and "no live prices" in note.message
    feed.live = True  # prices came back before the close
    await engine.tick(_at(day, 15, 25))
    assert len(await _all(sessions, PaperTradeModel)) == 1


async def test_paper_engine_needs_current_nse_history(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _history_until(store, date(2026, 11, 5))
    engine, _, sessions = await _engine(tmp_path)
    await engine.tick(_at(date(2026, 11, 12), 15, 20))
    assert await _all(sessions, PaperTradeModel) == []
    assert "for 11 Nov are not stored" in (await _all(sessions, PaperLogModel))[0].message


async def test_paper_skip_is_final_for_the_day(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _history_until(store, date(2026, 11, 11))
    engine, feed, sessions = await _engine(tmp_path)
    feed.vol = 0.04
    await engine.tick(_at(date(2026, 11, 12), 15, 20))
    feed.vol = 0.15
    await engine.tick(_at(date(2026, 11, 12), 15, 25))
    assert await _all(sessions, PaperTradeModel) == []
    assert "too cheap" in (await _all(sessions, PaperLogModel))[0].message


async def test_two_servers_open_one_trade(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _history_until(store, date(2026, 11, 11))
    engine, _, sessions = await _engine(tmp_path)
    async with sessions() as session:
        rule = (await session.scalars(select(PaperRuleModel))).one()
        session.add(
            PaperTradeModel(
                rule_id=rule.id, expiry=date(2026, 11, 17), quantity=65, credit=10, edge=1,
                legs_json=[], spot_entry=25000, opened_at=datetime.now(UTC), status="CLOSED",
            )
        )
        await session.commit()
    await engine.tick(_at(date(2026, 11, 12), 15, 20))
    assert len(await _all(sessions, PaperTradeModel)) == 1


def test_paper_engine_has_no_route_to_the_broker() -> None:
    source = Path(paper_engine.__file__).read_text()
    for word in ("dhan_broker", "ExecutionProvider", "execute_orders", "LiveOrder"):
        assert word not in source
