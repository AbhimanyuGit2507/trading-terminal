import { apiFetch } from "./client";

/** [start in unix seconds, open, high, low, close] */
export type Bar = [number, number, number, number, number];

export interface Candles {
  symbol: string;
  live: boolean;
  s5: Bar[];
  m1: Bar[];
  m5: Bar[];
}

/** A ray starts at (t1, p1) and runs to the right. A trend line goes through both points. */
export interface ChartLine {
  id: string;
  kind: "RAY" | "TREND";
  t1: number;
  p1: number;
  t2: number | null;
  p2: number | null;
}

export interface ChartLines {
  lines: ChartLine[];
  locked: boolean;
}

/** With `since`, only the candles from that moment on, and those it falls into. */
export function getCandles(symbol: string, since?: number): Promise<Candles> {
  const query = new URLSearchParams({ symbol });
  if (since !== undefined) query.set("since", String(since));
  return apiFetch<Candles>(`/api/v1/candles?${query}`, undefined, 20_000);
}

export function getChartLines(symbol: string): Promise<ChartLines> {
  return apiFetch<ChartLines>(`/api/v1/candles/lines/${encodeURIComponent(symbol)}`);
}

export function saveChartLines(symbol: string, lines: ChartLines): Promise<ChartLines> {
  return apiFetch<ChartLines>(
    `/api/v1/candles/lines/${encodeURIComponent(symbol)}`,
    { method: "PUT", body: JSON.stringify(lines) },
    20_000
  );
}
