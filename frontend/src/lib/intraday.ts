import type { IntradayRule, IntradayRules, IntradayRun, IntradayTrade, MinuteCandle, OptionSide } from "@/lib/api/types";
import { formatInr, getIstDateStr } from "@/lib/format";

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

type Kind = IntradayRule["kind"];

export const RULE_KINDS: Record<Kind, { label: string; needs: "time" | "amount" | "count"; about: string }> = {
  CLOSE_AT: { label: "Close all at a time", needs: "time", about: "Trades opened after you save this close at that time." },
  SET_LOSS: { label: "Stop loss of a trade", needs: "amount", about: "Everything one button opened is closed together at this loss." },
  SET_PROFIT: { label: "Target of a trade", needs: "amount", about: "Everything one button opened is closed together at this profit." },
  DAY_LOSS: { label: "Most I lose in a day", needs: "amount", about: "Closes everything from this page and allows no new trades until tomorrow." },
  DAY_PROFIT: { label: "Enough profit for a day", needs: "amount", about: "Closes everything from this page and allows no new trades until tomorrow." },
  LAST_ENTRY: { label: "No new trades after", needs: "time", about: "The buttons stop working at that time. EXIT ALL always works." },
  MAX_TRADES: { label: "Most trades in a day", needs: "count", about: "Each press of UP, DOWN or SIDEWAYS counts as one." },
};

export const RULE_DAYS: Record<NonNullable<IntradayRule["days"]>, string> = {
  ALL: "every day",
  NORMAL: "days without expiry",
  EXPIRY: "expiry day",
  MON: "Mondays",
  TUE: "Tuesdays",
  WED: "Wednesdays",
  THU: "Thursdays",
  FRI: "Fridays",
};

export function ruleText(rule: IntradayRule): string {
  const { needs } = RULE_KINDS[rule.kind];
  if (needs === "time") return `${clockText(rule.time ?? "")}, ${RULE_DAYS[rule.days ?? "ALL"]}`;
  if (needs === "count") return String(rule.value ?? "");
  return rule.unit === "PCT" ? `${rule.value}% of the premium` : formatInr(rule.value ?? 0, 0);
}

const DAY_CODES = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];

/** The time from the rules that counts for an option of this expiry today. The server uses the same rule. */
export function ruleTime(rules: IntradayRules, kind: "CLOSE_AT" | "LAST_ENTRY", expiry: string, now: Date = new Date()): string | null {
  const today = getIstDateStr(now.toISOString());
  const day = DAY_CODES[new Date(`${today}T12:00:00Z`).getUTCDay()];
  const times = rules.rules
    .filter((r) => r.on !== false && r.kind === kind && r.time && ["ALL", expiry === today ? "EXPIRY" : "NORMAL", day].includes(r.days ?? "ALL"))
    .map((r) => r.time as string);
  return times.length ? times.reduce((a, b) => (a < b ? a : b)) : null;
}

export interface TradeSet {
  id: string;
  run: IntradayRun | null; // the strategy they belong to
  name: string | null;
  trades: IntradayTrade[];
  pnl: number | null;
}

/** The trades of one strategy stay together, and so do the ones of an older press. */
export function inSets(trades: IntradayTrade[], runs: IntradayRun[] = []): TradeSet[] {
  const sets = new Map<string, TradeSet>();
  for (const t of trades) {
    const run = runs.find((r) => r.id === t.run_id) ?? null;
    const id = run?.id ?? t.set_id ?? t.id;
    const set = sets.get(id) ?? { id, run, name: run?.name ?? t.set_name ?? null, trades: [], pnl: null };
    set.trades.push(t);
    sets.set(id, set);
  }
  return [...sets.values()].map((s) => ({ ...s, pnl: totalPnl(s.trades) }));
}

/** Together, or null when the result of one of them is not known. */
export function totalPnl(trades: IntradayTrade[]): number | null {
  const filled = trades.filter((t) => t.filled_lots);
  if (filled.length === 0 || filled.some((t) => t.pnl == null)) return null;
  return filled.reduce((sum, t) => sum + (t.pnl ?? 0), 0);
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
      return trade.auto_exit ? `Closes at ${clockText(istClock(trade.exit_at))}` : "No closing time";
  }
}

/** What the trade makes (or loses, below 0) when it closes at that price. */
export function resultAt(side: OptionSide, entry: number, exit: number, quantity: number): number {
  return (side === "BUY" ? exit - entry : entry - exit) * quantity;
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
