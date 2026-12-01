"""Tests for BacktestEngine over Hive-partitioned Parquet historical 1m bars."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from app.providers.parquet_hist import ParquetHistoricalProvider
from app.schemas.domain import BacktestLegRule, BacktestRunRequest
from app.services.backtest_engine import run_parquet_backtest
from app.services.historical_ingestor import HistoricalOptionBar, write_parquet_partitions


def test_backtest_short_straddle_with_sl_and_equity_curve(tmp_path: Path) -> None:
    parquet_dir = tmp_path / "parquet"
    d1 = date(2026, 11, 17)
    exp1 = date(2026, 11, 23)

    bars = [
        # 09:20 entry: ATM 24350 CE=150, PE=140
        HistoricalOptionBar(datetime(2026, 11, 17, 9, 20), "NIFTY", exp1, 24350.0, "CE", 150.0, 151.0, 149.0, 150.0, 1000, 100000, 0.14, 24350.0, 24360.0),
        HistoricalOptionBar(datetime(2026, 11, 17, 9, 20), "NIFTY", exp1, 24350.0, "PE", 140.0, 141.0, 139.0, 140.0, 1000, 100000, 0.14, 24350.0, 24360.0),
        # 10:00 spike on CE hits 30% SL (150 * 1.3 = 195 -> 200 triggers SL!)
        HistoricalOptionBar(datetime(2026, 11, 17, 10, 0), "NIFTY", exp1, 24350.0, "CE", 200.0, 200.0, 198.0, 200.0, 1200, 102000, 0.16, 24410.0, 24420.0),
        HistoricalOptionBar(datetime(2026, 11, 17, 10, 0), "NIFTY", exp1, 24350.0, "PE", 110.0, 112.0, 109.0, 110.0, 1200, 105000, 0.14, 24410.0, 24420.0),
        # 15:20 exit on remaining PE leg at 80 (entry 140 -> +60)
        HistoricalOptionBar(datetime(2026, 11, 17, 15, 20), "NIFTY", exp1, 24350.0, "CE", 180.0, 182.0, 179.0, 180.0, 900, 98000, 0.15, 24390.0, 24400.0),
        HistoricalOptionBar(datetime(2026, 11, 17, 15, 20), "NIFTY", exp1, 24350.0, "PE", 80.0, 81.0, 79.0, 80.0, 900, 110000, 0.13, 24390.0, 24400.0),
    ]
    write_parquet_partitions(parquet_dir, bars)

    req = BacktestRunRequest(
        symbol="NIFTY",
        from_date=date(2026, 11, 17),
        to_date=date(2026, 11, 17),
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
    d1 = date(2026, 11, 17)
    exp1 = date(2026, 11, 23)

    bars = [
        HistoricalOptionBar(datetime(2026, 11, 17, 9, 20), "NIFTY", exp1, 24350.0, "CE", 150.0, 151.0, 149.0, 150.0, 1000, 100000, 0.14, 24350.0, 24360.0),
        HistoricalOptionBar(datetime(2026, 11, 17, 15, 20), "NIFTY", exp1, 24350.0, "CE", 100.0, 101.0, 99.0, 100.0, 900, 98000, 0.13, 24350.0, 24360.0),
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
        base_dt=datetime(2026, 11, 17, 9, 20),
    )
    assert curve.points == []

