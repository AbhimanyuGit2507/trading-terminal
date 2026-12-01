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
import { formatInr, formatSignedInr } from "@/lib/format";
import { useMarketStore } from "@/stores/marketStore";
import { useUiStore } from "@/stores/uiStore";

const WEEKDAY_LABELS = [
  { idx: 0, label: "Mon" },
  { idx: 1, label: "Tue" },
  { idx: 2, label: "Wed" },
  { idx: 3, label: "Thu" },
  { idx: 4, label: "Fri" },
];

export function BacktestPanel() {
  const defaultSymbol = useMarketStore((s) => s.symbol);
  const openIngestPrompt = useUiStore((s) => s.openIngestPrompt);
  const activeDrawer = useUiStore((s) => s.activeDrawer);

  const [symbol, setSymbol] = useState<IndexSymbol>(defaultSymbol);
  const [fromDate, setFromDate] = useState("2026-11-18");
  const [toDate, setToDate] = useState("2026-11-27");
  const [cachedMinDate, setCachedMinDate] = useState<string | null>(null);
  const [cachedMaxDate, setCachedMaxDate] = useState<string | null>(null);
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
  const [includeCharges, setIncludeCharges] = useState(false);

  const [legRules, setLegRules] = useState<BacktestLegRule[]>([
    {
      option_type: "CE",
      side: "SELL",
      lots: 1,
      strike_selection: "ATM_OFFSET",
      strike_offset: 0,
      target_value: 0,
      stop_loss_pct: 25,
      target_pct: null,
      trail_sl_pct: null,
    },
    {
      option_type: "PE",
      side: "SELL",
      lots: 1,
      strike_selection: "ATM_OFFSET",
      strike_offset: 0,
      target_value: 0,
      stop_loss_pct: 25,
      target_pct: null,
      trail_sl_pct: null,
    },
  ]);

  const [availableRange, setAvailableRange] = useState<string>("");
  const [isRunning, setIsRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<BacktestRunResponse | null>(null);

  const chartElRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const seededDatesForSymbolRef = useRef<string>("");

  useEffect(() => {
    if (activeDrawer !== null) return;
    void getAvailableSimulatorDates(symbol)
      .then((res) => {
        setCachedDates(res.dates);
        setCachedMinDate(res.min_date ?? null);
        setCachedMaxDate(res.max_date ?? null);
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
          setAvailableRange("No local historical data cached yet");
        }
      })
      .catch(() => setAvailableRange("Unable to check local Parquet dates"));
  }, [symbol, activeDrawer]);

  useEffect(() => {
    if (!chartElRef.current) return;
    const chart =
      chartRef.current ??
      echarts.init(chartElRef.current, undefined, { renderer: "canvas" });
    chartRef.current = chart;
    const onResize = () => chart.resize();
    window.addEventListener("resize", onResize);
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => chart.resize())
        : null;
    ro?.observe(chartElRef.current);
    return () => {
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
      if (chartRef.current) {
        chartRef.current.dispose();
        chartRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!chartRef.current) return;
    const pts = result?.equity_curve ?? [];
    if (pts.length === 0) {
      chartRef.current.clear();
      return;
    }

    chartRef.current.setOption(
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
              Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(0)}k` : `${v}`,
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
  }, [result]);

  const handleRunBacktest = async (e: React.FormEvent) => {
    e.preventDefault();
    if (legRules.length === 0) return;

    const outOfCache =
      cachedDates.length === 0 ||
      (cachedMinDate !== null && fromDate < cachedMinDate) ||
      (cachedMaxDate !== null && toDate > cachedMaxDate);

    if (outOfCache) {
      const missEnd =
        cachedMinDate && fromDate < cachedMinDate
          ? new Date(Date.parse(`${cachedMinDate}T00:00:00Z`) - 86_400_000)
              .toISOString()
              .slice(0, 10)
          : toDate;
      openIngestPrompt({
        symbol,
        fromDate,
        toDate: missEnd >= fromDate ? missEnd : toDate,
        reason:
          cachedDates.length === 0
            ? `No local historical Parquet data for ${symbol}. Download from DhanHQ to run this backtest.`
            : `Requested backtest (${fromDate} to ${toDate}) goes beyond cached ${symbol} data (${cachedMinDate} to ${cachedMaxDate}). Download missing range from DhanHQ?`,
      });
      return;
    }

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
    if (preset === "straddle") {
      setLegRules([
        {
          option_type: "CE",
          side: "SELL",
          lots: 1,
          strike_selection: "ATM_OFFSET",
          strike_offset: 0,
          target_value: 0,
          stop_loss_pct: 25,
          target_pct: null,
          trail_sl_pct: null,
        },
        {
          option_type: "PE",
          side: "SELL",
          lots: 1,
          strike_selection: "ATM_OFFSET",
          strike_offset: 0,
          target_value: 0,
          stop_loss_pct: 25,
          target_pct: null,
          trail_sl_pct: null,
        },
      ]);
    } else if (preset === "strangle") {
      setLegRules([
        {
          option_type: "CE",
          side: "SELL",
          lots: 1,
          strike_selection: "ATM_OFFSET",
          strike_offset: 4,
          target_value: 0,
          stop_loss_pct: 30,
          target_pct: null,
          trail_sl_pct: null,
        },
        {
          option_type: "PE",
          side: "SELL",
          lots: 1,
          strike_selection: "ATM_OFFSET",
          strike_offset: -4,
          target_value: 0,
          stop_loss_pct: 30,
          target_pct: null,
          trail_sl_pct: null,
        },
      ]);
    } else {
      setLegRules([
        {
          option_type: "CE",
          side: "SELL",
          lots: 1,
          strike_selection: "ATM_OFFSET",
          strike_offset: 0,
          target_value: 0,
          stop_loss_pct: null,
          target_pct: null,
          trail_sl_pct: null,
        },
        {
          option_type: "PE",
          side: "SELL",
          lots: 1,
          strike_selection: "ATM_OFFSET",
          strike_offset: 0,
          target_value: 0,
          stop_loss_pct: null,
          target_pct: null,
          trail_sl_pct: null,
        },
        {
          option_type: "CE",
          side: "BUY",
          lots: 1,
          strike_selection: "ATM_OFFSET",
          strike_offset: 4,
          target_value: 0,
          stop_loss_pct: null,
          target_pct: null,
          trail_sl_pct: null,
        },
        {
          option_type: "PE",
          side: "BUY",
          lots: 1,
          strike_selection: "ATM_OFFSET",
          strike_offset: -4,
          target_value: 0,
          stop_loss_pct: null,
          target_pct: null,
          trail_sl_pct: null,
        },
      ]);
    }
  };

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
              Systematic Options Backtester (DuckDB 1-Min Replay)
            </h1>
            <p className="mt-0.5 text-[11px] text-slate-400">
              Parquet Inventory: <span className="text-slate-200">{availableRange}</span>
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
                {
                  option_type: "CE",
                  side: "SELL",
                  lots: 1,
                  strike_selection: "ATM_OFFSET",
                  strike_offset: 0,
                  target_value: 0,
                  stop_loss_pct: 25,
                  target_pct: null,
                  trail_sl_pct: null,
                },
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
          <div className="overflow-hidden rounded-xl border border-slate-800 bg-[#111827]">
            <div className="h-[300px] w-full">
              <div ref={chartElRef} className="h-full w-full" />
            </div>
          </div>

          {/* Trade-by-Trade Table */}
          <div className="max-h-[340px] overflow-auto rounded-xl border border-slate-800 bg-[#111827]">
            {result.trades.length === 0 ? (
              <div className="p-8 text-center text-xs text-slate-400">
                No matching trading days found in Parquet for {symbol} between{" "}
                {fromDate} and {toDate}. Download expired options history from
                DhanHQ first.
              </div>
            ) : (
              <table className="w-full border-collapse text-xs">
                <thead className="sticky top-0 bg-[#0e1523] text-[10px] uppercase tracking-wider text-slate-400">
                  <tr className="border-b border-slate-800">
                    <th className="px-3 py-2 text-left">Trade Date</th>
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
                  {result.trades.map((t) => (
                    <tr key={t.trade_date} className="hover:bg-slate-800/40">
                      <td className="px-3 py-1.5 text-slate-100">
                        {t.trade_date}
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

