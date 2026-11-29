"use client";

import * as echarts from "echarts";
import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { getOiProfile } from "@/lib/api/client";
import type { OiProfileResponse } from "@/lib/api/types";
import { formatCompactOi } from "@/lib/format";
import { useMarketStore } from "@/stores/marketStore";
import { OptionChainTable } from "./OptionChainTable";

export function OptionChainFullPanel() {
  const symbol = useMarketStore((s) => s.symbol);
  const selectedChainExpiry = useMarketStore((s) => s.selectedChainExpiry);
  const asOfIso = useMarketStore((s) => s.asOfIso);
  const pcr = useMarketStore((s) => s.pcr);
  const maxPain = useMarketStore((s) => s.maxPain);
  const atmIv = useMarketStore((s) => s.atmIv);

  const [profile, setProfile] = useState<OiProfileResponse | null>(null);
  const [loading, setLoading] = useState(false);

  const ivChartElRef = useRef<HTMLDivElement | null>(null);
  const ivChartRef = useRef<echarts.ECharts | null>(null);

  const refreshProfile = useCallback(async () => {
    setLoading(true);
    try {
      const res = await getOiProfile(
        symbol,
        selectedChainExpiry || undefined,
        asOfIso || undefined
      );
      setProfile(res);
    } catch {
      // ignore if offline
    } finally {
      setLoading(false);
    }
  }, [symbol, selectedChainExpiry, asOfIso]);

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
    };
  }, []);

  useEffect(() => {
    if (!ivChartRef.current) return;
    const pts = profile?.points ?? [];
    if (pts.length === 0) {
      ivChartRef.current.clear();
      return;
    }

    ivChartRef.current.setOption(
      {
        backgroundColor: "#0b0f17",
        animation: false,
        grid: { left: 46, right: 48, top: 32, bottom: 28 },
        tooltip: {
          trigger: "axis",
          backgroundColor: "#0f172a",
          borderColor: "#334155",
          textStyle: { color: "#f8fafc", fontSize: 11 },
        },
        legend: {
          top: 4,
          textStyle: { color: "#94a3b8", fontSize: 10 },
        },
        xAxis: {
          type: "category",
          data: pts.map((p) => String(p.strike)),
          axisLabel: { color: "#94a3b8", fontSize: 10 },
          axisLine: { lineStyle: { color: "#334155" } },
        },
        yAxis: [
          {
            type: "value",
            name: "IV %",
            scale: true,
            nameTextStyle: { color: "#94a3b8", fontSize: 10 },
            axisLabel: { color: "#94a3b8", fontSize: 10 },
            splitLine: { lineStyle: { color: "#1e293b" } },
          },
          {
            type: "value",
            name: "OI",
            nameTextStyle: { color: "#64748b", fontSize: 10 },
            axisLabel: {
              color: "#64748b",
              fontSize: 9,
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
            lineStyle: { color: "#f87171", width: 2 },
            data: pts.map((p) => p.ce_iv),
          },
          {
            name: "Put IV%",
            type: "line",
            showSymbol: false,
            lineStyle: { color: "#4ade80", width: 2 },
            data: pts.map((p) => p.pe_iv),
          },
        ],
      },
      true
    );
  }, [profile]);

  return (
    <div className="grid h-full min-h-0 grid-cols-1 divide-y divide-slate-800 lg:grid-cols-12 lg:divide-x lg:divide-y-0">
      <div className="min-h-0 overflow-hidden lg:col-span-7">
        <OptionChainTable />
      </div>
      <div className="flex min-h-0 flex-col overflow-hidden bg-[#111827] lg:col-span-5">
        <div className="flex shrink-0 items-center justify-between border-b border-slate-800 bg-[#0e1523] px-3 py-1.5">
          <div>
            <h2 className="text-xs font-bold uppercase tracking-wider text-slate-200">
              {symbol} IV Skew &amp; OI Profile
            </h2>
            <p className="text-[11px] text-slate-400">
              ATM IV: <strong className="text-slate-200">{atmIv.toFixed(1)}%</strong> ·
              PCR: <strong className="text-slate-200">{(profile?.pcr ?? pcr).toFixed(2)}</strong> ·
              Max Pain:{" "}
              <strong className="text-slate-200">
                {profile?.max_pain ?? maxPain ?? "—"}
              </strong>
            </p>
          </div>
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

        <div className="min-h-0 w-full flex-1 bg-[#0b0f17]">
          <div ref={ivChartElRef} className="h-full w-full" />
        </div>
      </div>
    </div>
  );
}

