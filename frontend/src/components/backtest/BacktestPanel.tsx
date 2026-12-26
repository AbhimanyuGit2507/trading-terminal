"use client";

import * as echarts from "echarts";
import {
  Calendar,
  Play,
  Plus,
  Trash2,
  TrendingUp,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { getAvailableSimulatorDates, runBacktest } from "@/lib/api/client";
import type {
  BacktestLegRule,
  BacktestRunResponse,
  IndexSymbol,
} from "@/lib/api/types";
import { formatInr, formatSignedInr, getIstDateStr, shiftIstDateStr } from "@/lib/format";
import { useMarketStore } from "@/stores/marketStore";
import { useUiStore } from "@/stores/uiStore";

const WEEKDAY_LABELS = [
  { idx: 0, label: "Mon" },
  { idx: 1, label: "Tue" },
  { idx: 2, label: "Wed" },
  { idx: 3, label: "Thu" },
  { idx: 4, label: "Fri" },
];

function legRule(
  option_type: "CE" | "PE",
  side: "BUY" | "SELL",
  strike_offset: number,
  stop_loss_pct: number | null = null
): BacktestLegRule {
  return {
    option_type,
    side,
    lots: 1,
    strike_selection: "ATM_OFFSET",
    strike_offset,
    target_value: 0,
    stop_loss_pct,
    target_pct: null,
    trail_sl_pct: null,
    wait_trade_pct: null,
    reentry: "NONE",
    max_reentries: 1,
  };
}

const FIELD =
  "w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-[11px] text-slate-100";
const FIELD_LABEL = "mb-1 block text-[10px] font-semibold uppercase text-slate-400";

const FILTERS = [
  {
    label: "India VIX",
    low: "vix_min",
    high: "vix_max",
    title: "Trade only when India VIX closed in this range the day before. Needs the NSE download under Automation.",
  },
  {
    label: "Opening gap %",
    low: "gap_min_pct",
    high: "gap_max_pct",
    title: "Trade only when the index opened this far from the previous close, up or down.",
  },
] as const;

export function BacktestPanel() {
  const defaultSymbol = useMarketStore((s) => s.symbol);
  const openIngestPrompt = useUiStore((s) => s.openIngestPrompt);
  const activeDrawer = useUiStore((s) => s.activeDrawer);

  const [symbol, setSymbol] = useState<IndexSymbol>(defaultSymbol);
  const [fromDate, setFromDate] = useState(() => shiftIstDateStr(getIstDateStr(), -30));
  const [toDate, setToDate] = useState(() => getIstDateStr());
  const [cachedDates, setCachedDates] = useState<string[]>([]);
  const [entryTime, setEntryTime] = useState("09:20");
  const [exitTime, setExitTime] = useState("15:20");
  const [strategyType, setStrategyType] = useState<
    "intraday" | "btst" | "positional"
  >("intraday");
  const [weekdays, setWeekdays] = useState<number[]>([0, 1, 2, 3, 4]);
  const [expiryOnly, setExpiryOnly] = useState(false);
  const [overallSl, setOverallSl] = useState<string>("");
  const [overallTgt, setOverallTgt] = useState<string>("");
  const [includeCharges, setIncludeCharges] = useState(true);

  const [expiryRule, setExpiryRule] = useState<"CURRENT" | "NEXT" | "MONTHLY">("CURRENT");
  const [daysToExpiry, setDaysToExpiry] = useState("");
  const [slippagePct, setSlippagePct] = useState("0.5");
  const [moveSlToCost, setMoveSlToCost] = useState(false);
  const [lockTrigger, setLockTrigger] = useState("");
  const [lockFloor, setLockFloor] = useState("");
  const [allowModelled, setAllowModelled] = useState(false);
  const [filters, setFilters] = useState({ vix_min: "", vix_max: "", gap_min_pct: "", gap_max_pct: "" });

  const [legRules, setLegRules] = useState<BacktestLegRule[]>([
    legRule("CE", "SELL", 0, 25),
    legRule("PE", "SELL", 0, 25),
  ]);

  const [availableRange, setAvailableRange] = useState<string>("");
  const [isRunning, setIsRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BacktestRunResponse | null>(null);

  const chartElRef = useRef<HTMLDivElement | null>(null);
  const seededDatesForSymbolRef = useRef<string>("");

  useEffect(() => {
    if (activeDrawer !== null) return;
    void getAvailableSimulatorDates(symbol)
      .then((res) => {
        setCachedDates(res.dates);
        if (res.min_date && res.max_date) {
          if (seededDatesForSymbolRef.current !== symbol) {
            seededDatesForSymbolRef.current = symbol;
            setFromDate(res.min_date);
            setToDate(res.max_date);
          }
          setAvailableRange(
            `${res.dates.length} day(s): ${res.min_date} to ${res.max_date}`
          );
        } else {
          setAvailableRange("none yet");
        }
      })
      .catch(() => setAvailableRange("could not be checked"));
  }, [symbol, activeDrawer]);

  // The chart's box only exists once there is a result, so the chart is made with it.
  useEffect(() => {
    const el = chartElRef.current;
    const pts = result?.equity_curve ?? [];
    if (!el || pts.length === 0) return;
    const chart = echarts.init(el, undefined, { renderer: "canvas" });
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(el);

    chart.setOption(
      {
        backgroundColor: "#0b0f17",
        animation: false,
        grid: { left: 60, right: 24, top: 34, bottom: 44 },
        toolbox: {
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
          axisLabel: { color: "#94a3b8", fontSize: 10 },
          axisLine: { lineStyle: { color: "#334155" } },
        },
        yAxis: {
          type: "value",
          axisLabel: {
            color: "#94a3b8",
            fontSize: 10,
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
  }, [result]);

  const handleRunBacktest = async (e: React.FormEvent) => {
    e.preventDefault();
    if (legRules.length === 0) return;

    if (fromDate > toDate) {
      setError("The From date is after the To date.");
      return;
    }
    // Run on the stored days in the range; only ask to download when there are none at all.
    if (!cachedDates.some((d) => d >= fromDate && d <= toDate)) {
      openIngestPrompt({
        symbol,
        fromDate,
        toDate,
        reason: `No market data is stored for ${symbol} between ${fromDate} and ${toDate}. Download it from Dhan to run this backtest.`,
      });
      return;
    }

    const dte = daysToExpiry
      .split(",")
      .map((v) => v.trim())
      .filter((v) => /^\d+$/.test(v))
      .map(Number);
    setIsRunning(true);
    setError(null);
    try {
      const res = await runBacktest({
        symbol,
        from_date: fromDate,
        to_date: toDate,
        entry_time: entryTime,
        exit_time: exitTime,
        strategy_type: strategyType,
        weekdays,
        expiry_only: expiryOnly,
        overall_sl_inr: overallSl ? Number(overallSl) : null,
        overall_target_inr: overallTgt ? Number(overallTgt) : null,
        include_charges: includeCharges,
        expiry_rule: expiryRule,
        days_to_expiry: dte.length > 0 ? dte : null,
        slippage_pct: Math.max(0, Number(slippagePct) || 0),
        move_sl_to_cost: moveSlToCost,
        lock_profit_trigger_inr: Number(lockTrigger) > 0 ? Number(lockTrigger) : null,
        lock_profit_floor_inr: Math.max(0, Number(lockFloor) || 0),
        allow_modelled: allowModelled,
        ...Object.fromEntries(
          Object.entries(filters).map(([key, text]) => [key, text.trim() === "" ? null : Number(text)])
        ),
        legs: legRules,
      });
      setResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Backtest execution failed");
    } finally {
      setIsRunning(false);
    }
  };

  const toggleWeekday = (dayIdx: number) => {
    setWeekdays((prev) =>
      prev.includes(dayIdx)
        ? prev.filter((d) => d !== dayIdx)
        : [...prev, dayIdx].sort((a, b) => a - b)
    );
  };

  const applyRulePreset = (preset: "straddle" | "strangle" | "iron_fly") => {
    const legs: Record<typeof preset, BacktestLegRule[]> = {
      straddle: [legRule("CE", "SELL", 0, 25), legRule("PE", "SELL", 0, 25)],
      strangle: [legRule("CE", "SELL", 4, 30), legRule("PE", "SELL", -4, 30)],
      iron_fly: [
        legRule("CE", "SELL", 0),
        legRule("PE", "SELL", 0),
        legRule("CE", "BUY", 4),
        legRule("PE", "BUY", -4),
      ],
    };
    setLegRules(legs[preset]);
  };

  const downloadCsv = () => {
    if (!result) return;
    const header =
      "Entry date,Entry time,Exit date,Exit time,Expiry,Spot entry,Spot exit,Gross P&L,Charges,Net P&L,Reason,Estimated prices,Legs";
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
        t.estimated ? "yes" : "no",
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
  };

  const patchRule = (idx: number, patch: Partial<BacktestLegRule>) =>
    setLegRules((prev) => prev.map((r, i) => (i === idx ? { ...r, ...patch } : r)));

  return (
    <div className="space-y-3">
      {/* Rule Builder Card */}
      <form
        onSubmit={(e) => void handleRunBacktest(e)}
        className="rounded-xl border border-slate-800 bg-[#111827] p-4 shadow-lg"
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
          <div>
            <h1 className="flex items-center gap-2 text-sm font-bold text-white">
              <TrendingUp className="h-4 w-4 text-blue-400" />
              Options Backtester
            </h1>
            <p className="mt-0.5 text-[11px] text-slate-400">
              Stored market data: <span className="text-slate-200">{availableRange}</span>
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <button
              type="button"
              onClick={() => applyRulePreset("straddle")}
              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-200 hover:border-blue-500/50"
            >
              ATM Short Straddle
            </button>
            <button
              type="button"
              onClick={() => applyRulePreset("strangle")}
              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-200 hover:border-blue-500/50"
            >
              OTM Short Strangle
            </button>
            <button
              type="button"
              onClick={() => applyRulePreset("iron_fly")}
              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-200 hover:border-blue-500/50"
            >
              Iron Fly
            </button>
          </div>
        </div>

        {/* Parameters Row */}
        <div className="grid gap-3 text-xs sm:grid-cols-3 lg:grid-cols-7">
          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase text-slate-400">
              Index
            </label>
            <select
              value={symbol}
              onChange={(e) => setSymbol(e.target.value as IndexSymbol)}
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-slate-100"
            >
              <option value="NIFTY">NIFTY</option>
              <option value="BANKNIFTY">BANKNIFTY</option>
              <option value="FINNIFTY">FINNIFTY</option>
              <option value="SENSEX">SENSEX</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase text-slate-400">
              Type
            </label>
            <select
              value={strategyType}
              onChange={(e) =>
                setStrategyType(
                  e.target.value as "intraday" | "btst" | "positional"
                )
              }
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-slate-100"
            >
              <option value="intraday">Intraday</option>
              <option value="btst">BTST</option>
              <option value="positional">Positional</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase text-slate-400">
              From Date
            </label>
            <input
              type="date"
              value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-slate-100"
            />
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase text-slate-400">
              To Date
            </label>
            <input
              type="date"
              value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-slate-100"
            />
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase text-slate-400">
              Entry / Exit IST
            </label>
            <div className="flex items-center gap-1">
              <input
                type="time"
                value={entryTime}
                onChange={(e) => setEntryTime(e.target.value)}
                className="w-1/2 rounded border border-slate-700 bg-slate-900 px-1.5 py-1.5 font-mono text-[11px] text-slate-100"
              />
              <input
                type="time"
                value={exitTime}
                onChange={(e) => setExitTime(e.target.value)}
                className="w-1/2 rounded border border-slate-700 bg-slate-900 px-1.5 py-1.5 font-mono text-[11px] text-slate-100"
              />
            </div>
          </div>

          <div>
            <label className="mb-1 block text-[10px] font-semibold uppercase text-slate-400">
              Overall SL / Tgt ₹
            </label>
            <div className="flex items-center gap-1">
              <input
                type="number"
                placeholder="SL ₹"
                value={overallSl}
                onChange={(e) => setOverallSl(e.target.value)}
                className="w-1/2 rounded border border-slate-700 bg-slate-900 px-1.5 py-1.5 font-mono text-[11px] text-rose-300"
              />
              <input
                type="number"
                placeholder="Tgt ₹"
                value={overallTgt}
                onChange={(e) => setOverallTgt(e.target.value)}
                className="w-1/2 rounded border border-slate-700 bg-slate-900 px-1.5 py-1.5 font-mono text-[11px] text-emerald-300"
              />
            </div>
          </div>

          <div className="flex flex-col justify-end gap-1.5">
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
              <input
                type="checkbox"
                checked={expiryOnly}
                onChange={(e) => setExpiryOnly(e.target.checked)}
                className="accent-blue-500"
              />
              Expiry Days Only
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
              <input
                type="checkbox"
                checked={includeCharges}
                onChange={(e) => setIncludeCharges(e.target.checked)}
                className="accent-blue-500"
              />
              Include Charges
            </label>
          </div>
        </div>

        {/* Expiry, cost and exit options */}
        <div className="mt-3 grid grid-cols-2 gap-3 border-t border-slate-800 pt-3 text-xs sm:grid-cols-3 lg:grid-cols-6">
          <label>
            <span className={FIELD_LABEL}>Expiry</span>
            <select
              value={expiryRule}
              onChange={(e) => setExpiryRule(e.target.value as typeof expiryRule)}
              className={FIELD}
            >
              <option value="CURRENT">Nearest</option>
              <option value="NEXT">Next after nearest</option>
              <option value="MONTHLY">Monthly</option>
            </select>
          </label>
          <label>
            <span className={FIELD_LABEL}>Days to expiry</span>
            <input
              type="text"
              placeholder="Any, or 0,1,2"
              title="Trade only on days this many trading days before expiry. 0 is expiry day."
              value={daysToExpiry}
              onChange={(e) => setDaysToExpiry(e.target.value)}
              className={FIELD}
            />
          </label>
          {FILTERS.map(({ label, low, high, title }) => (
            <div key={low} role="group" aria-label={label}>
              <span className={FIELD_LABEL}>{label}</span>
              <div className="flex items-center gap-1">
                {([low, high] as const).map((key, i) => (
                  <input
                    key={key}
                    type="number"
                    min={0}
                    step={0.1}
                    aria-label={`${label}, ${i === 0 ? "lowest" : "highest"}`}
                    placeholder={i === 0 ? "from" : "to"}
                    title={title}
                    value={filters[key]}
                    onChange={(e) => setFilters((f) => ({ ...f, [key]: e.target.value }))}
                    className={`${FIELD} min-w-0`}
                  />
                ))}
              </div>
            </div>
          ))}
          <label>
            <span className={FIELD_LABEL}>Slippage %</span>
            <input
              type="number"
              min={0}
              step={0.1}
              title="How much worse than the recorded price each trade fills"
              value={slippagePct}
              onChange={(e) => setSlippagePct(e.target.value)}
              className={FIELD}
            />
          </label>
          <label>
            <span className={FIELD_LABEL}>Lock profit after ₹</span>
            <input
              type="number"
              min={0}
              placeholder="Off"
              title="Once the day's profit reaches this, exit if it falls back to the amount in the next box"
              value={lockTrigger}
              onChange={(e) => setLockTrigger(e.target.value)}
              className={FIELD}
            />
          </label>
          <label>
            <span className={FIELD_LABEL}>Locked profit ₹</span>
            <input
              type="number"
              min={0}
              placeholder="0"
              value={lockFloor}
              onChange={(e) => setLockFloor(e.target.value)}
              className={FIELD}
            />
          </label>
          <div className="flex flex-col justify-end gap-1.5 text-[11px] text-slate-300">
            <label
              className="inline-flex cursor-pointer items-center gap-1.5"
              title="When one leg hits its stop, move the other legs' stops to their entry price"
            >
              <input
                type="checkbox"
                checked={moveSlToCost}
                onChange={(e) => setMoveSlToCost(e.target.checked)}
                className="accent-blue-500"
              />
              Move SL to cost
            </label>
            <label
              className="inline-flex cursor-pointer items-center gap-1.5"
              title="Fill gaps in recorded prices with calculated ones. Results are then only a rough guide."
            >
              <input
                type="checkbox"
                checked={allowModelled}
                onChange={(e) => setAllowModelled(e.target.checked)}
                className="accent-blue-500"
              />
              Allow estimated prices
            </label>
          </div>
        </div>

        {/* Weekdays Filter */}
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-3">
          <div className="flex items-center gap-1.5">
            <Calendar className="h-3.5 w-3.5 text-slate-400" />
            <span className="text-[11px] text-slate-400">Weekdays:</span>
            {WEEKDAY_LABELS.map((d) => (
              <button
                key={d.idx}
                type="button"
                onClick={() => toggleWeekday(d.idx)}
                className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                  weekdays.includes(d.idx)
                    ? "bg-blue-600 text-white"
                    : "border border-slate-700 bg-slate-900 text-slate-400"
                }`}
              >
                {d.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() =>
              setLegRules((prev) => [
                ...prev,
                legRule("CE", "SELL", 0, 25),
              ])
            }
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:border-blue-500/50"
          >
            <Plus className="h-3.5 w-3.5" />
            Add Leg Rule
          </button>
        </div>

        {/* Leg Rules Table */}
        <div className="mt-3 overflow-x-auto">
          <table className="w-full border-collapse text-xs">
            <thead className="bg-[#0e1523] text-[10px] uppercase tracking-wider text-slate-400">
              <tr className="border-b border-slate-800">
                <th className="px-2 py-1.5 text-left">Side</th>
                <th className="px-2 py-1.5 text-left">Type</th>
                <th className="px-2 py-1.5 text-left">Lots</th>
                <th className="px-2 py-1.5 text-left">Strike Selection</th>
                <th className="px-2 py-1.5 text-left">Offset / Target</th>
                <th className="px-2 py-1.5 text-left">SL %</th>
                <th className="px-2 py-1.5 text-left">Tgt %</th>
                <th className="px-2 py-1.5 text-left">Trail %</th>
                <th
                  className="px-2 py-1.5 text-left"
                  title="Wait and trade: enter only after the premium moves this much. 10 = up 10%, -10 = down 10%."
                >
                  Wait %
                </th>
                <th
                  className="px-2 py-1.5 text-left"
                  title="What to do after this leg's stop loss is hit"
                >
                  Re-entry after SL
                </th>
                <th className="px-2 py-1.5 text-right">Remove</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {legRules.map((rule, idx) => (
                <tr key={idx}>
                  <td className="px-2 py-1.5">
                    <select
                      value={rule.side}
                      onChange={(e) =>
                        setLegRules((prev) =>
                          prev.map((r, i) =>
                            i === idx
                              ? { ...r, side: e.target.value as "BUY" | "SELL" }
                              : r
                          )
                        )
                      }
                      className={`rounded border px-2 py-1 font-semibold ${
                        rule.side === "BUY"
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                          : "border-rose-500/40 bg-rose-500/15 text-rose-300"
                      }`}
                    >
                      <option value="SELL">SELL</option>
                      <option value="BUY">BUY</option>
                    </select>
                  </td>
                  <td className="px-2 py-1.5">
                    <select
                      value={rule.option_type}
                      onChange={(e) =>
                        setLegRules((prev) =>
                          prev.map((r, i) =>
                            i === idx
                              ? {
                                  ...r,
                                  option_type: e.target.value as "CE" | "PE",
                                }
                              : r
                          )
                        )
                      }
                      className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                    >
                      <option value="CE">CE</option>
                      <option value="PE">PE</option>
                    </select>
                  </td>
                  <td className="px-2 py-1.5">
                    <input
                      type="number"
                      min={1}
                      max={500}
                      value={rule.lots}
                      onChange={(e) =>
                        setLegRules((prev) =>
                          prev.map((r, i) =>
                            i === idx
                              ? { ...r, lots: Math.max(1, Number(e.target.value) || 1) }
                              : r
                          )
                        )
                      }
                      className="w-16 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
                    />
                  </td>
                  <td className="px-2 py-1.5">
                    <select
                      value={rule.strike_selection}
                      onChange={(e) =>
                        setLegRules((prev) =>
                          prev.map((r, i) =>
                            i === idx
                              ? {
                                  ...r,
                                  strike_selection: e.target.value as
                                    | "ATM_OFFSET"
                                    | "PREMIUM"
                                    | "DELTA",
                                }
                              : r
                          )
                        )
                      }
                      className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                    >
                      <option value="ATM_OFFSET">ATM Step Offset</option>
                      <option value="PREMIUM">Closest Premium (₹)</option>
                      <option value="DELTA">Closest |Delta|</option>
                    </select>
                  </td>
                  <td className="px-2 py-1.5">
                    {rule.strike_selection === "ATM_OFFSET" ? (
                      <input
                        type="number"
                        step={1}
                        value={rule.strike_offset}
                        onChange={(e) =>
                          setLegRules((prev) =>
                            prev.map((r, i) =>
                              i === idx
                                ? { ...r, strike_offset: Number(e.target.value) || 0 }
                                : r
                            )
                          )
                        }
                        className="w-20 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
                        title="Multiple of strike step (0 = ATM)"
                      />
                    ) : (
                      <input
                        type="number"
                        step={rule.strike_selection === "DELTA" ? 0.05 : 5}
                        value={rule.target_value}
                        onChange={(e) =>
                          setLegRules((prev) =>
                            prev.map((r, i) =>
                              i === idx
                                ? { ...r, target_value: Number(e.target.value) || 0 }
                                : r
                            )
                          )
                        }
                        className="w-20 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
                      />
                    )}
                  </td>
                  <td className="px-2 py-1.5">
                    <input
                      type="number"
                      placeholder="None"
                      value={rule.stop_loss_pct ?? ""}
                      onChange={(e) =>
                        setLegRules((prev) =>
                          prev.map((r, i) =>
                            i === idx
                              ? {
                                  ...r,
                                  stop_loss_pct: e.target.value
                                    ? Number(e.target.value)
                                    : null,
                                }
                              : r
                          )
                        )
                      }
                      className="w-16 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-rose-300"
                    />
                  </td>
                  <td className="px-2 py-1.5">
                    <input
                      type="number"
                      placeholder="None"
                      value={rule.target_pct ?? ""}
                      onChange={(e) =>
                        setLegRules((prev) =>
                          prev.map((r, i) =>
                            i === idx
                              ? {
                                  ...r,
                                  target_pct: e.target.value
                                    ? Number(e.target.value)
                                    : null,
                                }
                              : r
                          )
                        )
                      }
                      className="w-16 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-emerald-300"
                    />
                  </td>
                  <td className="px-2 py-1.5">
                    <input
                      type="number"
                      placeholder="None"
                      value={rule.trail_sl_pct ?? ""}
                      onChange={(e) =>
                        setLegRules((prev) =>
                          prev.map((r, i) =>
                            i === idx
                              ? {
                                  ...r,
                                  trail_sl_pct: e.target.value
                                    ? Number(e.target.value)
                                    : null,
                                }
                              : r
                          )
                        )
                      }
                      className="w-16 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-amber-300"
                    />
                  </td>
                  <td className="px-2 py-1.5">
                    <input
                      type="number"
                      step={1}
                      min={-90}
                      aria-label="Wait and trade percent"
                      placeholder="None"
                      value={rule.wait_trade_pct ?? ""}
                      onChange={(e) =>
                        patchRule(idx, {
                          wait_trade_pct: e.target.value ? Number(e.target.value) : null,
                        })
                      }
                      className="w-16 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-slate-100"
                    />
                  </td>
                  <td className="whitespace-nowrap px-2 py-1.5">
                    <select
                      aria-label="Re-entry after stop loss"
                      value={rule.reentry ?? "NONE"}
                      disabled={!rule.stop_loss_pct && !rule.trail_sl_pct}
                      onChange={(e) =>
                        patchRule(idx, {
                          reentry: e.target.value as NonNullable<BacktestLegRule["reentry"]>,
                        })
                      }
                      className="rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-slate-100 disabled:opacity-40"
                    >
                      <option value="NONE">No</option>
                      <option value="COST">At entry price</option>
                      <option value="ASAP">Right away, new strike</option>
                    </select>
                    {rule.reentry && rule.reentry !== "NONE" && (
                      <input
                        type="number"
                        min={1}
                        max={10}
                        aria-label="Maximum re-entries"
                        title="Maximum re-entries"
                        value={rule.max_reentries ?? 1}
                        onChange={(e) =>
                          patchRule(idx, {
                            max_reentries: Math.min(10, Math.max(1, Math.trunc(Number(e.target.value)) || 1)),
                          })
                        }
                        className="ml-1 w-12 rounded border border-slate-700 bg-slate-900 px-1.5 py-1 font-mono text-slate-100"
                      />
                    )}
                  </td>
                  <td className="px-2 py-1.5 text-right">
                    <button
                      type="button"
                      disabled={legRules.length <= 1}
                      onClick={() =>
                        setLegRules((prev) => prev.filter((_, i) => i !== idx))
                      }
                      className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-rose-400 disabled:opacity-30"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="mt-3 flex items-center justify-end gap-3 border-t border-slate-800 pt-3">
          {error && <span className="text-xs text-rose-400">{error}</span>}
          <button
            type="submit"
            disabled={isRunning || legRules.length === 0}
            className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-1.5 text-xs font-bold text-white hover:bg-blue-500 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {isRunning ? "Running Backtest…" : "Start Backtest"}
          </button>
        </div>
      </form>

      {/* Results Section */}
      {result && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-[#111827] px-3 py-2 text-[11px] text-slate-300">
            <span>
              {result.days_tested} day(s) tested on an estimated capital of{" "}
              {formatInr(result.estimated_capital, 0)}
              {Object.entries(result.skipped_days ?? {}).map(
                ([reason, count]) => ` · ${count} skipped: ${reason}`
              )}
              {(result.filtered_days ?? 0) > 0 && ` · ${result.filtered_days} left out by your VIX and gap filters`}
            </span>
            <button
              type="button"
              onClick={downloadCsv}
              disabled={result.trades.length === 0}
              className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 font-medium text-slate-200 hover:border-blue-500/50 disabled:opacity-40"
            >
              Download CSV
            </button>
          </div>
          {(result.warnings ?? []).map((w) => (
            <p
              key={w}
              className="rounded-lg border border-amber-500/40 bg-amber-950/40 px-3 py-2 text-[11px] text-amber-200"
            >
              {w}
            </p>
          ))}

          {/* KPI Ribbon */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
            {[
              {
                label: "Total P&L",
                value: formatSignedInr(result.total_pnl, 0),
                cls:
                  result.total_pnl >= 0 ? "text-emerald-400" : "text-rose-400",
              },
              {
                label: "ROI %",
                value: `${result.roi_pct >= 0 ? "+" : ""}${result.roi_pct.toFixed(2)}%`,
                cls: result.roi_pct >= 0 ? "text-emerald-400" : "text-rose-400",
              },
              {
                label: "Win Rate",
                value: `${result.win_rate_pct.toFixed(1)}%`,
                cls: "text-slate-100",
              },
              {
                label: "Trades (W/L)",
                value: `${result.total_trades} (${result.winning_trades}/${result.losing_trades})`,
                cls: "text-slate-100",
              },
              {
                label: "Max Drawdown",
                value: formatInr(-Math.abs(result.max_drawdown), 0),
                cls: "text-rose-400",
              },
              {
                label: "Expectancy",
                value: formatSignedInr(result.expectancy, 0),
                cls:
                  result.expectancy >= 0 ? "text-emerald-400" : "text-rose-400",
              },
              {
                label: "Avg Win / Loss",
                value: `${formatInr(result.avg_profit, 0)} / ${formatInr(result.avg_loss, 0)}`,
                cls: "text-slate-200",
              },
              {
                label: "Streaks (W / L)",
                value: `${result.max_win_streak}W / ${result.max_loss_streak}L`,
                cls: "text-slate-200",
              },
            ].map((k) => (
              <div
                key={k.label}
                className="rounded-lg border border-slate-800 bg-[#111827] px-3 py-2"
              >
                <div className="text-[10px] font-semibold uppercase text-slate-400">
                  {k.label}
                </div>
                <div className={`mt-0.5 font-mono text-xs font-bold ${k.cls}`}>
                  {k.value}
                </div>
              </div>
            ))}
          </div>

          {/* Equity Curve Chart */}
          <div
            hidden={result.equity_curve.length === 0}
            className="overflow-hidden rounded-xl border border-slate-800 bg-[#111827]"
          >
            <div className="h-[300px] w-full">
              <div ref={chartElRef} className="h-full w-full" />
            </div>
          </div>

          {/* Trade-by-Trade Table */}
          <div className="max-h-[340px] overflow-auto rounded-xl border border-slate-800 bg-[#111827]">
            {result.trades.length === 0 ? (
              <div className="p-8 text-center text-xs text-slate-400">
                No trades between {result.from_date} and {result.to_date}. The reasons for skipped
                days are listed above.
              </div>
            ) : (
              <table className="w-full border-collapse text-xs">
                <thead className="sticky top-0 bg-[#0e1523] text-[10px] uppercase tracking-wider text-slate-400">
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
                        {t.trade_date} {t.entry_time}
                        <span className="text-slate-500">
                          {" "}
                          →{" "}
                          {t.exit_date && t.exit_date !== t.trade_date ? `${t.exit_date} ` : ""}
                          {t.exit_time}
                        </span>
                        {t.estimated && (
                          <span
                            title="Some prices in this trade were calculated, not recorded"
                            className="ml-1 rounded bg-amber-500/15 px-1 font-sans text-[9px] text-amber-300"
                          >
                            estimated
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
                        className={`px-2 py-1.5 text-right font-semibold ${
                          t.net_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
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
            )}
          </div>
        </div>
      )}
    </div>
  );
}

