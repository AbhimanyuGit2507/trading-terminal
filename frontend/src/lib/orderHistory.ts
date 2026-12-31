import type { MoneyKind, OrderLine } from "@/lib/api/types";
import { addDays, weekday } from "@/lib/calendar";

export type Period = "today" | "week" | "month" | "all" | "dates";

export const MONEY_NAME: Record<MoneyKind, string> = { real: "Real", paper: "Paper", sandbox: "Sandbox", practice: "Practice" };
export const STEP_NAME: Record<NonNullable<OrderLine["step"]>, string> = {
  OPENED: "Opened",
  ADJUSTED: "Adjusted",
  PART_CLOSED: "Partly closed",
  CLOSED: "Closed",
};

/** First and last day of a period. The week starts on Monday. */
export function daysOf(period: Period, today: string, chosen: { from: string; to: string }): { since: string | null; until: string | null } {
  if (period === "all") return { since: null, until: null };
  if (period === "dates") return chosen.from <= chosen.to ? { since: chosen.from, until: chosen.to } : { since: chosen.to, until: chosen.from };
  const since = period === "today" ? today : period === "week" ? addDays(today, -weekday(today)) : `${today.slice(0, 7)}-01`;
  return { since, until: today };
}

const TOGETHER_MS = 5_000;

/** The Intraday page closes each option with an order of its own, though it was one decision. */
function sameExit(a: OrderLine, b: OrderLine): boolean {
  const same = (["group_id", "group_name", "step", "reason", "money", "account_name"] as const).every((k) => a[k] === b[k]);
  return same && a.group_id === "intraday" && a.step !== "OPENED" && Math.abs(Date.parse(a.at) - Date.parse(b.at)) <= TOGETHER_MS;
}

/** Orders sent with one press, together. Another account's copy stands on its own. */
export function byPress(orders: OrderLine[]): OrderLine[][] {
  const presses = new Map<string, OrderLine[]>();
  for (const o of orders) {
    const key = `${o.press}|${o.account_name ?? ""}`;
    presses.set(key, [...(presses.get(key) ?? []), o]);
  }
  const joined: OrderLine[][] = [];
  for (const legs of presses.values()) {
    const before = joined[joined.length - 1];
    if (before && sameExit(before[0]!, legs[0]!)) before.push(...legs);
    else joined.push([...legs]);
  }
  return joined.map((legs) => legs.reverse()); // protection is sent first, so it stands first here too
}

/** In words, when an order did not simply fill. */
export function statusText(o: OrderLine): string | null {
  if (o.filled >= o.quantity) return null;
  const some = o.filled > 0 ? `, ${o.filled} of ${o.quantity} filled` : "";
  const words: Record<string, string> = {
    REJECTED: "Refused",
    CANCELLED: "Cancelled",
    EXPIRED: "Not filled that day",
    SUBMITTING: "Being sent",
    UNKNOWN: "Not certain, look in the Dhan app",
  };
  return `${words[o.status] ?? "Waiting at Dhan"}${some}`;
}
