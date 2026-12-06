"""Historical Options Strategy Backtesting Engine powered by DuckDB over Dhan Parquet."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import duckdb

from app.core.calendar import IST, get_instrument_spec, time_to_expiry_years
from app.quant.black76 import greeks_black76_scalar
from app.quant.charges import estimate_leg_charges
from app.quant.margin import estimate_portfolio_margin
from app.quant.payoff import PayoffLeg
from app.schemas.domain import (
    BacktestEquityPoint,
    BacktestLegRule,
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestTradeRecord,
)


@dataclass
class _ActivePosition:
    rule: BacktestLegRule
    strike: float
    option_type: str
    side: str
    lots: int
    lot_size: int
    entry_price: float
    best_favorable: float
    exit_price: float | None = None
    exit_reason: str | None = None


def _hhmm_to_minutes(hhmm: str) -> int:
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time format: {hhmm}")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"Time out of range: {hhmm}")
    return hh * 60 + mm


def _select_strike_for_rule(
    rule: BacktestLegRule,
    minute_rows: list[tuple[float, str, float, float]],
    spot: float,
    futures_px: float,
    t_years: float,
    strike_step: int,
) -> tuple[float, float] | None:
    """Select matching (strike, entry_price) from bar rows for ATM_OFFSET / PREMIUM / DELTA."""
    candidates = [r for r in minute_rows if r[1] == rule.option_type and r[2] > 0]
    if not candidates:
        return None

    atm_k = float(round(spot / strike_step) * strike_step)
    if rule.strike_selection == "ATM_OFFSET":
        target_k = atm_k + rule.strike_offset * strike_step
        best = min(candidates, key=lambda r: abs(r[0] - target_k))
        return best[0], best[2]

    if rule.strike_selection == "PREMIUM":
        best = min(candidates, key=lambda r: abs(r[2] - rule.target_value))
        return best[0], best[2]

    # DELTA selection
    target_abs_delta = max(0.01, min(0.99, abs(rule.target_value)))
    best_row = candidates[0]
    best_diff = float("inf")
    for row in candidates:
        k, opt, _ltp, iv = row
        iv_dec = iv if iv > 0.01 else 0.15
        g = greeks_black76_scalar(futures_px, k, max(t_years, 1e-4), iv_dec, opt, r=0.0)
        d_diff = abs(abs(g.delta) - target_abs_delta)
        if d_diff < best_diff:
            best_diff = d_diff
            best_row = row
    return best_row[0], best_row[2]


def run_parquet_backtest(parquet_dir: str | Path, req: BacktestRunRequest) -> BacktestRunResponse:
    """Execute a 1-minute resolution historical backtest over ingested Dhan Parquet files."""
    base_dir = Path(parquet_dir)
    sym_dir = base_dir / f"symbol={req.symbol.upper()}"
    if not sym_dir.exists() or not any(sym_dir.rglob("data.parquet")):
        return BacktestRunResponse(
            symbol=req.symbol,
            from_date=req.from_date,
            to_date=req.to_date,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            win_rate_pct=0.0,
            total_pnl=0.0,
            avg_profit=0.0,
            avg_loss=0.0,
            expectancy=0.0,
            max_drawdown=0.0,
            max_win_streak=0,
            max_loss_streak=0,
            roi_pct=0.0,
            estimated_capital=0.0,
            equity_curve=[],
            trades=[],
        )

    entry_mins = _hhmm_to_minutes(req.entry_time)
    exit_mins = _hhmm_to_minutes(req.exit_time)
    allowed_wd = set(req.weekdays)

    trades: list[BacktestTradeRecord] = []
    est_caps: list[float] = []

    from_ym = req.from_date.year * 100 + req.from_date.month
    to_ym = req.to_date.year * 100 + req.to_date.month
    part_files: list[Path] = []
    for p in sorted(sym_dir.rglob("data.parquet")):
        try:
            y_val = int(p.parent.parent.name.split("=", 1)[1])
            m_val = int(p.parent.name.split("=", 1)[1])
            ym = y_val * 100 + m_val
            if from_ym <= ym <= to_ym:
                part_files.append(p)
        except (IndexError, ValueError):
            part_files.append(p)

    for part_file in part_files:
        p_sql = str(part_file).replace("'", "''")
        with duckdb.connect(":memory:") as con:
            con.execute("SET memory_limit='96MB'; SET threads=1;")
            raw_rows = con.execute(
                f"""
                SELECT
                    CAST(timestamp_ist AS DATE) AS trade_date,
                    timestamp_ist,
                    expiry,
                    strike,
                    option_type,
                    close,
                    iv,
                    spot_close,
                    futures_close
                FROM read_parquet('{p_sql}')
                WHERE CAST(timestamp_ist AS DATE) BETWEEN ? AND ?
                ORDER BY timestamp_ist ASC, expiry ASC, strike ASC
                """,
                [req.from_date, req.to_date],
            ).fetchall()

        if not raw_rows:
            continue

        # Stream one month partition at a time to stay safely within Render's 512MB limit
        by_day: dict[date, list[tuple[datetime, date, float, str, float, float, float, float]]] = {}
        for td, ts, exp, strike, opt, close_px, iv, spot_c, fut_c in raw_rows:
            by_day.setdefault(td, []).append(
                (ts, exp, float(strike), str(opt), float(close_px), float(iv or 0.14), float(spot_c), float(fut_c))
            )
        del raw_rows

        for td in sorted(by_day.keys()):
            if td.weekday() not in allowed_wd:
                continue
            day_rows = by_day[td]
            active_exps = sorted({r[1] for r in day_rows if r[1] >= td})
            if not active_exps:
                continue
            chosen_exp = active_exps[0]
            if req.expiry_only and chosen_exp != td:
                continue

            spec = get_instrument_spec(req.symbol, chosen_exp)
            by_minute: dict[datetime, list[tuple[float, str, float, float, float, float]]] = {}
            for ts, exp, strike, opt, close_px, iv, spot_c, fut_c in day_rows:
                if exp != chosen_exp:
                    continue
                by_minute.setdefault(ts, []).append((strike, opt, close_px, iv, spot_c, fut_c))

            sorted_minutes = sorted(by_minute.keys())
            if not sorted_minutes:
                continue

            entry_ts = next(
                (m for m in sorted_minutes if (m.hour * 60 + m.minute) >= entry_mins),
                None,
            )
            if entry_ts is None:
                continue

            entry_bars = by_minute[entry_ts]
            spot_entry = entry_bars[0][4]
            fut_entry = entry_bars[0][5]
            t_years = max(time_to_expiry_years(entry_ts.replace(tzinfo=IST), chosen_exp), 1.0 / (365.0 * 24.0))
            entry_lookup = [(r[0], r[1], r[2], r[3]) for r in entry_bars]

            positions: list[_ActivePosition] = []
            payoff_legs: list[PayoffLeg] = []
            for idx, rule in enumerate(req.legs):
                sel = _select_strike_for_rule(
                    rule=rule,
                    minute_rows=entry_lookup,
                    spot=spot_entry,
                    futures_px=fut_entry,
                    t_years=t_years,
                    strike_step=spec.strike_step,
                )
                if sel is None:
                    continue
                k_sel, entry_px = sel
                positions.append(
                    _ActivePosition(
                        rule=rule,
                        strike=k_sel,
                        option_type=rule.option_type,
                        side=rule.side,
                        lots=rule.lots,
                        lot_size=spec.lot_size,
                        entry_price=entry_px,
                        best_favorable=entry_px,
                    )
                )
                payoff_legs.append(
                    PayoffLeg(
                        leg_id=f"bt-{idx}",
                        symbol=req.symbol,
                        expiry=chosen_exp,
                        option_type=rule.option_type,
                        side=rule.side,
                        lots=rule.lots,
                        lot_size=spec.lot_size,
                        entry_price=entry_px,
                        entry_iv=0.14,
                        strike=k_sel,
                        forward_at_base=fut_entry,
                        exchange=spec.exchange,
                    )
                )

            if not positions:
                continue

            margin_res = estimate_portfolio_margin(payoff_legs, spot_entry, entry_ts.replace(tzinfo=IST), r=0.0)
            est_caps.append(margin_res.total_margin)

            last_spot = spot_entry
            last_ts = entry_ts
            overall_reason = f"Time Exit ({req.exit_time})"
            last_prices: dict[tuple[float, str], float] = {
                (p.strike, p.option_type): p.entry_price for p in positions
            }

            for m in sorted_minutes:
                if m <= entry_ts:
                    continue
                m_bars = by_minute[m]
                last_spot = m_bars[0][4]
                last_ts = m
                px_map = {(r[0], r[1]): r[2] for r in m_bars}
                for k_opt, px in px_map.items():
                    last_prices[k_opt] = px

                # Check per-leg SL / Target / Trailing SL
                cur_mtm = 0.0
                for pos in positions:
                    cur_px = last_prices.get((pos.strike, pos.option_type), pos.entry_price)
                    active_px = pos.exit_price if pos.exit_price is not None else cur_px
                    qty = pos.lots * pos.lot_size
                    cur_mtm += (
                        (active_px - pos.entry_price) * qty
                        if pos.side == "BUY"
                        else (pos.entry_price - active_px) * qty
                    )
                    if pos.exit_price is not None:
                        continue

                    if pos.side == "SELL":
                        pos.best_favorable = min(pos.best_favorable, cur_px)
                        if pos.rule.stop_loss_pct is not None:
                            sl_lvl = pos.entry_price * (1.0 + pos.rule.stop_loss_pct / 100.0)
                            if cur_px >= sl_lvl:
                                pos.exit_price = cur_px
                                pos.exit_reason = "Leg SL"
                                continue
                        if pos.rule.trail_sl_pct is not None:
                            trl_lvl = pos.best_favorable * (1.0 + pos.rule.trail_sl_pct / 100.0)
                            if cur_px >= trl_lvl and pos.best_favorable < pos.entry_price:
                                pos.exit_price = cur_px
                                pos.exit_reason = "Leg Trail SL"
                                continue
                        if pos.rule.target_pct is not None:
                            tgt_lvl = pos.entry_price * (1.0 - pos.rule.target_pct / 100.0)
                            if cur_px <= tgt_lvl:
                                pos.exit_price = cur_px
                                pos.exit_reason = "Leg Target"
                                continue
                    else:
                        pos.best_favorable = max(pos.best_favorable, cur_px)
                        if pos.rule.stop_loss_pct is not None:
                            sl_lvl = pos.entry_price * (1.0 - pos.rule.stop_loss_pct / 100.0)
                            if cur_px <= sl_lvl:
                                pos.exit_price = cur_px
                                pos.exit_reason = "Leg SL"
                                continue
                        if pos.rule.trail_sl_pct is not None:
                            trl_lvl = pos.best_favorable * (1.0 - pos.rule.trail_sl_pct / 100.0)
                            if cur_px <= trl_lvl and pos.best_favorable > pos.entry_price:
                                pos.exit_price = cur_px
                                pos.exit_reason = "Leg Trail SL"
                                continue
                        if pos.rule.target_pct is not None:
                            tgt_lvl = pos.entry_price * (1.0 + pos.rule.target_pct / 100.0)
                            if cur_px >= tgt_lvl:
                                pos.exit_price = cur_px
                                pos.exit_reason = "Leg Target"
                                continue

                if req.overall_sl_inr is not None and cur_mtm <= -req.overall_sl_inr:
                    for pos in positions:
                        if pos.exit_price is None:
                            pos.exit_price = last_prices.get((pos.strike, pos.option_type), pos.entry_price)
                    overall_reason = "Portfolio Max Loss"
                    break
                if req.overall_target_inr is not None and cur_mtm >= req.overall_target_inr:
                    for pos in positions:
                        if pos.exit_price is None:
                            pos.exit_price = last_prices.get((pos.strike, pos.option_type), pos.entry_price)
                    overall_reason = "Portfolio Target"
                    break
                if all(pos.exit_price is not None for pos in positions):
                    overall_reason = ", ".join(sorted({p.exit_reason or "Exited" for p in positions}))
                    break
                if (m.hour * 60 + m.minute) >= exit_mins:
                    break

            gross_pnl = 0.0
            total_charges = 0.0
            leg_parts: list[str] = []
            for pos in positions:
                ex_px = (
                    pos.exit_price
                    if pos.exit_price is not None
                    else last_prices.get((pos.strike, pos.option_type), pos.entry_price)
                )
                qty = pos.lots * pos.lot_size
                pnl = (ex_px - pos.entry_price) * qty if pos.side == "BUY" else (pos.entry_price - ex_px) * qty
                gross_pnl += pnl
                if req.include_charges:
                    total_charges += estimate_leg_charges(
                        pos.entry_price, qty, pos.side, pos.option_type, spec.exchange  # type: ignore[arg-type]
                    ).total
                    total_charges += estimate_leg_charges(
                        ex_px, qty, "SELL" if pos.side == "BUY" else "BUY", pos.option_type, spec.exchange  # type: ignore[arg-type]
                    ).total
                leg_parts.append(
                    f"{'B' if pos.side == 'BUY' else 'S'} {int(pos.strike)}{pos.option_type} ({pos.entry_price:.1f}->{ex_px:.1f})"
                )

            net_pnl = round(gross_pnl - total_charges, 2)
            trades.append(
                BacktestTradeRecord(
                    trade_date=td,
                    expiry=chosen_exp,
                    entry_time=entry_ts.strftime("%H:%M"),
                    exit_time=last_ts.strftime("%H:%M"),
                    spot_entry=round(spot_entry, 2),
                    spot_exit=round(last_spot, 2),
                    gross_pnl=round(gross_pnl, 2),
                    charges=round(total_charges, 2),
                    net_pnl=net_pnl,
                    exit_reason=overall_reason,
                    legs_summary=" | ".join(leg_parts),
                )
            )

    if not trades:
        return BacktestRunResponse(
            symbol=req.symbol,
            from_date=req.from_date,
            to_date=req.to_date,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            win_rate_pct=0.0,
            total_pnl=0.0,
            avg_profit=0.0,
            avg_loss=0.0,
            expectancy=0.0,
            max_drawdown=0.0,
            max_win_streak=0,
            max_loss_streak=0,
            roi_pct=0.0,
            estimated_capital=0.0,
            equity_curve=[],
            trades=[],
        )

    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    equity_curve: list[BacktestEquityPoint] = []
    wins: list[float] = []
    losses: list[float] = []
    win_streak = 0
    loss_streak = 0
    max_win_streak = 0
    max_loss_streak = 0

    for t in trades:
        cum = round(cum + t.net_pnl, 2)
        peak = max(peak, cum)
        dd = round(cum - peak, 2)
        max_dd = min(max_dd, dd)
        equity_curve.append(
            BacktestEquityPoint(
                trade_date=t.trade_date,
                daily_pnl=t.net_pnl,
                cumulative_pnl=cum,
                drawdown=dd,
            )
        )
        if t.net_pnl >= 0:
            wins.append(t.net_pnl)
            win_streak += 1
            loss_streak = 0
            max_win_streak = max(max_win_streak, win_streak)
        else:
            losses.append(t.net_pnl)
            loss_streak += 1
            win_streak = 0
            max_loss_streak = max(max_loss_streak, loss_streak)

    total_trades = len(trades)
    win_count = len(wins)
    loss_count = len(losses)
    win_rate = round((win_count / total_trades) * 100.0, 2)
    avg_win = round(sum(wins) / win_count, 2) if win_count else 0.0
    avg_loss = round(sum(losses) / loss_count, 2) if loss_count else 0.0
    expectancy = round(cum / total_trades, 2)
    est_cap = round(max(est_caps) if est_caps else 0.0, 2)
    roi_pct = round((cum / est_cap) * 100.0, 2) if est_cap > 0 and not math.isnan(est_cap) else 0.0

    return BacktestRunResponse(
        symbol=req.symbol,
        from_date=req.from_date,
        to_date=req.to_date,
        total_trades=total_trades,
        winning_trades=win_count,
        losing_trades=loss_count,
        win_rate_pct=win_rate,
        total_pnl=cum,
        avg_profit=avg_win,
        avg_loss=avg_loss,
        expectancy=expectancy,
        max_drawdown=abs(max_dd),
        max_win_streak=max_win_streak,
        max_loss_streak=max_loss_streak,
        roi_pct=roi_pct,
        estimated_capital=est_cap,
        equity_curve=equity_curve,
        trades=trades,
    )
