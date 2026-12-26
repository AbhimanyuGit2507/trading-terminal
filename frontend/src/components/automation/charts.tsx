"use client";

import * as echarts from "@/lib/echarts";
import { useEffect, useRef } from "react";
import type { CondorTestResponse, SellCheck } from "@/lib/api/types";
import { formatInr } from "@/lib/format";

export const INK = "#94a3b8";
export const GRID = "#1e293b";
export const POSITIVE = "#3987e5";
export const NEGATIVE = "#d95926";

export const BASE: echarts.EChartsCoreOption = {
  animation: false,
  grid: { left: 48, right: 32, top: 24, bottom: 24 },
  tooltip: {
    trigger: "axis",
    confine: true,
    backgroundColor: "#0f172a",
    borderColor: "#334155",
    textStyle: { color: "#f8fafc", fontSize: 11 },
  },
};
export const CATEGORY = {
  type: "category" as const,
  axisLabel: { color: INK, fontSize: 10, hideOverlap: true },
  axisLine: { lineStyle: { color: "#334155" } },
  axisTick: { show: false },
};

export function Chart({ option, label }: { option: echarts.EChartsCoreOption; label: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const chart = echarts.init(el);
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(el);
    chart.setOption(option);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [option]);
  return <div ref={ref} role="img" aria-label={label} className="h-44 w-full" />;
}

export function EdgeChart({ history }: { history: SellCheck["history"] }) {
  return (
    <Chart
      label="Average gap between option prices and real NIFTY movement, by month"
      option={{
        ...BASE,
        xAxis: { ...CATEGORY, data: history.map((h) => h.month.slice(0, 7)) },
        yAxis: {
          type: "value",
          axisLabel: { color: INK, fontSize: 10 },
          splitLine: { lineStyle: { color: GRID } },
        },
        series: [
          {
            name: "Gap (points)",
            type: "bar",
            barCategoryGap: "20%",
            barMaxWidth: 18,
            data: history.map((h) => ({
              value: h.edge,
              itemStyle: {
                color: h.edge >= 0 ? POSITIVE : NEGATIVE,
                borderRadius: h.edge >= 0 ? [3, 3, 0, 0] : [0, 0, 3, 3],
              },
            })),
          },
        ],
      }}
    />
  );
}

export function ProfitChart({ test }: { test: CondorTestResponse }) {
  let total = 0;
  const points = test.trades.map((t) => ({ day: t.expiry, total: Math.round((total += t.net_pnl)) }));
  const recent = points.find((p) => p.day >= test.last_year_from)?.day;
  return (
    <Chart
      label="Running profit after costs, trade by trade"
      option={{
        ...BASE,
        xAxis: { ...CATEGORY, boundaryGap: false, data: points.map((p) => p.day) },
        yAxis: {
          type: "value",
          axisLabel: { color: INK, fontSize: 10, formatter: (v: number) => `${v / 1000}k` },
          splitLine: { lineStyle: { color: GRID } },
        },
        series: [
          {
            name: "Profit so far",
            type: "line",
            showSymbol: false,
            lineStyle: { color: POSITIVE, width: 2 },
            itemStyle: { color: POSITIVE },
            tooltip: { valueFormatter: (v: unknown) => formatInr(Number(v)) },
            data: points.map((p) => p.total),
            markArea: recent
              ? {
                  silent: true,
                  itemStyle: { color: "rgba(148, 163, 184, 0.10)" },
                  data: [[{ xAxis: recent }, { xAxis: points[points.length - 1].day }]],
                }
              : undefined,
          },
        ],
      }}
    />
  );
}
