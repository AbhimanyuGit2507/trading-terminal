import type { IntradaySettings, IntradayTrade, MinuteCandle, ProductType } from "@/lib/api/types";
import { getIstDateStr } from "@/lib/format";

/** Dhan closes MIS trades itself at 15:25, so ours must be done before that. */
export const LATEST_MIS_EXIT = "15:20";
export const EXIT_RANGE = { min: "09:20", max: "15:29" };

const LIVE = new Set(["OPENING", "WAITING", "OPEN", "CLOSING"]);

export function isOpenTrade(trade: IntradayTrade): boolean {
  return LIVE.has(trade.status);
}

/** "15:25" as "3:25 PM". */
export function clockText(hhmm: string): string {
  const [h, m] = hhmm.split(":").map(Number);
  if (!Number.isFinite(h) || !Number.isFinite(m)) return hhmm;
  return `${h % 12 || 12}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
}

/** The Indian clock time of a moment, as "15:25". */
export function istClock(iso: string): string {
  return new Date(iso).toLocaleTimeString("en-GB", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** When a new trade closes by itself, from the settings. The server uses the same rule. */
export function defaultExitTime(
  settings: IntradaySettings,
  expiry: string,
  product: ProductType,
  real: boolean,
  now: Date = new Date()
): string {
  const time = expiry === getIstDateStr(now.toISOString()) ? settings.expiry_exit_time : settings.exit_time;
  return real && product === "INTRADAY" && time > LATEST_MIS_EXIT ? LATEST_MIS_EXIT : time;
}

export function points(value: number): string {
  const v = Math.round(value * 100) / 100;
  return `${v > 0 ? "+" : v < 0 ? "-" : ""}${Math.abs(v).toFixed(2)}`;
}

export interface CandleMove {
  now: number;
  high: number;
  low: number;
  open: number;
}

/** Points from the candle's own open. High is never below 0 and low never above it. */
export function candleMove(candle: MinuteCandle): CandleMove {
  return {
    open: candle.open,
    now: candle.last - candle.open,
    high: candle.high - candle.open,
    low: candle.low - candle.open,
  };
}

export function candleIsCurrent(candle: MinuteCandle | undefined, now: number): candle is MinuteCandle {
  if (!candle) return false;
  // The server only sends the current one. This drops it when the stream stops, and forgives a
  // device clock that is a little off.
  const age = now - Date.parse(candle.start);
  return age > -30_000 && age < 90_000;
}

export function statusText(trade: IntradayTrade): string {
  switch (trade.status) {
    case "OPENING":
      return "Being placed";
    case "WAITING":
      return "Waiting to fill";
    case "CLOSING":
      return "Closing";
    case "CLOSED":
      return trade.exit_reason ?? "Closed";
    case "FAILED":
      return "Not opened";
    default:
      return trade.auto_exit ? `Closes at ${clockText(istClock(trade.exit_at))}` : "No timed exit";
  }
}
