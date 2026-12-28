"""Stocks beside the indices: their contracts, their own rules, and NSE's daily figures."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.v1.stocks import _day
from app.core import calendar, stocks
from app.core.calendar import IST, contract_close, get_expiries
from app.main import app
from app.providers.dhan_ws import DhanLiveMarketProvider
from app.schemas.domain import BacktestLegRule, BacktestRunRequest
from app.services.backtest_engine import run_parquet_backtest
from app.services.dhan_auth import DhanTokenManager
from app.services.dhan_scrip_master import DhanScripMaster
from app.services.dhan_stock_day import fetch_closes_before, fetch_from_dhan
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions
from app.services.stock_days import (
    StockData,
    StockDay,
    parse_ban_list,
    parse_contracts,
    parse_freeze_limits,
    parse_position_limits,
    parse_volatility,
    save_days,
    summarise,
)
from app.services.stock_rules import why_refused

DEC, JAN = date(2026, 12, 29), date(2027, 1, 25)
HEAD = (
    "SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_EXPIRY_CODE,SEM_TRADING_SYMBOL,"
    "SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_OPTION_TYPE,SEM_TICK_SIZE,"
    "SEM_EXPIRY_FLAG,SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME"
)


@pytest.fixture(autouse=True)
def _own_stock_table() -> Iterator[None]:
    """The table is shared by the whole app: put it back afterwards."""
    kept, banned, current = stocks.to_saved(), stocks.ban_list(), stocks._current
    listed = calendar._LISTED, calendar._LISTED_ON
    stocks._current = False
    yield
    calendar._LISTED, calendar._LISTED_ON = listed
    stocks._STOCKS.clear()
    stocks._current = False  # or it would take the saved stocks for ones that have left
    stocks.restore_saved(kept)
    stocks.set_ban_list(*banned)
    stocks._current = current


def _option(number: int, symbol: str, month: str, day: date, strike: float, kind: str, lot: int, tick: int, exchange: str = "NSE") -> str:
    return (
        f"{exchange},D,{number},OPTSTK,0,{symbol}-{month}-{strike:g}-{kind},{lot}.0,{symbol} {strike:g} {kind},"
        f"{day} 14:30:00,{strike:.5f},{kind},{tick}.0000,M,OP,,"
    )


def _list() -> str:
    lines = [
        HEAD,
        "NSE,E,1660,EQUITY,0,ITC,1.0,ITC,,,,5.0000,NA,ES,EQ,ITC LTD",
        "NSE,E,2031,EQUITY,0,M&M,1.0,Mahindra & Mahindra,,,,5.0000,NA,ES,EQ,MAHINDRA & MAHINDRA LTD",
        f"NSE,D,700,FUTSTK,0,ITC-Dec2026-FUT,1725.0,ITC DEC FUT,{DEC} 14:30:00,-0.01000,XX,10.0000,M,FUT,,",
        f"NSE,D,701,FUTSTK,0,ITC-Jan2027-FUT,1975.0,ITC JAN FUT,{JAN} 14:30:00,-0.01000,XX,10.0000,M,FUT,,",
        _option(900, "ITC", "Dec2026", DEC, 295, "CE", 1500, 5, exchange="BSE"),
        _option(901, "GONE", "Dec2026", DEC, 100, "CE", 10, 5),  # no share of that name is listed
    ]
    number = 1000
    for day, month, lot in ((DEC, "Dec2026", 1725), (JAN, "Jan2027", 1975)):
        for strike in (290, 292.5, 295, 297.5, 300, 310):
            for kind in ("CE", "PE"):
                lines.append(_option(number, "ITC", month, day, strike, kind, lot, 5))
                number += 1
    lines += [_option(2000, "M&M", "Dec2026", DEC, 3450, "CE", 200, 5)]
    return "\n".join(lines) + "\n"


def _loaded(tmp_path: Path, fewest: int = 2) -> DhanScripMaster:
    master = DhanScripMaster(tmp_path / "list.csv")
    master.cache_path.write_text(_list())
    master.fewest_stocks = fewest
    master._load_from_file_sync()
    return master


# ---------------------------------------------------------------- contracts


def test_dhans_list_gives_each_stock_its_lots_strikes_and_numbers(tmp_path: Path) -> None:
    master = _loaded(tmp_path)
    assert [s.symbol for s in stocks.listed_stocks()] == ["ITC", "M&M"]  # stocks that left are not offered
    itc = stocks.find_stock("ITC")
    assert itc is not None
    assert (itc.lot_for(DEC), itc.lot_for(JAN), itc.tick_size, itc.future_tick) == (1725, 1975, 0.05, 0.1)
    assert itc.strike_step == 2.5
    assert master.strikes("ITC", DEC) == [290, 292.5, 295, 297.5, 300, 310]
    contract = f"NSE_FNO:ITC:{DEC}:297.5:PE"
    segment, number = master.to_dhan(contract) or ("", "")
    assert (segment, number) == ("NSE_FNO", "1007")
    assert master.to_contract("NSE_FNO", number) == contract
    assert master.to_dhan(f"NSE_FNO:ITC:{DEC}:FUT") == ("NSE_FNO", "700")
    assert master.to_dhan("NSE_EQ:M&M:SPOT") == ("NSE_EQ", "2031")
    assert master.to_dhan(f"NSE_FNO:ITC:{DEC}:296:PE") is None


def test_a_cut_off_list_does_not_replace_the_stocks_that_are_known(tmp_path: Path) -> None:
    master = _loaded(tmp_path, fewest=100)
    assert len(stocks.listed_stocks()) > 150
    assert master.strikes("ITC", DEC) == []


def test_a_stock_keeps_the_lots_of_earlier_expiries_and_an_unknown_one_is_no_error(tmp_path: Path) -> None:
    stocks.add_lots({"ITC": {date(2025, 6, 26): 1600}})
    _loaded(tmp_path)
    itc = stocks.find_stock("ITC")
    assert itc is not None and itc.lot_for(date(2025, 6, 26)) == 1600
    assert stocks.find_stock("NOSUCH") is None


def test_a_stock_has_three_monthly_expiries_and_trades_to_the_end_of_its_last_day() -> None:
    for count in (3, 8, 20):
        found = get_expiries("RELIANCE", datetime(2026, 12, 14, 10, 0, tzinfo=IST), count=count)
        assert len(found) == 3 and all(e.is_monthly for e in found)
    assert contract_close(DEC, DEC, "RELIANCE") == time(15, 45)
    assert contract_close(DEC, DEC, "NIFTY") == time(15, 30)


# ---------------------------------------------------------------- what is refused


def test_banned_stocks_and_the_expiry_day() -> None:
    morning = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
    option, future, later = f"NSE_FNO:ITC:{DEC}:300:CE", f"NSE_FNO:ITC:{DEC}:FUT", f"NSE_FNO:ITC:{JAN}:300:CE"
    assert "expires today" in (why_refused([(option, "INTRADAY")], morning) or "")
    assert "only intraday" in (why_refused([(future, "MARGIN")], morning) or "")
    assert why_refused([(future, "INTRADAY"), (later, "MARGIN")], morning) is None
    assert why_refused([(f"NSE_FNO:NIFTY:{DEC}:26000:CE", "MARGIN")], morning) is None
    stocks.set_ban_list(DEC, ["ITC"])
    assert "ban list" in (why_refused([(later, "MARGIN")], morning) or "")
    assert why_refused([(later, "MARGIN")], morning + timedelta(days=1)) is None  # an old list says nothing


# ---------------------------------------------------------------- live prices


def _provider(tmp_path: Path, client: httpx.AsyncClient) -> DhanLiveMarketProvider:
    tokens = DhanTokenManager()
    tokens.client_id, tokens.access_token = "1000000001", "test-token"
    tokens.expires_at = datetime.now(UTC) + timedelta(hours=12)
    return DhanLiveMarketProvider(token_manager=tokens, scrip_master=_loaded(tmp_path), http_client=client)


async def test_the_chain_is_asked_with_the_segment_that_dhan_accepts(tmp_path: Path) -> None:
    asked: list[str] = []

    def dhan(request: httpx.Request) -> httpx.Response:
        import json

        segment = json.loads(request.content)["UnderlyingSeg"]
        asked.append(segment)
        return httpx.Response(200, json={"data": {"oc": {"300": {}} if segment == "NSE_FNO" else {}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(dhan)) as client:
        provider = _provider(tmp_path, client)
        for symbol in ("ITC", "ITC", "NIFTY"):
            await provider._ask_for_chain(symbol, 1660, DEC, {})
    assert asked == ["NSE_EQ", "NSE_FNO", "NSE_FNO", "IDX_I"]


async def test_two_open_screens_do_not_take_the_live_feed_from_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [100.0]
    monkeypatch.setattr("app.providers.dhan_ws.time.monotonic", lambda: now[0])
    async with httpx.AsyncClient() as client:
        provider = _provider(tmp_path, client)
        provider.keep_streaming({f"NSE_FNO:M&M:{DEC}:3450:CE"})
        itc, nifty = f"NSE_FNO:ITC:{DEC}:FUT", f"NSE_FNO:NIFTY:{DEC}:26000:CE"
        provider._update_desired_subscriptions("ITC", DEC, [300.0], [])
        provider._update_desired_subscriptions("NIFTY", DEC, [26000.0], [])
        assert {itc, nifty} <= provider._desired_contracts
        now[0] += 30.0  # the ITC screen was closed
        provider._update_desired_subscriptions("NIFTY", DEC, [26000.0], [])
        assert itc not in provider._desired_contracts
        assert {nifty, f"NSE_FNO:M&M:{DEC}:3450:CE"} <= provider._desired_contracts


# ---------------------------------------------------------------- NSE's files


def test_nses_small_files() -> None:
    assert parse_ban_list("Securities in Ban For Trade Date 28-DEC-2026:\n1,KAYNES\n2,SAIL\n") == (
        date(2026, 12, 28), ["KAYNES", "SAIL"],
    )
    assert parse_ban_list("Securities in Ban For Trade Date 28-DEC-2026:\nNIL\n")[1] == []
    with pytest.raises(ValueError):
        parse_ban_list("<html>busy</html>")
    assert parse_freeze_limits("S.No.,SYMBOL    ,VOL_FRZ_QTY\n1    ,ITC       ,86250   \n") == {"ITC": 86250}
    assert parse_position_limits(
        "Date, ISIN, Scrip Name, NSE Symbol, MWPL, Open Interest, Future Equivalent Open Interest, Limit for Next Day\n"
        "24-DEC-2026,X,ITC LTD,ITC,1000,900,250,750\n"
    ) == {"ITC": 25.0}
    assert parse_volatility("head\n24-Dec-26,ITC,297,295, 0.1, 0.1, 0.1, 0.2138,1,1\n") == {"ITC": (295.0, 21.38)}


NSE_HEAD = (
    "FinInstrmTp,TckrSymb,XpryDt,StrkPric,OptnTp,ClsPric,PrvsClsgPric,UndrlygPric,OpnIntrst,ChngInOpnIntrst,"
    "TtlTradgVol,NewBrdLotQty"
)


def test_a_day_is_summed_up_from_contracts_that_traded() -> None:
    contracts = parse_contracts([
        NSE_HEAD,
        f"STF,ITC,{JAN},,,302,300,300,5000,1000,10,1975",
        f"STO,ITC,{JAN},300,CE,9.5,9,300,2000,100,40,1975",
        f"STO,ITC,{JAN},300,PE,8.0,9,300,1000,-50,30,1975",
        f"STO,ITC,{JAN},310,CE,99.0,99,300,500,0,0,1975",  # an old price, repeated by NSE
        f"IDO,NIFTY,{JAN},26000,CE,1,1,26000,1,1,1,65",
    ])
    assert len(contracts) == 4
    (day,) = summarise(date(2026, 12, 24), contracts, {"ITC": (297.0, 21.4)}, {"ITC": 25.0})
    assert (day.spot, day.prev_close, day.atm_strike, day.straddle) == (300.0, 297.0, 300.0, 17.5)
    assert (day.call_oi, day.put_oi, day.option_lots, day.traded_strikes) == (2500, 1000, 70, 2)
    assert day.atm_iv is not None and 15 < day.atm_iv < 40
    shown = _day(day)
    assert (shown.change_pct, shown.build_up, shown.future_oi_change_pct, shown.pcr) == (1.01, "LONG_BUILDUP", 25.0, 0.4)


@pytest.mark.parametrize(
    ("share", "before", "future", "share_shown", "future_shown", "read"),
    [
        (3269.62, 2737.13, -94.74, None, None, None),  # the day of a split: nothing can be compared
        (2900.86, 3269.62, -1.72, None, -1.72, "LONG_UNWINDING"),  # the day after: the share's old price is wrong
        (102.0, 100.0, 1.9, 2.0, 1.9, "SHORT_COVERING"),
    ],
)
def test_a_split_is_not_shown_as_a_crash(
    share: float, before: float, future: float, share_shown: Any, future_shown: Any, read: Any
) -> None:
    shown = _day(StockDay(DEC, "BOSCHLTD", share, prev_close=before, future_change_pct=future, future_oi=900, future_oi_change=-100))
    assert (shown.change_pct, shown.future_change_pct, shown.build_up) == (share_shown, future_shown, read)
    assert (shown.future_oi_change_pct is None) == (future_shown is None)


# ---------------------------------------------------------------- history and the pages


def test_a_stock_is_never_entered_on_its_expiry_day(tmp_path: Path) -> None:
    def bar(day: date, hour: int, price: float, kind: str = "CE") -> HistoricalOptionBar:
        return HistoricalOptionBar(
            datetime(day.year, day.month, day.day, hour, 20), "ITC", DEC, 297.5, kind,  # type: ignore[arg-type]
            price, price, price, price, 100, 1000, 0.2, 297.0, 297.0,
        )

    before = date(2026, 12, 28)
    write_parquet_partitions(tmp_path, [bar(d, h, p) for d in (before, DEC) for h, p in ((9, 5.0), (15, 4.0))])
    ask = {"symbol": "ITC", "from_date": before, "to_date": DEC, "legs": [BacktestLegRule(option_type="CE", side="SELL")]}
    result = run_parquet_backtest(tmp_path, BacktestRunRequest(**ask))  # type: ignore[arg-type]
    assert [t.trade_date for t in result.trades] == [before]
    assert result.total_pnl == stocks.find_stock("ITC").lot_for(DEC)  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="(?i)stock"):
        run_parquet_backtest(tmp_path, BacktestRunRequest(**ask, expiry_only=True))  # type: ignore[arg-type]


def test_the_stocks_page_and_names_that_do_not_exist() -> None:
    with TestClient(app) as client:
        listed = client.get("/api/v1/stocks").json()
        assert len(listed["stocks"]) > 150
        assert {"symbol", "name", "lot_size", "banned", "iv_rank", "day"} <= set(listed["stocks"][0])
        assert client.get("/api/v1/stocks/M%26M/history").json()["name"].startswith("Mahindra")
        for path in ("/stocks/NOSUCH/history", "/market/chain?symbol=NOSUCH"):
            answer = client.get(f"/api/v1{path}")
            assert answer.status_code in (404, 422), path


# ---------------------------------------------------------------- Dhan's quotes instead of NSE's files

THU, WED = date(2026, 12, 24), date(2026, 12, 23)


def _dhan_quotes(day: date, oi: int, calls: list[int]) -> Any:
    async def quotes(wanted: dict[str, list[int]]) -> dict[str, dict[str, Any]]:
        calls.append(sum(len(ids) for ids in wanted.values()))
        answer: dict[str, dict[str, Any]] = {}
        for segment, ids in wanted.items():
            for number in ids:
                price, volume = (298.0, 9) if segment == "NSE_EQ" else (302.0 if number < 1000 else 6.0, 17250)
                traded = f"{day:%d/%m/%Y} 15:29:58"
                if number == 1011:  # did not trade for days, but is open
                    traded, volume = "01/12/2026 10:00:00", 0
                answer.setdefault(segment, {})[str(number)] = {
                    "last_price": price, "last_trade_time": traded, "net_change": 2.0, "volume": volume, "oi": oi,
                }
        return answer

    return quotes


async def test_a_day_from_dhans_quotes(tmp_path: Path) -> None:
    master, calls = _loaded(tmp_path), []  # type: ignore[var-annotated]
    got = await fetch_from_dhan(_dhan_quotes(THU, 5000, calls), master, THU, {("ITC", DEC, 0.0, "FUT"): 4000}, pause_s=0)
    assert got is not None and calls == [2, 27]
    contracts, before = got
    assert before == {"ITC": 296.0, "M&M": 296.0}
    future = next(c for c in contracts if c.kind == "FUT" and c.expiry == DEC)
    assert (future.close, future.prev_close, future.oi_change, future.lots_traded, future.spot) == (302, 300, 1000, 10, 298)
    quiet = next(c for c in contracts if c.strike == 310 and c.kind == "PE" and c.expiry == DEC)
    assert (quiet.close, quiet.oi) == (0.0, 5000)  # an old price is not that day's price
    assert await fetch_from_dhan(_dhan_quotes(WED, 1, calls), master, THU, {}, pause_s=0) is None


async def test_dhan_steps_in_when_nse_turns_the_server_away(tmp_path: Path) -> None:
    master, asked, saved = _loaded(tmp_path), [], []  # type: ignore[var-annotated]

    def nse(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(403)

    async def nothing(*_: Any) -> dict[str, Any]:
        return {}

    async def ask_dhan(day: date, open_before: Any) -> Any:
        saved.append(day)
        return await fetch_from_dhan(_dhan_quotes(day, 5000 if day == WED else 6000, []), master, day, open_before, pause_s=0)

    async with httpx.AsyncClient(transport=httpx.MockTransport(nse)) as client:
        data = StockData(tmp_path / "pq", nothing, nothing, nothing, client=client, ask_dhan=ask_dhan)  # type: ignore[arg-type]
        evening = datetime(2026, 12, 23, 16, 20, tzinfo=IST)
        for now in (evening, evening + timedelta(minutes=20), evening + timedelta(days=1)):
            await data.refresh_rules(now)
            await data.keep_current(now)
        assert data.nse_refuses and data.problem == ""
        assert len(asked) == 2  # once a day, not again and again
        assert not data.start(WED, THU)
    assert saved == [WED, THU] and data.stored_days() == [WED, THU]
    first, second = data.history("ITC")
    assert (first.future_oi_change, _day(first).build_up, _day(first).future_oi_change_pct) == (None, None, None)
    assert (second.future_oi_change, _day(second).build_up, _day(second).future_oi_change_pct) == (2000, "LONG_BUILDUP", 20.0)
    chain = data.closing_chain("ITC", DEC)
    assert chain is not None and (chain.spot, chain.future, chain.as_of.date()) == (298.0, 302.0, THU)


def _after_close(quotes: Any) -> Any:
    """Dhan's shares after the close: the price is right, the change is always zero."""

    async def answer(wanted: dict[str, list[int]]) -> dict[str, dict[str, Any]]:
        got = await quotes(wanted)
        return {seg: {n: {**q, "net_change": 0} if seg == "NSE_EQ" else q for n, q in of.items()} for seg, of in got.items()}

    return answer


async def test_a_days_change_is_learned_while_shares_trade_because_dhan_says_zero_after_the_close(tmp_path: Path) -> None:
    master, settings = _loaded(tmp_path), {}  # type: ignore[var-annotated]
    settled = _after_close(_dhan_quotes(WED, 5000, []))
    during = _dhan_quotes(WED, 5000, [])

    async def back_up() -> None: ...

    async def load() -> dict[str, Any]:
        return dict(settings)

    async def save(data: dict[str, Any]) -> None:
        settings.update(data)

    async def ask_dhan(day: date, open_before: Any) -> Any:
        return await fetch_from_dhan(settled, master, day, open_before, pause_s=0)

    async def ask_closes(day: date) -> dict[str, float]:
        return await fetch_closes_before(during, day)

    def made(folder: str) -> StockData:
        data = StockData(tmp_path / folder, back_up, load, save, ask_dhan=ask_dhan, ask_closes=ask_closes)
        data._mark_refused(datetime(2026, 12, 23, 8, 0, tzinfo=IST))
        return data

    # Not seen while it traded: the change is unknown, not zero.
    late = made("late")
    await late.keep_current(datetime(2026, 12, 23, 16, 20, tzinfo=IST))
    assert (_day(late.history("ITC")[0]).change_pct, late.history("ITC")[0].spot) == (None, 298.0)
    assert await fetch_closes_before(settled, WED) == {}

    seen = made("seen")
    await seen.keep_current(datetime(2026, 12, 23, 9, 16, tzinfo=IST))
    assert seen.closes_before(WED) == {}  # the first minutes still show the day before
    await seen.keep_current(datetime(2026, 12, 23, 11, 0, tzinfo=IST))
    assert seen.closes_before(WED) == {"ITC": 296.0, "M&M": 296.0}

    # A restart before the evening does not lose it, and a day kept with only zeros is taken again.
    after = made("seen")
    await after.restore()
    save_days(tmp_path / "seen", [[StockDay(WED, s, 298.0, prev_close=298.0) for s in ("ITC", "M&M")]])
    await after.keep_current(datetime(2026, 12, 23, 16, 20, tzinfo=IST))
    assert _day(after.history("ITC")[0]).change_pct == 0.68


def test_when_dhans_quotes_stand_still() -> None:
    def session(*at: int) -> date | None:
        return StockData.last_session(datetime(2026, 12, *at, tzinfo=IST))

    assert session(27, 12, 0) == THU  # Sunday, and Friday was a holiday
    assert session(28, 7, 0) == THU
    assert session(28, 9, 0) is session(28, 15, 50) is None
    assert session(28, 16, 5) == date(2026, 12, 28)
