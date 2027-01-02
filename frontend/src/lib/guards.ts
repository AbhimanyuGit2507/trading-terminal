import type { GuardAlert, GuardLevel, GuardMode, GuardsState, StrategyGuard } from "@/lib/api/types";
import { formatInr } from "@/lib/format";

export const MODES: ReadonlyArray<{ value: GuardMode; label: string; what: string }> = [
  { value: "MANUAL", label: "Manual", what: "The line only shows that a level is reached. You close it yourself." },
  { value: "ASSISTED", label: "Assisted", what: "An alarm with sound on every page, with one button that closes it at once." },
  { value: "AUTOMATIC", label: "Automatic", what: "The app closes it by itself at the market price. It does not ask you." },
];

export const modeName = (mode: GuardMode): string => MODES.find((m) => m.value === mode)!.label;

export type LevelKind = "stop" | "target";
export const LEVEL_NAME: Record<LevelKind, string> = { stop: "SL", target: "Target" };

/** "₹5,000", or "2% (₹3,200)" when it was set in per cent of the margin. */
export function levelText(level: GuardLevel | null | undefined): string {
  if (!level) return "--";
  return level.unit === "PCT" ? `${level.value}% (${formatInr(level.rupees)})` : formatInr(level.rupees);
}

export function hasLevels(guard: StrategyGuard): boolean {
  return Boolean(guard.stop || guard.target || guard.legs.some((l) => l.stop || l.target));
}

/** Something is watched or asked, so the page must keep looking. */
export function needsWatching(state: GuardsState | null): boolean {
  return state?.guards.some((g) => g.legs.length > 0 && (hasLevels(g) || g.alerts.length > 0)) ?? false;
}

export interface Ringing {
  guard: StrategyGuard;
  alert: GuardAlert;
}

/** What asks for an answer now, real money first. */
export function ringing(state: GuardsState | null): Ringing[] {
  const all = (state?.guards ?? []).flatMap((guard) =>
    guard.alerts.filter((a) => a.state === "RINGING").map((alert) => ({ guard, alert }))
  );
  return all.sort((a, b) => Number(b.guard.real) - Number(a.guard.real));
}

/** Strategies in which the server closed something since the last look. */
export function newExits(before: GuardsState | null, now: GuardsState): string[] {
  const old = new Map(before?.guards.map((g) => [g.strategy_id, g]));
  const closing = (g: StrategyGuard | undefined) => g?.alerts.some((a) => a.state === "EXITING") ?? false;
  return now.guards
    .filter((g) => {
      const was = old.get(g.strategy_id);
      return g.exits !== (was?.exits ?? 0) || closing(g) !== closing(was);
    })
    .map((g) => g.strategy_id);
}

// --- Slippage ------------------------------------------------------------------------------------

export const SLIPPAGE_HELP =
  "How much worse the order was done than the option's price when you gave the command, without the part Nifty moved meanwhile";

/** "+1.2%" is lost, "−0.3%" is gained. */
export function slippageText(pct: number | null | undefined): string {
  if (pct == null) return "--";
  const shown = Math.abs(pct).toFixed(1);
  if (shown === "0.0") return "0.0%";
  return `${pct > 0 ? "+" : "−"}${shown}%`;
}

export function slippageTone(pct: number | null | undefined): string {
  const text = slippageText(pct);
  return text.startsWith("+") ? "text-rose-400" : text.startsWith("−") ? "text-emerald-400" : "text-slate-400";
}
