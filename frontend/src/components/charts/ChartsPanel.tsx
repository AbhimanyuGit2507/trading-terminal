"use client";

import * as echarts from "@/lib/echarts";
import {
  Activity,
  BarChart3,
  RefreshCw,
  TrendingUp,
} from "lucide-react";
import { DatePicker } from "@/components/ui/DatePicker";
import { useCallback, useEffect, useRef, useState } from "react";
import { getAvailableSimulatorDates, getOiProfile, getRollingStraddle } from "@/lib/api/client";
import type { OiProfileResponse, RollingStraddleResponse } from "@/lib/api/types";
import { formatCompactOi, formatDay, getIstDateStr } from "@/lib/format";
import { NO_PRICE, showPrice } from "@/lib/prices";
import { useMarketStore } from "@/stores/marketStore";
import { type ChartsSubTab, useUiStore } from "@/stores/uiStore";

function toIstDateStr(iso?: string | null): string {
  const ms = iso ? Date.parse(iso) : Date.now();
  const safeDate = Number.isNaN(ms) ? new Date() : new Date(ms);
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(safeDate);
}

/** One line that can be paged through, ending before the zoom buttons on the right. */
const LEGEND = { type: "scroll" as const, top: 4, left: 8, right: 80, itemWidth: 18, itemGap: 8 };

export function ChartsPanel() {
  const symbol = useMarketStore((s) => s.symbol);
  const selectedChainExpiry = useMarketStore((s) => s.selectedChainExpiry);
  const asOfIso = useMarketStore((s) => s.asOfIso);

  const chartsSubTab = useUiStore((s) => s.chartsSubTab);
  const setChartsSubTab = useUiStore((s) => s.setChartsSubTab);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const openIngestPrompt = useUiStore((s) => s.openIngestPrompt);

  const [tradeDate, setTradeDate] = useState(() => toIstDateStr(asOfIso));
  const tradeDateSeededRef = useRef<boolean>(Boolean(asOfIso));
  const userPickedDateRef = useRef<boolean>(false);
  const loadReqIdRef = useRef<number>(0);
  const asOfIsoRef = useRef(asOfIso);
  asOfIsoRef.current = asOfIso;
  const asOfMinuteKey = asOfIso ? asOfIso.slice(0, 16) : "";
  const [oiMetricMode, setOiMetricMode] = useState<"oi" | "oi_change">("oi");
  const [straddle, setStraddle] = useState<RollingStraddleResponse | null>(null);
  const [oiProfile, setOiProfile] = useState<OiProfileResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [latestCachedDate, setLatestCachedDate] = useState<string | null>(null);

  const chartElRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    if (asOfIso && !tradeDateSeededRef.current && !userPickedDateRef.current) {
      tradeDateSeededRef.current = true;
      setTradeDate(toIstDateStr(asOfIso));
    }
  }, [asOfIso]);

  const loadData = useCallback(async () => {
    const reqId = ++loadReqIdRef.current;
    setLoading(true);
    setError(null);
    try {
      if (chartsSubTab === "rolling_straddle") {
        const res = await getRollingStraddle(symbol, tradeDate);
        if (loadReqIdRef.current !== reqId) return;
        setStraddle(res);
      } else {
        const res = await getOiProfile(
          symbol,
          selectedChainExpiry || undefined,
          asOfIsoRef.current || undefined
        );
        if (loadReqIdRef.current !== reqId) return;
        setOiProfile(res);
      }
    } catch (e) {
      if (loadReqIdRef.current === reqId) {
        setError(e instanceof Error ? e.message : "Failed to load chart data");
      }
    } finally {
      if (loadReqIdRef.current === reqId) {
        setLoading(false);
      }
    }
  }, [chartsSubTab, symbol, tradeDate, selectedChainExpiry, asOfMinuteKey]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    userPickedDateRef.current = false;
    void getAvailableSimulatorDates(symbol)
      .then((res) => {
        const latest = res.max_date ?? (res.dates[res.dates.length - 1] ?? null);
        setLatestCachedDate(latest);
        if (
          chartsSubTab === "rolling_straddle" &&
          latest &&
          !userPickedDateRef.current &&
          res.dates.length > 0 &&
          !res.dates.includes(tradeDate)
        ) {
          setTradeDate(latest);
        }
      })
      .catch(() => setLatestCachedDate(null));
  }, [symbol]);

  useEffect(() => {
    const onIngested = () => {
      void getAvailableSimulatorDates(symbol)
        .then((res) => {
          const latest = res.max_date ?? (res.dates[res.dates.length - 1] ?? null);
          setLatestCachedDate(latest);
          if (latest && !res.dates.includes(tradeDate)) {
            setTradeDate(latest);
          }
        })
        .catch(() => undefined);
      void loadData();
    };
    window.addEventListener("tradefastly-history-ingested", onIngested);
    return () => window.removeEventListener("tradefastly-history-ingested", onIngested);
  }, [symbol, tradeDate, loadData]);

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

    const tooltip = {
      trigger: "axis",
      backgroundColor: "#0f172a",
      borderColor: "#334155",
      textStyle: { color: "#f8fafc", fontSize: 11 },
    };

    const chartToolbox = {
      right: 10,
      top: 4,
      itemSize: 13,
      iconStyle: { borderColor: "#94a3b8" },
      emphasis: { iconStyle: { borderColor: "#2dd4bf" } },
      feature: {
        dataZoom: { yAxisIndex: "all", title: { zoom: "2D Box Zoom", back: "Undo Zoom" } },
        restore: { title: "Reset View" },
      },
    };
    const buildDataZoom = (yAxisIndex: number | number[]) => [
      { type: "inside" as const, xAxisIndex: 0, filterMode: "none" as const, zoomOnMouseWheel: true, moveOnMouseMove: true },
      {
        type: "slider" as const,
        xAxisIndex: 0,
        filterMode: "none" as const,
        height: 14,
        bottom: 4,
        borderColor: "#1e293b",
        backgroundColor: "#0f172a",
        fillerColor: "rgba(56, 189, 248, 0.16)",
        showDetail: false,
      },
      { type: "inside" as const, yAxisIndex, filterMode: "none" as const, zoomOnMouseWheel: "shift" as const, moveOnMouseMove: true },
    ];

    if (chartsSubTab === "rolling_straddle") {
      const pts = straddle?.points ?? [];
      if (pts.length === 0) {
        chartRef.current.clear();
        return;
      }
      chartRef.current.setOption(
        {
          backgroundColor: "#0b0f17",
          animation: false,
          grid: { left: 56, right: 56, top: 56, bottom: 44 },
          toolbox: chartToolbox,
          dataZoom: buildDataZoom([0, 1]),
          tooltip,
          legend: { ...LEGEND, textStyle: { color: "#94a3b8", fontSize: 11 } },
          xAxis: {
            type: "category",
            data: pts.map((p) => p.timestamp_ist.slice(11, 16)),
            axisLabel: { color: "#94a3b8", fontSize: 11 },
            axisLine: { lineStyle: { color: "#334155" } },
          },
          yAxis: [
            {
              type: "value",
              name: "Straddle ₹",
              scale: true,
              nameTextStyle: { color: "#60a5fa", fontSize: 11 },
              axisLabel: { color: "#94a3b8", fontSize: 11 },
              splitLine: { lineStyle: { color: "#1e293b" } },
            },
            {
              type: "value",
              name: `${symbol} Spot`,
              scale: true,
              nameTextStyle: { color: "#94a3b8", fontSize: 11 },
              axisLabel: { color: "#64748b", fontSize: 11 },
              splitLine: { show: false },
            },
          ],
          series: [
            {
              name: "Combined Straddle",
              type: "line",
              showSymbol: false,
              itemStyle: { color: "#3b82f6" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#3b82f6", width: 2 },
              data: pts.map((p) => p.straddle_premium),
            },
            {
              name: "VWAP",
              type: "line",
              showSymbol: false,
              itemStyle: { color: "#f59e0b" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#f59e0b", width: 1.6, type: "dotted" },
              data: pts.map((p) => p.vwap),
            },
            {
              name: `${symbol} Spot`,
              type: "line",
              yAxisIndex: 1,
              showSymbol: false,
              itemStyle: { color: "#94a3b8" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#94a3b8", width: 1.5, type: "dashed" },
              data: pts.map((p) => p.spot),
            },
          ],
        },
        true
      );
    } else if (chartsSubTab === "oi_profile") {
      const pts = oiProfile?.points ?? [];
      if (pts.length === 0) {
        chartRef.current.clear();
        return;
      }
      const refSpot = oiProfile?.spot ?? 0;
      const atmLabel =
        refSpot > 0
          ? String(
              pts.reduce((best, p) =>
                Math.abs(p.strike - refSpot) < Math.abs(best.strike - refSpot) ? p : best
              ).strike
            )
          : null;
      chartRef.current.setOption(
        {
          backgroundColor: "#0b0f17",
          animation: false,
          grid: { left: 56, right: 24, top: 56, bottom: 44 },
          toolbox: chartToolbox,
          dataZoom: buildDataZoom(0),
          tooltip,
          legend: { ...LEGEND, textStyle: { color: "#94a3b8", fontSize: 11 } },
          xAxis: {
            type: "category",
            data: pts.map((p) => String(p.strike)),
            axisLabel: { color: "#94a3b8", fontSize: 11 },
            axisLine: { lineStyle: { color: "#334155" } },
          },
          yAxis: {
            type: "value",
            axisLabel: {
              color: "#94a3b8",
              fontSize: 11,
              formatter: (v: number) => formatCompactOi(v),
            },
            splitLine: { lineStyle: { color: "#1e293b" } },
          },
          series: [
            {
              name: oiMetricMode === "oi" ? "Call OI" : "Call OI Change",
              type: "bar",
              itemStyle: { color: "#ef4444" },
              data: pts.map((p) =>
                oiMetricMode === "oi" ? p.ce_oi : p.ce_oi_change
              ),
              ...(atmLabel
                ? {
                    markLine: {
                      symbol: ["none", "none"],
                      silent: true,
                      data: [
                        {
                          xAxis: atmLabel,
                          lineStyle: { color: "#e2e8f0", type: "dashed", width: 1.3 },
                          label: {
                            show: true,
                            position: "insideEndTop",
                            formatter: `Spot ${Math.round(refSpot)}`,
                            color: "#f8fafc",
                            fontSize: 11,
                          },
                        },
                      ],
                    },
                  }
                : {}),
            },
            {
              name: oiMetricMode === "oi" ? "Put OI" : "Put OI Change",
              type: "bar",
              itemStyle: { color: "#22c55e" },
              data: pts.map((p) =>
                oiMetricMode === "oi" ? p.pe_oi : p.pe_oi_change
              ),
            },
          ],
        },
        true
      );
    } else {
      const pts = oiProfile?.points ?? [];
      if (pts.length === 0) {
        chartRef.current.clear();
        return;
      }
      const refSpot = oiProfile?.spot ?? 0;
      const atmLabel =
        refSpot > 0
          ? String(
              pts.reduce((best, p) =>
                Math.abs(p.strike - refSpot) < Math.abs(best.strike - refSpot) ? p : best
              ).strike
            )
          : null;
      chartRef.current.setOption(
        {
          backgroundColor: "#0b0f17",
          animation: false,
          grid: { left: 52, right: 24, top: 56, bottom: 44 },
          toolbox: chartToolbox,
          dataZoom: buildDataZoom(0),
          tooltip,
          legend: { ...LEGEND, textStyle: { color: "#94a3b8", fontSize: 11 } },
          xAxis: {
            type: "category",
            data: pts.map((p) => String(p.strike)),
            axisLabel: { color: "#94a3b8", fontSize: 11 },
            axisLine: { lineStyle: { color: "#334155" } },
          },
          yAxis: {
            type: "value",
            name: "IV %",
            scale: true,
            nameTextStyle: { color: "#94a3b8", fontSize: 11 },
            axisLabel: { color: "#94a3b8", fontSize: 11 },
            splitLine: { lineStyle: { color: "#1e293b" } },
          },
          series: [
            {
              name: "Call IV%",
              type: "line",
              showSymbol: false,
              itemStyle: { color: "#f87171" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#f87171", width: 2 },
              data: pts.map((p) => p.ce_iv || null),
              ...(atmLabel
                ? {
                    markLine: {
                      symbol: ["none", "none"],
                      silent: true,
                      data: [
                        {
                          xAxis: atmLabel,
                          lineStyle: { color: "#e2e8f0", type: "dashed", width: 1.3 },
                          label: {
                            show: true,
                            position: "insideEndTop",
                            formatter: `Spot ${Math.round(refSpot)}`,
                            color: "#f8fafc",
                            fontSize: 11,
                          },
                        },
                      ],
                    },
                  }
                : {}),
            },
            {
              name: "Put IV%",
              type: "line",
              showSymbol: false,
              itemStyle: { color: "#4ade80" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#4ade80", width: 2 },
              data: pts.map((p) => p.pe_iv || null),
            },
          ],
        },
        true
      );
    }
  }, [chartsSubTab, straddle, oiProfile, oiMetricMode, symbol]);

  const isEmpty =
    chartsSubTab === "rolling_straddle"
      ? (straddle?.points.length ?? 0) === 0
      : (oiProfile?.points.length ?? 0) === 0;

  return (
    <section className="flex h-full min-h-0 flex-col overflow-hidden bg-[#111827]">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-[#0e1523] px-3 py-1.5">
        <div className="flex flex-wrap items-center gap-1 rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-xs">
          {(
            [
              {
                id: "rolling_straddle" as ChartsSubTab,
                label: "Rolling Straddle + VWAP",
                icon: Activity,
              },
              {
                id: "oi_profile" as ChartsSubTab,
                label: "Open Interest & OI Chg",
                icon: BarChart3,
              },
              {
                id: "iv_skew" as ChartsSubTab,
                label: "IV Smile / Skew",
                icon: TrendingUp,
              },
            ] as const
          ).map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              onClick={() => setChartsSubTab(id)}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1 text-xs font-medium ${
                chartsSubTab === id
                  ? "bg-blue-600/25 text-blue-200 ring-1 ring-blue-500/40"
                  : "text-slate-400 hover:bg-slate-800 hover:text-white"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          {chartsSubTab === "rolling_straddle" && (
            <DatePicker
              label="Trading day"
              value={tradeDate}
              max={getIstDateStr()}
              onChange={(day) => {
                userPickedDateRef.current = true;
                setTradeDate(day);
              }}
              className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-100"
            />
          )}

          {chartsSubTab === "oi_profile" && (
            <div className="flex items-center rounded border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => setOiMetricMode("oi")}
                className={`rounded px-2 py-0.5 ${
                  oiMetricMode === "oi"
                    ? "bg-slate-700 font-semibold text-white"
                    : "text-slate-400"
                }`}
              >
                Total OI
              </button>
              <button
                type="button"
                onClick={() => setOiMetricMode("oi_change")}
                className={`rounded px-2 py-0.5 ${
                  oiMetricMode === "oi_change"
                    ? "bg-slate-700 font-semibold text-white"
                    : "text-slate-400"
                }`}
              >
                OI Change
              </button>
            </div>
          )}

          {oiProfile && chartsSubTab !== "rolling_straddle" && (
            <span className="text-[11px] text-slate-400">
              PCR:{" "}
              <strong className="text-slate-200">
                {showPrice(oiProfile.pcr)}
              </strong>{" "}
              · Max Pain:{" "}
              <strong className="text-slate-200">{oiProfile.max_pain || NO_PRICE}</strong>
            </span>
          )}

          <button
            type="button"
            onClick={() => void loadData()}
            disabled={loading}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      <div className="relative min-h-[260px] w-full flex-1 bg-[#0b0f17]">
        <div ref={chartElRef} className="h-full w-full" />
        {error && (
          <div className="absolute inset-0 flex items-center justify-center bg-[#0b0f17]/90 text-xs text-rose-300">
            {error}
          </div>
        )}
        {!error && isEmpty && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-[#0b0f17]/90 px-6 text-center text-xs text-slate-400">
            <p>
              {loading
                ? "Loading chart data…"
                : chartsSubTab === "rolling_straddle"
                ? `No 1-minute ${symbol} prices are stored for ${formatDay(tradeDate)}. Download that day from Dhan to draw this chart.`
                : `There are no ${symbol} prices for this expiry right now, so there is nothing to draw.`}
            </p>
            {!loading && (
              <div className="flex items-center gap-2">
                {chartsSubTab !== "rolling_straddle" ? (
                  <button
                    type="button"
                    onClick={() => setActiveDrawer("dhan")}
                    className="rounded border border-blue-500/40 bg-blue-600/20 px-3 py-1 text-xs font-semibold text-blue-200"
                  >
                    Connect Dhan
                  </button>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() =>
                        openIngestPrompt({
                          symbol,
                          fromDate: tradeDate,
                          toDate: tradeDate,
                          reason: `No prices are stored for ${symbol} on ${formatDay(tradeDate)}. Download them from Dhan to draw this chart.`,
                        })
                      }
                      className="rounded border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-semibold text-slate-200"
                    >
                      Download {formatDay(tradeDate)}
                    </button>
                    {latestCachedDate && latestCachedDate !== tradeDate && (
                      <button
                        type="button"
                        onClick={() => setTradeDate(latestCachedDate)}
                        className="rounded border border-teal-500/40 bg-teal-600/20 px-3 py-1 text-xs font-semibold text-teal-200 hover:bg-teal-600/30"
                      >
                        Show the latest stored day ({formatDay(latestCachedDate)})
                      </button>
                    )}
                  </>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

