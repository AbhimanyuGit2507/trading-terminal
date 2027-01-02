import type { IntradayLevel, IntradayLevelCreate } from "@/lib/api/types";
import { formatInr, formatShortExpiry } from "@/lib/format";

export type LevelButton = IntradayLevel["button"];
export const buttonName = (button: LevelButton): string => (button === "ALL" ? "EXIT ALL" : button === "RUN" ? "Your strategy" : button);

/** One level that can be set for a button. */
export interface LevelSlot {
  key: string;
  kind: IntradayLevel["kind"];
  /** Which side of the price it is on. Unknown for an entry: that depends on where the price is. */
  above: boolean | null;
  rupees: boolean;
  label: string;
}

const slot = (key: string, kind: LevelSlot["kind"], above: boolean | null, label: string, rupees = false): LevelSlot => ({ key, kind, above, rupees, label });

/** The limits over everything that is open from this page. */
export const ALL_SLOTS: readonly LevelSlot[] = [
  slot("above", "STOP", true, "Exit above"),
  slot("below", "STOP", false, "Exit below"),
  slot("target", "TARGET", true, "Overall target", true),
  slot("stop", "STOP", false, "Overall stop loss", true),
];

export function levelIn(levels: IntradayLevel[], s: LevelSlot, mode: string, symbol: string): IntradayLevel | undefined {
  return levels.find(
    (l) =>
      l.button === "ALL" &&
      l.kind === s.kind &&
      l.trading_mode === mode &&
      (l.symbol ?? null) === (s.rupees ? null : symbol) &&
      (s.above === null || l.above === s.above)
  );
}

export const isWaiting = (l: IntradayLevel): boolean => l.status === "WAITING" || l.status === "BUSY" || l.status === "CLOSING";

export function levelNumber(value: number): string {
  return new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 }).format(value);
}

/** 24,600, or a profit or loss in rupees. */
export function levelValue(l: Pick<IntradayLevel, "symbol" | "level"> & { run_id?: string | null }): string {
  if (!l.symbol && l.run_id) return `${levelNumber(l.level)}% of the margin`;
  return l.symbol ? levelNumber(l.level) : formatInr(l.level, 0);
}

export function slotLabel(l: IntradayLevel): string {
  if (l.button === "ALL") return ALL_SLOTS.find((s) => s.kind === l.kind && s.rupees === !l.symbol && s.above === l.above)?.label ?? "Level";
  return { ENTRY: `Enter ${l.button}`, TARGET: "Target", STOP: "Stop loss", TRAIL: "Trailing stop loss" }[l.kind];
}

/** What will happen there, in a few words. */
export function doesText(l: Pick<IntradayLevel, "kind" | "trades">): string {
  return !l.trades ? "alert only" : l.kind === "ENTRY" ? "trades at once" : "closes at once";
}

/** "BANKNIFTY UP: Enter 52,000, trades at once" */
export function levelText(l: IntradayLevel): string {
  return `${l.symbol ? `${l.symbol} ` : ""}${buttonName(l.button)}: ${slotLabel(l)} ${levelValue(l)}, ${doesText(l)}`;
}

export function trailText(l: IntradayLevel): string | null {
  if (!l.trail) return null;
  const by = l.symbol ? `${levelNumber(l.trail)} points` : formatInr(l.trail, 0);
  if (l.kind === "TARGET") return l.passed ? `reached, closes after giving back ${by}` : `then trails by ${by}`;
  return l.level === l.first_level ? `trails by ${by}` : `trailed from ${levelValue({ ...l, level: l.first_level })}`;
}

export interface Draft {
  level: number | null;
  trail: number | null;
  trades: boolean;
}

export const draftOf = (l: IntradayLevel | undefined, s: LevelSlot): Draft =>
  l && isWaiting(l) ? { level: Math.abs(l.level), trail: l.trail ?? null, trades: l.trades } : { level: null, trail: null, trades: s.kind !== "ENTRY" };

export const sameDraft = (a: Draft, b: Draft): boolean =>
  a.level === b.level && (a.level === null || (a.trail === b.trail && a.trades === b.trades));

/** Levels that contradict each other, or the price now. Null when they make sense. */
export function draftProblem(drafts: Record<string, Draft>, spot: number): string | null {
  const at = (key: string) => drafts[key]?.level ?? null;
  const from = spot > 0 ? spot : null;
  for (const s of ALL_SLOTS) {
    const level = at(s.key);
    if (s.rupees || s.above === null || level === null || from === null) continue;
    if (s.above ? level <= from : level >= from) return `“${s.label}” must be ${s.above ? "above" : "below"} the price now, ${levelNumber(from)}.`;
  }
  return null;
}

/** What the app will do by itself with real money, for the person to agree to. */
export function realText(symbol: string, changed: Array<{ slot: LevelSlot; draft: Draft }>): string | null {
  const acts = changed.filter((c) => c.draft.trades && c.draft.level !== null);
  if (acts.length === 0) return null;
  const parts = acts.map(({ slot: s, draft }) => {
    const where = s.rupees ? `${s.kind === "TARGET" ? "a profit" : "a loss"} of ${formatInr(draft.level!, 0)}` : `${symbol} at ${levelNumber(draft.level!)}`;
    return `${s.rupees ? "close every trade" : `close every ${symbol} trade`} with ${where}`;
  });
  return `The app will ${parts.join(", and ")}, without asking again.`;
}

export type LevelRequest = Omit<IntradayLevelCreate, "id">;

/** Levels that something happened at, newest first. */
export function reachedLevels(levels: IntradayLevel[], seen: ReadonlySet<string>): IntradayLevel[] {
  return levels
    .filter((l) => (l.status === "REACHED" || l.status === "DONE" || l.status === "FAILED") && !seen.has(l.id))
    .sort((a, b) => (b.acted_at ?? "").localeCompare(a.acted_at ?? ""));
}
