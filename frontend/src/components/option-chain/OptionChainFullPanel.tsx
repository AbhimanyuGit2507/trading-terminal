"use client";

import * as echarts from "@/lib/echarts";
import { RefreshCw, RotateCcw } from "lucide-react";
import {
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { getOiProfile } from "@/lib/api/client";
import type { OiProfileResponse } from "@/lib/api/types";
import { formatCompactOi } from "@/lib/format";
import { NO_PRICE, showPrice } from "@/lib/prices";
import { useAtm } from "@/stores/atm";
import { useMarketStore } from "@/stores/marketStore";
import { OptionChainTable } from "./OptionChainTable";

export function OptionChainFullPanel() {
  const symbol = useMarketStore((s) => s.symbol);
  const selectedChainExpiry = useMarketStore((s) => s.selectedChainExpiry);
  const asOfIso = useMarketStore((s) => s.asOfIso);
  const pcr = useMarketStore((s) => s.pcr);
  const maxPain = useMarketStore((s) => s.maxPain);
  const { atmIv } = useAtm();

  const [profile, setProfile] = useState<OiProfileResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [splitPct, setSplitPct] = useState(58);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const ivChartElRef = useRef<HTMLDivElement | null>(null);
  const ivChartRef = useRef<echarts.ECharts | null>(null);

  const handleSplitStart = useCallback((e: ReactPointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const container = containerRef.current;
    if (!container) return;
    document.body.style.userSelect = "none";
    document.body.style.cursor = "col-resize";

    const onMove = (ev: PointerEvent) => {
      const rect = container.getBoundingClientRect();
      if (rect.width <= 0) return;
      const pct = ((ev.clientX - rect.left) / rect.width) * 100;
      setSplitPct(Math.min(76, Math.max(28, Number(pct.toFixed(2)))));
    };

    const onUp = () => {
      document.body.style.userSelect = "";
      document.body.style.cursor = "";
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }, []);

  const handleResetZoom = useCallback(() => {
    ivChartRef.current?.dispatchAction({ type: "restore" });
  }, []);

  const asOfIsoRef = useRef(asOfIso);
  asOfIsoRef.current = asOfIso;
  const asOfMinuteKey = asOfIso ? asOfIso.slice(0, 16) : "";
  const profileReqIdRef = useRef(0);

  const refreshProfile = useCallback(async () => {
    const reqId = ++profileReqIdRef.current;
    setLoading(true);
    try {
      const res = await getOiProfile(
        symbol,
        selectedChainExpiry || undefined,
        asOfIsoRef.current || undefined
      );
      if (profileReqIdRef.current === reqId) {
        setProfile(res);
      }
    } catch {
      // ignore if offline
    } finally {
      if (profileReqIdRef.current === reqId) {
        setLoading(false);
      }
    }
  }, [symbol, selectedChainExpiry, asOfMinuteKey]);

  useEffect(() => {
    void refreshProfile();
  }, [refreshProfile]);

  useEffect(() => {
    if (!ivChartElRef.current) return;
    const chart =
      ivChartRef.current ??
      echarts.init(ivChartElRef.current, undefined, { renderer: "canvas" });
    ivChartRef.current = chart;
    const onResize = () => chart.resize();
    window.addEventListener("resize", onResize);
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => chart.resize())
        : null;
    ro?.observe(ivChartElRef.current);
    return () => {
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
      if (ivChartRef.current) {
        ivChartRef.current.dispose();
        ivChartRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!ivChartRef.current) return;
    const pts = profile?.points ?? [];
    if (pts.length === 0) {
      ivChartRef.current.clear();
      return;
    }

    const refSpot = profile?.spot ?? 0;
    const atmLabel =
      refSpot > 0
        ? String(
            pts.reduce((best, p) =>
              Math.abs(p.strike - refSpot) < Math.abs(best.strike - refSpot) ? p : best
            ).strike
          )
        : null;

    ivChartRef.current.setOption(
      {
        backgroundColor: "#0b0f17",
        animation: false,
        grid: { left: 46, right: 48, top: 56, bottom: 28 },
        toolbox: {
          right: 6,
          top: 0,
          itemSize: 13,
          iconStyle: { borderColor: "#94a3b8" },
          emphasis: { iconStyle: { borderColor: "#2dd4bf" } },
          feature: {
            dataZoom: {
              yAxisIndex: "all",
              title: { zoom: "2D Box Zoom", back: "Undo Zoom" },
            },
            restore: { title: "Reset Zoom" },
          },
        },
        dataZoom: [
          {
            type: "inside",
            xAxisIndex: 0,
            filterMode: "none",
            zoomOnMouseWheel: true,
            moveOnMouseMove: true,
          },
          {
            type: "inside",
            yAxisIndex: [0, 1],
            filterMode: "none",
            zoomOnMouseWheel: "shift",
            moveOnMouseMove: true,
          },
        ],
        tooltip: {
          trigger: "axis",
          backgroundColor: "#0f172a",
          borderColor: "#334155",
          textStyle: { color: "#f8fafc", fontSize: 11 },
        },
        legend: {
          type: "scroll",
          top: 4,
          left: 8,
          right: 72,
          itemWidth: 18,
          itemGap: 8,
          textStyle: { color: "#94a3b8", fontSize: 11 },
        },
        xAxis: {
          type: "category",
          data: pts.map((p) => String(p.strike)),
          axisLabel: { color: "#94a3b8", fontSize: 11 },
          axisLine: { lineStyle: { color: "#334155" } },
        },
        yAxis: [
          {
            type: "value",
            name: "IV %",
            scale: true,
            nameTextStyle: { color: "#94a3b8", fontSize: 11 },
            axisLabel: { color: "#94a3b8", fontSize: 11 },
            splitLine: { lineStyle: { color: "#1e293b" } },
          },
          {
            type: "value",
            name: "OI",
            nameTextStyle: { color: "#64748b", fontSize: 11 },
            axisLabel: {
              color: "#64748b",
              fontSize: 11,
              formatter: (v: number) => formatCompactOi(v),
            },
            splitLine: { show: false },
          },
        ],
        series: [
          {
            name: "Call OI",
            type: "bar",
            yAxisIndex: 1,
            itemStyle: { color: "rgba(239, 68, 68, 0.35)" },
            data: pts.map((p) => p.ce_oi),
          },
          {
            name: "Put OI",
            type: "bar",
            yAxisIndex: 1,
            itemStyle: { color: "rgba(34, 197, 94, 0.35)" },
            data: pts.map((p) => p.pe_oi),
          },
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
                        lineStyle: { color: "#e2e8f0", type: "dashed", width: 1.2 },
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
  }, [profile]);

  return (
    <div
      ref={containerRef}
      style={{ "--pane-left-w": `${splitPct}%` } as CSSProperties}
      className="flex min-h-0 flex-col lg:h-full lg:flex-row lg:overflow-hidden"
    >
      <div className="split-left-pane shrink-0 overflow-hidden border-b border-slate-800 lg:border-b-0">
        <OptionChainTable canHide={false} />
      </div>
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize option chain and chart split"
        title="Drag to resize width (double-click to reset)"
        onPointerDown={handleSplitStart}
        onDoubleClick={() => setSplitPct(58)}
        className="hidden h-full w-1 shrink-0 cursor-col-resize touch-none bg-slate-800 transition-colors hover:bg-teal-500/80 active:bg-teal-400 lg:block"
      />
      <div className="flex h-[420px] min-w-0 shrink-0 flex-col overflow-hidden bg-[#111827] lg:h-auto lg:min-h-0 lg:flex-1 lg:shrink">
        <div className="flex shrink-0 items-center justify-between border-b border-slate-800 bg-[#0e1523] px-3 py-1.5">
          <div>
            <h2 className="text-xs font-bold uppercase tracking-wider text-slate-200">
              {symbol} IV Skew &amp; OI Profile
            </h2>
            <p className="text-[11px] text-slate-400">
              ATM IV: <strong className="text-slate-200">{atmIv > 0 ? `${atmIv.toFixed(1)}%` : NO_PRICE}</strong> ·
              PCR: <strong className="text-slate-200">{showPrice(profile?.pcr ?? pcr)}</strong> ·
              Max Pain:{" "}
              <strong className="text-slate-200">
                {(profile?.max_pain ?? maxPain) || NO_PRICE}
              </strong>
            </p>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={handleResetZoom}
              title="Reset 2D zoom (Scroll=X, Shift+Scroll=Y, or use 2D Box Zoom icon)"
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-300 hover:text-white"
            >
              <RotateCcw className="h-3 w-3" />
              Reset Zoom
            </button>
            <button
              type="button"
              onClick={() => void refreshProfile()}
              disabled={loading}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-300 hover:text-white"
            >
              <RefreshCw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} />
              Refresh
            </button>
          </div>
        </div>

        <div className="relative min-h-0 w-full flex-1 bg-[#0b0f17]">
          <div ref={ivChartElRef} className="h-full w-full" />
          {!loading && (profile?.points.length ?? 0) === 0 && (
            <p className="absolute inset-0 flex items-center justify-center px-6 text-center text-xs text-slate-400">
              There are no {symbol} prices for this expiry, so there is nothing to draw.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

