import type { IntradaySettings, IntradayTrade, MinuteCandle, OptionSide, ProductType } from "@/lib/api/types";
import { formatInr, getIstDateStr } from "@/lib/format";

/** Dhan closes MIS trades itself at 15:25, so ours must be done before that. */
export const LATEST_MIS_EXIT = "15:20";

/** Options trade until 3:45 PM, but one that expires today only until 3:30 PM. The server checks too. */
export function exitRange(expiresToday: boolean): { min: string; max: string } {
  return { min: "09:20", max: expiresToday ? "15:29" : "15:44" };
}

const LIVE = new Set(["OPENING", "WAITING", "OPEN", "CLOSING", "COPIES"]);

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
    case "COPIES":
      return "Closed in your account, still open in another";
    case "CLOSED":
      return trade.exit_reason ?? "Closed";
    case "FAILED":
      return "Not opened";
    default:
      return trade.auto_exit ? `Closes at ${clockText(istClock(trade.exit_at))}` : "No timed exit";
  }
}

const TICK = 0.05;

export function toTick(price: number): number {
  return Math.max(TICK, Math.round(Math.round(price / TICK) * TICK * 100) / 100);
}

/** A stop or target as the user gave it: a price, or a percentage that follows the option's price. */
export type Level = { price: number } | { pct: number } | null;

/** A bought option loses when it falls, a sold one when it rises. */
export function levelPrice(kind: "stop" | "target", side: OptionSide, price: number, level: Level): number | null {
  if (!level) return null;
  if ("price" in level) return level.price;
  const up = (side === "BUY") === (kind === "target");
  return toTick(price * (1 + ((up ? 1 : -1) * level.pct) / 100));
}

/** What the trade makes (or loses, below 0) when it closes at that price. */
export function resultAt(side: OptionSide, entry: number, exit: number, quantity: number): number {
  return (side === "BUY" ? exit - entry : entry - exit) * quantity;
}

/** How many lots keep a loss at the stop within the user's limit. */
export function lotsWithin(maxLoss: number, side: OptionSide, entry: number, stop: number, lotSize: number): number {
  const perLot = -resultAt(side, entry, stop, lotSize);
  return perLot > 0 ? Math.floor(maxLoss / perLot) : 0;
}

const price = (value: number) => formatInr(value, Number.isInteger(value) ? 0 : 2);

/** "Stop loss ₹80, target ₹150", or an empty text without either. */
export function exitsText(trade: Pick<IntradayTrade, "stop_price" | "target_price" | "trail_by">): string {
  const parts = [];
  if (trade.stop_price != null) parts.push(`stop loss ${price(trade.stop_price)}`);
  if (trade.trail_by != null) parts.push(`stop follows ${price(trade.trail_by)} behind the best price`);
  if (trade.target_price != null) parts.push(`target ${price(trade.target_price)}`);
  const text = parts.join(", ");
  return text && text[0].toUpperCase() + text.slice(1);
}

/** What to say beside the button when a trade did not simply open. */
export function openingProblem(trade: IntradayTrade): string | null {
  if (trade.status === "FAILED") return `Nothing was opened. ${trade.message ?? "The order was not filled."}`;
  if (trade.status === "WAITING")
    return "The order is waiting to fill. If nobody takes it within a minute, it is cancelled.";
  if (trade.status === "OPEN" && trade.filled_lots < trade.lots)
    return `Only ${trade.filled_lots} of ${trade.lots} lots were filled.`;
  return null;
}
