"""Tests for BacktestEngine over Hive-partitioned Parquet historical 1m bars."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from app.providers.parquet_hist import ParquetHistoricalProvider
from app.schemas.domain import BacktestLegRule, BacktestRunRequest
from app.services import backtest_engine
from app.services.backtest_engine import run_parquet_backtest
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions


def test_backtest_short_straddle_with_sl_and_equity_curve(tmp_path: Path) -> None:
    parquet_dir = tmp_path / "parquet"
    d1 = date(2026, 11, 18)
    exp1 = date(2026, 11, 23)

    bars = [
        # 09:20 entry: ATM 24350 CE=150, PE=140
        HistoricalOptionBar(datetime(2026, 11, 18, 9, 20), "NIFTY", exp1, 24350.0, "CE", 150.0, 151.0, 149.0, 150.0, 1000, 100000, 0.14, 24350.0, 24360.0),
        HistoricalOptionBar(datetime(2026, 11, 18, 9, 20), "NIFTY", exp1, 24350.0, "PE", 140.0, 141.0, 139.0, 140.0, 1000, 100000, 0.14, 24350.0, 24360.0),
        # 10:00 spike on CE hits 30% SL (150 * 1.3 = 195 -> 200 triggers SL!)
        HistoricalOptionBar(datetime(2026, 11, 18, 10, 0), "NIFTY", exp1, 24350.0, "CE", 200.0, 200.0, 198.0, 200.0, 1200, 102000, 0.16, 24410.0, 24420.0),
        HistoricalOptionBar(datetime(2026, 11, 18, 10, 0), "NIFTY", exp1, 24350.0, "PE", 110.0, 112.0, 109.0, 110.0, 1200, 105000, 0.14, 24410.0, 24420.0),
        # 15:20 exit on remaining PE leg at 80 (entry 140 -> +60)
        HistoricalOptionBar(datetime(2026, 11, 18, 15, 20), "NIFTY", exp1, 24350.0, "CE", 180.0, 182.0, 179.0, 180.0, 900, 98000, 0.15, 24390.0, 24400.0),
        HistoricalOptionBar(datetime(2026, 11, 18, 15, 20), "NIFTY", exp1, 24350.0, "PE", 80.0, 81.0, 79.0, 80.0, 900, 110000, 0.13, 24390.0, 24400.0),
    ]
    write_parquet_partitions(parquet_dir, bars)

    req = BacktestRunRequest(
        symbol="NIFTY",
        from_date=date(2026, 11, 18),
        to_date=date(2026, 11, 18),
        entry_time="09:20",
        exit_time="15:20",
        legs=[
            BacktestLegRule(option_type="CE", side="SELL", lots=1, stop_loss_pct=30.0),
            BacktestLegRule(option_type="PE", side="SELL", lots=1, stop_loss_pct=30.0),
        ],
    )
    res = run_parquet_backtest(parquet_dir, req)
    assert res.total_trades == 1
    assert len(res.equity_curve) == 1
    # CE: (150 - 200) * 65 = -3250; PE: (140 - 80) * 65 = +3900 => net = +650
    assert res.total_pnl == 650.0
    assert res.trades[0].trade_date == d1
    assert res.win_rate_pct == 100.0
    assert ParquetHistoricalProvider(parquet_dir).has_data_for_date("NIFTY", d1)


def test_backtest_include_charges_true_and_zero_spot_payoff_guard(tmp_path: Path) -> None:
    from app.quant.payoff import evaluate_payoff

    parquet_dir = tmp_path / "parquet_charges"
    d1 = date(2026, 11, 18)
    exp1 = date(2026, 11, 23)

    bars = [
        HistoricalOptionBar(datetime(2026, 11, 18, 9, 20), "NIFTY", exp1, 24350.0, "CE", 150.0, 151.0, 149.0, 150.0, 1000, 100000, 0.14, 24350.0, 24360.0),
        HistoricalOptionBar(datetime(2026, 11, 18, 15, 20), "NIFTY", exp1, 24350.0, "CE", 100.0, 101.0, 99.0, 100.0, 900, 98000, 0.13, 24350.0, 24360.0),
    ]
    write_parquet_partitions(parquet_dir, bars)

    req = BacktestRunRequest(
        symbol="NIFTY",
        from_date=d1,
        to_date=d1,
        entry_time="09:20",
        exit_time="15:20",
        include_charges=True,
        legs=[BacktestLegRule(option_type="CE", side="SELL", lots=1)],
    )
    res = run_parquet_backtest(parquet_dir, req)
    assert res.total_trades == 1
    # Gross = (150 - 100) * 65 = 3250; charges > 0 so net < 3250
    assert res.total_pnl < 3250.0
    assert res.total_pnl > 3000.0

    # Zero spot guard must not raise ZeroDivisionError
    curve = evaluate_payoff(
        spot=0.0,
        legs=[],
        base_dt=datetime(2026, 11, 18, 9, 20),
    )
    assert curve.points == []



def _bar(day: date, hh: int, mm: int, exp: date, strike: float, opt: str, ohlc: tuple[float, ...], spot: float = 24350.0) -> HistoricalOptionBar:
    o, h, lo, c = ohlc
    return HistoricalOptionBar(
        datetime(day.year, day.month, day.day, hh, mm), "NIFTY", exp, strike, opt,  # type: ignore[arg-type]
        o, h, lo, c, 100, 1000, 0.14, spot, spot,
    )


D1 = date(2026, 11, 18)
D2 = date(2026, 11, 19)
EXP = date(2026, 11, 23)


def _run(tmp_path: Path, bars: list[HistoricalOptionBar], **kw: object):  # type: ignore[no-untyped-def]
    write_parquet_partitions(tmp_path, bars)
    base: dict[str, object] = {
        "symbol": "NIFTY", "from_date": D1, "to_date": date(2026, 11, 30),
        "legs": [BacktestLegRule(option_type="CE", side="SELL", stop_loss_pct=30.0)],
    }
    return run_parquet_backtest(tmp_path, BacktestRunRequest(**{**base, **kw}))  # type: ignore[arg-type]


def test_stop_uses_the_minute_high_and_beats_the_target(tmp_path: Path) -> None:
    bars = [
        _bar(D1, 9, 20, EXP, 24350, "CE", (99, 101, 99, 100)),
        # Touches 135 and 60 but closes back at 100: a close-only test would miss the stop.
        _bar(D1, 10, 0, EXP, 24350, "CE", (100, 135, 60, 100)),
        _bar(D1, 15, 20, EXP, 24350, "CE", (50, 51, 49, 50)),
    ]
    res = _run(tmp_path, bars, legs=[
        BacktestLegRule(option_type="CE", side="SELL", stop_loss_pct=30.0, target_pct=30.0)
    ])
    assert res.trades[0].exit_reason == "Leg SL"
    assert res.total_pnl == -30 * 65


def test_day_with_a_missing_leg_is_skipped_not_half_traded(tmp_path: Path) -> None:
    bars = [_bar(D1, 9, 20, EXP, 24350, "CE", (99, 101, 99, 100))]
    res = _run(tmp_path, bars, legs=[
        BacktestLegRule(option_type="CE", side="SELL"),
        BacktestLegRule(option_type="CE", side="BUY", strike_offset=4),
    ])
    assert res.total_trades == 0
    assert res.skipped_days == {"A leg's strike was not recorded": 1}


def test_trade_without_a_recorded_exit_price_is_left_out_and_reported(tmp_path: Path) -> None:
    bars = [
        _bar(D1, 9, 20, EXP, 24350, "CE", (99, 101, 99, 100)),
        _bar(D1, 15, 20, EXP, 25000, "CE", (99, 101, 99, 100), spot=25000.0),
    ]
    legs = [BacktestLegRule(option_type="CE", side="SELL")]
    res = _run(tmp_path, bars, legs=legs)
    assert res.total_trades == 0
    assert "1 trade(s) are left out" in res.warnings[0] and "worse than shown" in res.warnings[0]

    # A few quiet minutes are normal: the last trade is still the price.
    write_parquet_partitions(tmp_path / "quiet", [*bars, _bar(D1, 15, 10, EXP, 24350, "CE", (90, 91, 79, 80))])
    req = BacktestRunRequest(symbol="NIFTY", from_date=D1, to_date=D1, entry_time="09:20", exit_time="15:20", legs=legs)
    assert run_parquet_backtest(tmp_path / "quiet", req).total_pnl == 20 * 65


def test_btst_exits_the_next_day_and_positional_holds_to_expiry(tmp_path: Path) -> None:
    bars = [
        _bar(D1, 15, 20, EXP, 24350, "CE", (100, 101, 99, 100)),
        _bar(D2, 9, 20, EXP, 24350, "CE", (80, 81, 79, 80)),
        _bar(EXP, 9, 20, EXP, 24350, "CE", (10, 11, 9, 10)),
    ]
    kw = {"entry_time": "15:20", "exit_time": "09:20", "legs": [BacktestLegRule(option_type="CE", side="SELL")]}
    btst = _run(tmp_path, bars, strategy_type="btst", **kw)
    assert (btst.trades[0].trade_date, btst.trades[0].exit_date) == (D1, D2)
    assert btst.total_pnl == 20 * 65
    held = _run(tmp_path, bars, strategy_type="positional", **kw)
    assert held.trades[0].exit_date == EXP
    assert held.total_pnl == 90 * 65


def test_calculated_prices_are_never_tested_even_if_an_old_strategy_allowed_them(tmp_path: Path) -> None:
    bars = [
        HistoricalOptionBar(datetime(2026, 11, 18, h, 20), "NIFTY", EXP, 24350.0, "CE", 100, 100, 100, 100, 0, 0, 0.14, 24350.0, 24350.0, "model")
        for h in (9, 15)
    ]
    assert _run(tmp_path, bars, allow_modelled=True).total_trades == 0


def test_slippage_and_tax_rate_by_date(tmp_path: Path) -> None:
    from app.quant.charges import estimate_leg_charges

    bars = [
        _bar(D1, 9, 20, EXP, 24350, "CE", (100, 100, 100, 100)),
        _bar(D1, 15, 20, EXP, 24350, "CE", (100, 101, 99, 100)),
    ]
    assert _run(tmp_path, bars, slippage_pct=1.0).total_pnl == -2 * 65
    sell = {"price": 100.0, "quantity": 1000, "side": "SELL", "option_type": "CE"}
    assert estimate_leg_charges(**sell, on_date=date(2026, 4, 1)).stt == 150.0  # type: ignore[arg-type]
    assert estimate_leg_charges(**sell, on_date=date(2026, 3, 31)).stt == 100.0  # type: ignore[arg-type]
    assert estimate_leg_charges(**sell, on_date=date(2024, 9, 30)).stt == 62.5  # type: ignore[arg-type]


def _flat(day: date, hh: int, mm: int, px: float, strike: float = 24350, spot: float = 24350.0) -> HistoricalOptionBar:
    return _bar(day, hh, mm, EXP, strike, "CE", (px, px, px, px), spot)


def test_reentry_at_cost_waits_for_the_entry_price(tmp_path: Path) -> None:
    bars = [
        _flat(D1, 9, 20, 100), _flat(D1, 10, 0, 130),  # stopped at 130: -30
        _flat(D1, 10, 30, 110),  # not back at cost yet
        _bar(D1, 11, 0, EXP, 24350, "CE", (105, 106, 98, 102)),  # sold again at 100
        _flat(D1, 15, 20, 60),  # +40
    ]
    leg = BacktestLegRule(option_type="CE", side="SELL", stop_loss_pct=30.0, reentry="COST", max_reentries=1)
    res = _run(tmp_path, bars, legs=[leg])
    assert res.total_pnl == (-30 + 40) * 65
    assert "at 11:00" in res.trades[0].legs_summary


def test_reentry_right_away_picks_the_new_strike_and_respects_the_limit(tmp_path: Path) -> None:
    bars = [
        _flat(D1, 9, 20, 100),
        _flat(D1, 10, 0, 140, spot=24450.0), _flat(D1, 10, 0, 100, 24450, spot=24450.0),
        _flat(D1, 11, 0, 200, spot=24550.0), _flat(D1, 11, 0, 150, 24450, spot=24550.0),
        _flat(D1, 11, 0, 100, 24550, spot=24550.0),
        _flat(D1, 15, 20, 10, 24550, spot=24550.0),
    ]
    leg = BacktestLegRule(option_type="CE", side="SELL", stop_loss_pct=30.0, reentry="ASAP", max_reentries=1)
    res = _run(tmp_path, bars, legs=[leg])
    assert res.total_pnl == (-40 - 50) * 65  # the third entry at 24550 must not happen
    assert "S 24450CE at 10:00" in res.trades[0].legs_summary


def test_no_reentry_in_the_exit_minute_or_without_a_stop(tmp_path: Path) -> None:
    bars = [_flat(D1, 9, 20, 100), _flat(D1, 15, 20, 140)]
    leg = BacktestLegRule(option_type="CE", side="SELL", stop_loss_pct=30.0, reentry="ASAP", max_reentries=3)
    assert _run(tmp_path, bars, legs=[leg]).total_pnl == -40 * 65


def test_wait_and_trade_enters_only_after_the_move(tmp_path: Path) -> None:
    bars = [
        _flat(D1, 9, 20, 100),
        _bar(D1, 10, 0, EXP, 24350, "CE", (104, 111, 103, 108)),  # +10% touched: sold at 110
        _flat(D1, 15, 20, 90),
        _flat(D2, 9, 20, 100), _flat(D2, 15, 20, 90),  # never rises: no trade
    ]
    leg = BacktestLegRule(option_type="CE", side="SELL", wait_trade_pct=10.0)
    res = _run(tmp_path, bars, legs=[leg])
    assert (res.total_trades, res.total_pnl) == (1, 20 * 65)
    assert res.trades[0].entry_time == "10:00"
    assert res.days_tested == 2
    assert any("never reached" in w for w in res.warnings)


def test_overall_stop_ends_the_day_with_a_leg_still_waiting(tmp_path: Path) -> None:
    bars = [
        _flat(D1, 9, 20, 100), _flat(D1, 9, 20, 50, 24450),
        _flat(D1, 10, 0, 150), _flat(D1, 10, 0, 52, 24450),
        _flat(D1, 11, 0, 100), _flat(D1, 11, 0, 90, 24450),
    ]
    res = _run(tmp_path, bars, overall_sl_inr=3000, legs=[
        BacktestLegRule(option_type="CE", side="SELL"),
        BacktestLegRule(option_type="CE", side="SELL", strike_offset=2, wait_trade_pct=50.0),
    ])
    assert res.trades[0].exit_reason == "Portfolio Max Loss"
    assert res.total_pnl == -50 * 65
    assert "24450" not in res.trades[0].legs_summary


def test_vix_and_gap_filters_use_only_what_was_known_at_the_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d0, d3 = date(2026, 11, 17), date(2026, 11, 20)
    closes = [(d0, 24350.0, 12.0), (D1, 24350.0, 22.0), (D2, 24000.0, 13.0)]
    monkeypatch.setattr(backtest_engine, "load_index_closes", lambda _: closes)
    bars = [
        _flat(day, hh, mm, 100, spot=24350.0) for day in (D1, D2, d3) for hh, mm in ((9, 15), (9, 20), (15, 20))
    ]
    days = lambda res: [t.trade_date for t in res.trades]

    calm = _run(tmp_path, bars, vix_max=15.0)  # the day before D2 closed at 22; D2's own 13 must not count
    assert (days(calm), calm.filtered_days, calm.skipped_days) == ([D1, d3], 1, {})
    assert days(_run(tmp_path, bars, vix_min=15.0)) == [D2]
    assert days(_run(tmp_path, bars, gap_min_pct=1.0)) == [d3]  # opened 1.46% above 24,000
    assert days(_run(tmp_path, bars, gap_max_pct=1.0)) == [D1, D2]
    assert days(_run(tmp_path, bars)) == [D1, D2, d3]

    closes.clear()  # nothing stored: the days are reported, not traded
    unknown = _run(tmp_path, bars, vix_max=15.0)
    assert unknown.total_trades == 0 and sum(unknown.skipped_days.values()) == 3
    with pytest.raises(ValueError, match="must not be above"):
        _run(tmp_path, bars, vix_min=20.0, vix_max=10.0)
