"use client";

import * as echarts from "@/lib/echarts";
import { useEffect, useRef } from "react";
import { CARD, Fact, money, QUIET_BUTTON, VerdictBox } from "@/components/ui/panel";
import type { BacktestEquityPoint, BacktestRunResponse } from "@/lib/api/types";
import { formatDay, formatInr, formatSignedInr, pnlColor } from "@/lib/format";
import { backtestVerdict } from "@/lib/strategies";

/** Running profit and the fall from its highest point. */
export function EquityChart({ points: pts }: { points: BacktestEquityPoint[] }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const chart = echarts.init(el, undefined, { renderer: "canvas" });
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(el);
    chart.setOption(
      {
        backgroundColor: "#0b0f17",
        animation: false,
        grid: { left: 60, right: 24, top: 34, bottom: 44 },
        toolbox: {
          show: el.clientWidth > 520,
          right: 10,
          top: 4,
          itemSize: 13,
          iconStyle: { borderColor: "#94a3b8" },
          emphasis: { iconStyle: { borderColor: "#2dd4bf" } },
          feature: {
            dataZoom: { yAxisIndex: "all", title: { zoom: "2D Box Zoom", back: "Undo Zoom" } },
            restore: { title: "Reset View" },
          },
        },
        dataZoom: [
          { type: "inside", xAxisIndex: 0, filterMode: "none", zoomOnMouseWheel: true, moveOnMouseMove: true },
          {
            type: "slider",
            xAxisIndex: 0,
            filterMode: "none",
            height: 14,
            bottom: 4,
            borderColor: "#1e293b",
            backgroundColor: "#0f172a",
            fillerColor: "rgba(56, 189, 248, 0.16)",
            showDetail: false,
          },
          { type: "inside", yAxisIndex: 0, filterMode: "none", zoomOnMouseWheel: "shift", moveOnMouseMove: true },
        ],
        tooltip: {
          trigger: "axis",
          backgroundColor: "#0f172a",
          borderColor: "#334155",
          textStyle: { color: "#f8fafc", fontSize: 11 },
        },
        legend: {
          top: 4,
          textStyle: { color: "#94a3b8", fontSize: 11 },
        },
        xAxis: {
          type: "category",
          data: pts.map((p) => p.trade_date),
          axisLabel: { color: "#94a3b8", fontSize: 11 },
          axisLine: { lineStyle: { color: "#334155" } },
        },
        yAxis: {
          type: "value",
          axisLabel: {
            color: "#94a3b8",
            fontSize: 11,
            formatter: (v: number) =>
              Math.abs(v) >= 1000 ? `${Number((v / 1000).toFixed(1))}k` : `${v}`,
          },
          splitLine: { lineStyle: { color: "#1e293b" } },
        },
        series: [
          {
            name: "Cumulative P&L (₹)",
            type: "line",
            showSymbol: false,
            itemStyle: { color: "#22c55e" },
            lineStyle: { color: "#22c55e", width: 2 },
            areaStyle: { color: "rgba(34, 197, 94, 0.16)" },
            data: pts.map((p) => p.cumulative_pnl),
            markLine: {
              symbol: ["none", "none"],
              silent: true,
              data: [{ yAxis: 0, lineStyle: { color: "#475569", type: "dashed", width: 1 } }],
            },
          },
          {
            name: "Drawdown (₹)",
            type: "line",
            showSymbol: false,
            itemStyle: { color: "#ef4444" },
            lineStyle: { color: "#ef4444", width: 1.5 },
            areaStyle: { color: "rgba(239, 68, 68, 0.18)" },
            data: pts.map((p) => -Math.abs(p.drawdown)),
          },
        ],
      },
      true
    );
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [pts]);
  return <div ref={ref} role="img" aria-label="Running profit and fall from its highest point" className="h-[300px] w-full" />;
}

function downloadCsv(result: BacktestRunResponse) {
  const header =
    "Entry date,Entry time,Exit date,Exit time,Expiry,Spot entry,Spot exit,Gross P&L,Charges,Net P&L,Reason,Price older than a minute,Legs";
  const rows = result.trades.map((t) =>
    [
      t.trade_date,
      t.entry_time,
      t.exit_date ?? t.trade_date,
      t.exit_time,
      t.expiry,
      t.spot_entry,
      t.spot_exit,
      t.gross_pnl,
      t.charges,
      t.net_pnl,
      t.exit_reason,
      t.old_price ? "yes" : "no",
      t.legs_summary,
    ]
      .map((v) => `"${String(v).replaceAll('"', '""')}"`)
      .join(",")
  );
  const url = URL.createObjectURL(
    new Blob([[header, ...rows].join("\n")], { type: "text/csv" })
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = `backtest_${result.symbol}_${result.from_date}_${result.to_date}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

export function BacktestResult({ result }: { result: BacktestRunResponse }) {
  const skipped = Object.entries(result.skipped_days ?? {});
  return (
    <section className={`${CARD} space-y-3`}>
      <VerdictBox verdict={backtestVerdict(result)} />
      {(result.warnings ?? []).map((w) => (
        <p key={w} className="rounded-lg border border-amber-500/40 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
          {w}
        </p>
      ))}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5 xl:grid-cols-9">
        <Fact label="Total P&L" value={money(result.total_pnl)} />
        <Fact label="ROI" value={`${result.roi_pct > 0 ? "+" : ""}${result.roi_pct.toFixed(1)}%`} note={`On about ${formatInr(result.estimated_capital)}`} />
        <Fact label="Max drawdown" value={formatInr(-Math.abs(result.max_drawdown))} />
        <Fact label="Win rate" value={`${result.win_rate_pct.toFixed(1)}%`} />
        <Fact label="Trades (W / L)" value={`${result.total_trades} (${result.winning_trades} / ${result.losing_trades})`} />
        <Fact label="Expectancy" value={money(result.expectancy)} note="Average per trade" />
        <Fact label="Avg win / loss" value={`${formatInr(result.avg_profit)} / ${formatInr(result.avg_loss)}`} />
        <Fact label="Longest streaks (W / L)" value={`${result.max_win_streak} / ${result.max_loss_streak}`} />
        <Fact label="P&L with 1% more slippage" value={result.worse_fills_pnl == null ? "--" : money(result.worse_fills_pnl)} />
      </div>
      {result.equity_curve.length > 0 && <EquityChart points={result.equity_curve} />}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
        <span>
          {result.days_tested} days tested
          {skipped.map(([reason, count]) => ` · ${count} skipped: ${reason.toLowerCase()}`)}
          {(result.filtered_days ?? 0) > 0 && ` · ${result.filtered_days} left out by your VIX and gap limits`}
        </span>
        <button type="button" onClick={() => downloadCsv(result)} disabled={result.trades.length === 0} className={QUIET_BUTTON}>
          Download CSV
        </button>
      </div>
      {result.trades.length > 0 && (
        <details open>
          <summary className="cursor-pointer text-xs font-semibold text-slate-200">All {result.trades.length} trades</summary>
          <div className="mt-1 max-h-[340px] overflow-auto">
            <table className="w-full border-collapse text-xs">
              <thead className="sticky top-0 bg-[#0e1523] text-[11px] uppercase tracking-wider text-slate-400">
                <tr className="border-b border-slate-800">
                  <th className="px-3 py-2 text-left">Entry → Exit</th>
                  <th className="px-2 py-2 text-left">Expiry</th>
                  <th className="px-2 py-2 text-right">Spot Entry → Exit</th>
                  <th className="px-2 py-2 text-right">Gross ₹</th>
                  <th className="px-2 py-2 text-right">Charges</th>
                  <th className="px-2 py-2 text-right">Net P&amp;L</th>
                  <th className="px-2 py-2 text-left">Reason</th>
                  <th className="px-3 py-2 text-left">Executed Legs</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70 font-mono">
                {result.trades.map((t, idx) => (
                  <tr key={`${t.trade_date}-${idx}`} className="hover:bg-slate-800/40">
                    <td className="px-3 py-1.5 text-slate-100">
                      {formatDay(t.trade_date)} {t.entry_time}
                      <span className="text-slate-500">
                        {" "}
                        →{" "}
                        {t.exit_date && t.exit_date !== t.trade_date ? `${formatDay(t.exit_date)} ` : ""}
                        {t.exit_time}
                      </span>
                      {t.old_price && (
                        <span
                          title="Nobody traded this option in the exact minute, so the last real price before it was used"
                          className="ml-1 rounded bg-amber-500/15 px-1 font-sans text-[11px] text-amber-300"
                        >
                          earlier price
                        </span>
                      )}
                    </td>
                    <td className="px-2 py-1.5 text-slate-400">{t.expiry}</td>
                    <td className="px-2 py-1.5 text-right text-slate-300">
                      {Math.round(t.spot_entry)} → {Math.round(t.spot_exit)}
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-300">
                      {formatSignedInr(t.gross_pnl, 0)}
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-400">
                      {formatInr(t.charges, 0)}
                    </td>
                    <td
                      className={`px-2 py-1.5 text-right font-semibold ${pnlColor(t.net_pnl)}`}
                    >
                      {formatSignedInr(t.net_pnl, 0)}
                    </td>
                    <td className="px-2 py-1.5 font-sans text-slate-300">
                      {t.exit_reason}
                    </td>
                    <td className="px-3 py-1.5 font-sans text-[11px] text-slate-400">
                      {t.legs_summary}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </section>
  );
}
