import type { AlertItem, DisciplineRules, Journal, JournalHabit, JournalTrade } from "@/lib/api/types";
import { formatInr, formatShortExpiry } from "@/lib/format";

export const NO_RULES: DisciplineRules = {
  enabled: false,
  include_paper: false,
  max_trades_per_day: null,
  max_losses_per_day: null,
  stop_after_loss_inr: null,
  pause_after_loss_min: null,
  no_bigger_after_loss: false,
  no_entry_before: null,
  no_entry_after: null,
  no_expiry_day: false,
  no_uncovered_sells: false,
  approval_over_lots: null,
};

export const ALERT_KINDS: ReadonlyArray<{ kind: AlertItem["kind"]; label: string }> = [
  { kind: "RISK", label: "Loss limit and kill switch" },
  { kind: "CONNECTION", label: "Dhan connection and token" },
  { kind: "ORDERS", label: "Fills and order problems" },
  { kind: "PRICE", label: "Price alerts" },
  { kind: "DISCIPLINE", label: "Trades your rules blocked" },
  { kind: "PAPER", label: "Paper trading decisions" },
  { kind: "SUMMARY", label: "End of day summary" },
];

/** The habit a trader should look at first: the costliest one with enough trades behind it. */
export function worstHabit(habits: JournalHabit[]): JournalHabit | null {
  const costly = habits.filter((h) => h.enough && h.net < 0);
  return costly.length ? costly.reduce((a, b) => (b.net < a.net ? b : a)) : null;
}

export function habitSentence(h: JournalHabit): string {
  const count = `${h.trades} trade${h.trades === 1 ? "" : "s"}`;
  const result = h.net < 0 ? `lost ${formatInr(-h.net)}` : `made ${formatInr(h.net)}`;
  if (!h.enough) return `${count} ${result}. Too few to judge yet.`;
  if (h.other_average === null) return `${count} ${result}.`;
  return `${count} ${result}: ${formatInr(h.average)} each, against ${formatInr(h.other_average)} for your other trades.`;
}

/** Adds a habit's rule to the present ones, without loosening anything already stricter. */
export function withHabitRule(rules: DisciplineRules, habit: JournalHabit): DisciplineRules {
  const merged: Record<string, unknown> = { ...rules, enabled: true };
  for (const [name, value] of Object.entries(habit.rule)) {
    const now = merged[name];
    if (typeof now === "number" && typeof value === "number") {
      merged[name] = name === "pause_after_loss_min" ? Math.max(now, value) : Math.min(now, value);
    } else {
      merged[name] = value;
    }
  }
  return merged as unknown as DisciplineRules;
}

export function tradeName(trade: JournalTrade): string {
  const legs = trade.legs
    .slice(0, 4)
    .map((l) => `${l.side === "BUY" ? "Buy" : "Sell"} ${l.strike ?? ""}${l.strike ? " " : ""}${l.option_type}`)
    .join(", ");
  const more = trade.legs.length > 4 ? ` and ${trade.legs.length - 4} more` : "";
  return `${trade.symbol} ${formatShortExpiry(trade.legs[0].expiry)}: ${legs}${more}`;
}

export interface CalendarCell {
  day: string;
  net: number | null;
  trades: number;
}

/** Weeks (Monday to Friday) of the last months, oldest first. Null marks days outside the period. */
export function calendarWeeks(journal: Pick<Journal, "days" | "to_day">, weeks: number): (CalendarCell | null)[][] {
  const byDay = new Map(journal.days.map((d) => [d.day, d]));
  const end = new Date(`${journal.to_day}T00:00:00Z`);
  const monday = new Date(end);
  monday.setUTCDate(end.getUTCDate() - ((end.getUTCDay() + 6) % 7) - 7 * (weeks - 1));
  return Array.from({ length: weeks }, (_, w) =>
    Array.from({ length: 5 }, (_, d) => {
      const date = new Date(monday);
      date.setUTCDate(monday.getUTCDate() + w * 7 + d);
      if (date > end) return null;
      const day = date.toISOString().slice(0, 10);
      const hit = byDay.get(day);
      return { day, net: hit?.net ?? null, trades: hit?.trades ?? 0 };
    })
  );
}
