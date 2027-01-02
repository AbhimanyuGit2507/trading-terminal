import type { IntradayLevel, IntradayMarker, IntradayPlan, IntradayRun, IntradayState, IntradayTrade, RunMode } from "@/lib/api/types";
import { isOpenTrade } from "@/lib/intraday";
import { type Chain, strikeNow } from "@/lib/intradayPlan";

export const RUN_MODES: ReadonlyArray<{ value: RunMode; label: string; what: string }> = [
  { value: "MANUAL", label: "Manual", what: "When a level is reached, the app only shows it. You press the buttons yourself." },
  { value: "ASSISTED", label: "Assisted", what: "When a level is reached, an alarm rings on every page with one button. One click does it, without a second question." },
  { value: "AUTOMATIC", label: "Automatic", what: "When a level is reached, the app acts by itself. It closes at the market price and does not ask you." },
];
export const runMode = (mode: RunMode) => RUN_MODES.find((m) => m.value === mode)!;

export interface Where {
  symbol: string;
  expiry: string;
  mode: string;
}

/** The strategy the page shows: the one chosen in Configure, in this index and with this money. */
export function currentRun(runs: IntradayRun[], where: Where): IntradayRun | null {
  return runs.find((r) => r.current && r.symbol === where.symbol && r.trading_mode === where.mode) ?? null;
}

/** Whatever has something open, the one on the page first. */
export function openRuns(runs: IntradayRun[], mode: string): IntradayRun[] {
  return runs.filter((r) => r.open && r.trading_mode === mode).sort((a, b) => Number(b.current) - Number(a.current));
}

export function runningText(run: Pick<IntradayRun, "running" | "open">): string {
  if (run.running.length === 2) return "UP and DOWN";
  return run.running[0] ?? (run.open ? "open" : "nothing open");
}

// --- Markers of the slider -----------------------------------------------------------------------

export type MarkerKey = "UP" | "DOWN" | "TARGET" | "STOP" | "TRAIL";
export type MarkerUnit = "INDEX" | "PCT";

export const MARKERS: ReadonlyArray<{ key: MarkerKey; label: string; short: string }> = [
  { key: "UP", label: "Enter UP", short: "UP" },
  { key: "DOWN", label: "Enter DOWN", short: "DOWN" },
  { key: "TARGET", label: "Target", short: "Target" },
  { key: "STOP", label: "Stop loss", short: "SL" },
  { key: "TRAIL", label: "Trailing stop loss", short: "Trail" },
];
export const markerLabel = (key: MarkerKey) => MARKERS.find((m) => m.key === key)!.label;

export function markerOf(key: MarkerKey): Pick<IntradayMarker, "kind" | "button"> {
  return key === "UP" || key === "DOWN" ? { kind: "ENTRY", button: key } : { kind: key, button: null };
}

export function keyOf(level: Pick<IntradayLevel, "kind" | "button">): MarkerKey {
  return level.kind === "ENTRY" ? (level.button as "UP" | "DOWN") : (level.kind as "TARGET" | "STOP" | "TRAIL");
}

const SHOWN = new Set(["WAITING", "ASKING", "BUSY", "CLOSING", "REACHED"]);

/** What is set for a strategy now, one of each kind. */
export function markersOf(levels: IntradayLevel[], runId: string | undefined): Partial<Record<MarkerKey, IntradayLevel>> {
  const found: Partial<Record<MarkerKey, IntradayLevel>> = {};
  for (const l of levels) if (runId && l.run_id === runId && SHOWN.has(l.status)) found[keyOf(l)] = l;
  return found;
}

export const unitOf = (level: Pick<IntradayLevel, "symbol">): MarkerUnit => (level.symbol ? "INDEX" : "PCT");

export function markerText(level: Pick<IntradayLevel, "symbol" | "level">): string {
  return level.symbol ? number(level.level) : `${pct(level.level)} of margin`;
}

const strikeOf = (contractId: string) => Number(contractId.split(":")[3]);
const number = (v: number) => new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 }).format(v);
export const pct = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2).replace(/\.?0+$/, "")}%`;

/** What one step of the slider is worth. */
export function stepOf(unit: MarkerUnit, spot: number): number {
  return unit === "PCT" ? 0.1 : spot >= 10_000 ? 1 : spot >= 1_000 ? 0.5 : 0.05;
}

export function toStep(value: number, step: number): number {
  return Math.round(Math.round(value / step) * step * 100) / 100;
}

/** The two ends of the slider: the value now in the middle, with room for everything that is marked. */
export function sliderRange(unit: MarkerUnit, now: number, marked: number[]): { min: number; max: number } {
  const reach = unit === "PCT" ? 3 : now * 0.006;
  const far = Math.max(reach, ...marked.map((m) => Math.abs(m - now) * 1.15));
  const middle = unit === "PCT" ? 0 : now;
  const half = unit === "PCT" ? Math.max(far, Math.abs(now) * 1.3 + 0.5) : far;
  return { min: middle - half, max: middle + half };
}

/** Where a new marker starts: a little away from the price, on the side where it makes sense. */
export function firstPlace(key: MarkerKey, unit: MarkerUnit, now: number, running: IntradayRun["running"]): number {
  const falls = running.length === 1 && running[0] === "DOWN";
  const up = key === "UP" || (key === "TARGET" ? unit === "PCT" || !falls : key !== "DOWN" && unit === "INDEX" && falls);
  const away = unit === "PCT" ? (key === "TARGET" ? 2 : 1) : now * 0.002 * (key === "TARGET" ? 2 : 1);
  const from = unit === "PCT" && key !== "TRAIL" ? 0 : now;
  return toStep(from + (up ? away : -away), stepOf(unit, now));
}

// --- Another strategy while something runs --------------------------------------------------------

export interface Adoption {
  trade: IntradayTrade;
  /** Legs of the new strategy that it can stand for. */
  fits: Array<{ id: string; strike: number | null; same: boolean }>;
}

/** Which open options could be part of the new strategy. `same`: the new one would trade this very option now. */
export function adoptions(run: IntradayRun, trades: IntradayTrade[], plan: IntradayPlan, chain: Chain): Adoption[] {
  return trades
    .filter((t) => t.run_id === run.id && isOpenTrade(t) && t.open_lots > 0)
    .map((trade) => {
      const kind = trade.contract_id.endsWith(":CE") ? "CE" : "PE";
      const fits = plan.legs
        .filter((l) => l.side === trade.side && l.kind === kind)
        .map((l) => {
          const strike = strikeNow(l, chain)?.strike ?? null;
          return { id: l.id, strike, same: strike !== null && strike === strikeOf(trade.contract_id) };
        });
      return { trade, fits: fits.sort((a, b) => Number(b.same) - Number(a.same)) };
    });
}

/** What is ticked to start with: the same option, and never two options for one leg. */
export function firstChoice(list: Adoption[]): Record<string, string> {
  const chosen: Record<string, string> = {};
  for (const { trade, fits } of list) {
    const leg = fits.find((f) => f.same && !Object.values(chosen).includes(f.id));
    if (leg) chosen[trade.id] = leg.id;
  }
  return chosen;
}

/** Strategies that were left running when another one was chosen. */
export function leftRunning(before: IntradayState, next: string | null, mode: string): IntradayRun[] {
  return before.buttons.active === next ? [] : before.runs.filter((r) => r.open && r.current && r.trading_mode === mode && r.plan_id !== next);
}
