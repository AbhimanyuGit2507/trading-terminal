import type { IntradayPlan, IntradayPlanLeg, OptionChainRow, StrategyLeg, StrategyResponse } from "@/lib/api/types";
import { isPriced } from "@/lib/prices";

export type Direction = "UP" | "DOWN" | "SIDEWAYS";

const leg = (
  id: string,
  side: IntradayPlanLeg["side"],
  kind: IntradayPlanLeg["kind"],
  offset: number,
  link: "up" | "down"
): IntradayPlanLeg => ({ id, side, kind, offset, lots: 1, up: link === "up", down: link === "down" });

/** To start with, for someone who has not saved a strategy yet. */
export const READY_PLANS: ReadonlyArray<IntradayPlan & { about: string }> = [
  {
    id: "ready-condor",
    name: "Iron condor",
    about: "Sells options and buys cheaper ones as protection. UP uses the puts, DOWN the calls, SIDEWAYS all four.",
    legs: [leg("1", "SELL", "PE", -2, "up"), leg("2", "BUY", "PE", -5, "up"), leg("3", "SELL", "CE", 2, "down"), leg("4", "BUY", "CE", 5, "down")],
  },
  {
    id: "ready-buy",
    name: "Buy call or put",
    about: "UP buys a call, DOWN buys a put. SIDEWAYS buys both, which needs a big move to earn.",
    legs: [leg("1", "BUY", "CE", 0, "up"), leg("2", "BUY", "PE", 0, "down")],
  },
  {
    id: "ready-strangle",
    name: "Sell strangle",
    about: "UP sells a put, DOWN sells a call, SIDEWAYS sells both. No protection, so the loss has no limit.",
    legs: [leg("1", "SELL", "PE", -3, "up"), leg("2", "SELL", "CE", 3, "down")],
  },
];

/** The legs a button trades. SIDEWAYS is the whole strategy. */
export function legsOf(plan: IntradayPlan, press: Direction): IntradayPlanLeg[] {
  return press === "SIDEWAYS" ? plan.legs : plan.legs.filter((l) => (press === "UP" ? l.up : l.down));
}

/** Which way the calls, or the puts, of a strategy earn. */
function linkOf(legs: IntradayPlanLeg[], kind: "CE" | "PE"): { up: boolean; down: boolean } {
  const mine = legs.filter((l) => l.kind === kind);
  const average = (side: "BUY" | "SELL") => {
    const those = mine.filter((l) => l.side === side);
    return those.length ? those.reduce((sum, l) => sum + l.offset, 0) / those.length : null;
  };
  const sold = average("SELL");
  const bought = average("BUY");
  // A spread earns towards its sold strike. Alone, a bought call or a sold put earns when it goes up.
  const up = sold !== null && bought !== null ? sold > bought : (sold === null) === (kind === "CE");
  return { up, down: !up };
}

/** A strategy from the Builder as distances from the money, so that it fits any day, index or stock. */
export function planFromStrategy(strategy: StrategyResponse, strikeStep: number): { plan: IntradayPlan | null; note: string | null } {
  const open = strategy.legs.filter((l) => l.status === "OPEN" && l.enabled);
  const options = open.filter((l): l is StrategyLeg & { strike: number; option_type: "CE" | "PE" } => l.option_type !== "FUT" && l.strike != null);
  if (options.length === 0) return { plan: null, note: "It has no open options." };
  if (options.length > 8) return { plan: null, note: "It has more than 8 options." };
  const center = options.find((l) => l.forward_at_base)?.forward_at_base;
  if (!center || strikeStep <= 0) return { plan: null, note: "The price it was made at is not known." };
  const atm = Math.round(center / strikeStep) * strikeStep;
  const legs = options.map(
    (l, i): IntradayPlanLeg => ({
      id: String(i + 1),
      side: l.side,
      kind: l.option_type,
      offset: Math.max(-60, Math.min(60, Math.round((l.strike - atm) / strikeStep))),
      lots: l.lots,
      up: false,
      down: false,
    })
  );
  const notes = [];
  if (options.length < open.length) notes.push("Its future is left out: this page trades options.");
  if (new Set(options.map((l) => l.expiry)).size > 1) notes.push("Its options had different expiries. Here all of them use the expiry chosen on the page.");
  return {
    plan: { id: strategy.id, name: strategy.name, legs: legs.map((l) => ({ ...l, ...linkOf(legs, l.kind) })) },
    note: notes.join(" ") || null,
  };
}

export interface Chain {
  atm: number;
  strikes: readonly number[];
  rows: Record<number, OptionChainRow>;
}

/** The option a leg means right now, as far as this screen knows. The server chooses when a button is pressed. */
export function strikeNow(leg: Pick<IntradayPlanLeg, "kind" | "offset">, chain: Chain): { strike: number; price: number } | null {
  const at = chain.strikes.indexOf(chain.atm);
  const strike = at < 0 ? undefined : chain.strikes[at + leg.offset];
  if (strike === undefined) return null;
  const row = chain.rows[strike];
  const price = row ? (leg.kind === "CE" ? row.ce_ltp : row.pe_ltp) : 0;
  return { strike, price: isPriced(price) ? price : 0 };
}

export function offsetText(offset: number): string {
  return offset === 0 ? "ATM" : `ATM ${offset > 0 ? "+" : "−"}${Math.abs(offset)}`;
}
