import type { IntradayPlan, IntradayPlanLeg, OptionChainRow, StrategyLeg, StrategyResponse } from "@/lib/api/types";
import { isPriced } from "@/lib/prices";

export type Direction = "UP" | "DOWN" | "SIDEWAYS";

const leg = (
  id: string,
  side: IntradayPlanLeg["side"],
  kind: IntradayPlanLeg["kind"],
  offset: number,
  link: "up" | "down"
): IntradayPlanLeg => ({ id, side, kind, offset, lots: 1, premium: null, up: link === "up", down: link === "down" });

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
      premium: isPriced(l.entry_price) ? l.entry_price : null,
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

export interface ChosenLeg {
  id: string;
  side: "BUY" | "SELL";
  kind: "CE" | "PE";
  lots: number;
  strike: number;
  contractId: string;
  price: number;
}

export interface Chain {
  atm: number;
  strikes: readonly number[];
  rows: Record<number, OptionChainRow>;
}

const FAR_OFF = 0.5; // an option this far from the wanted price is not what was meant

/** The real options behind a button right now, or why it can't be pressed. */
export function chooseLegs(
  legs: IntradayPlanLeg[],
  chain: Chain,
  how: { boost: number; matchPremium: boolean }
): { legs: ChosenLeg[]; problem: string | null } {
  const at = chain.strikes.indexOf(chain.atm);
  if (legs.length === 0) return { legs: [], problem: "No legs are linked to this button." };
  if (at < 0) return { legs: [], problem: "The strike at the money is not known yet." };
  const chosen: ChosenLeg[] = [];
  let problem: string | null = null;
  const priceAt = (strike: number, kind: "CE" | "PE") => {
    const row = chain.rows[strike];
    const price = row ? (kind === "CE" ? row.ce_ltp : row.pe_ltp) : 0;
    return isPriced(price) ? price : 0;
  };
  for (const l of legs) {
    const name = `${l.side === "BUY" ? "buy" : "sell"} ${l.kind}`;
    let strike = chain.strikes[at + l.offset];
    if (how.matchPremium && l.premium) {
      const wanted = l.premium;
      const taken = new Set(chosen.filter((c) => c.kind === l.kind).map((c) => c.strike));
      const priced = chain.strikes.filter((k) => !taken.has(k) && priceAt(k, l.kind) > 0);
      strike = priced.reduce<number | undefined>(
        (best, k) => (best === undefined || Math.abs(priceAt(k, l.kind) - wanted) < Math.abs(priceAt(best, l.kind) - wanted) ? k : best),
        undefined
      ) as number;
      if (strike === undefined || Math.abs(priceAt(strike, l.kind) - wanted) > wanted * FAR_OFF) {
        problem ??= `No ${l.kind} costs about ₹${wanted}. Change it in Configure, or switch off "Match premium".`;
        continue;
      }
    }
    const row = strike === undefined ? undefined : chain.rows[strike];
    const contractId = row ? (l.kind === "CE" ? row.ce_contract_id : row.pe_contract_id) : null;
    if (strike === undefined || !contractId) {
      problem ??= `The strike to ${name} is not in the list. Choose one nearer to the money in Configure.`;
      continue;
    }
    const price = priceAt(strike, l.kind);
    if (!price) problem ??= `${strike} ${l.kind} has no price right now.`;
    if (chosen.some((c) => c.contractId === contractId)) problem ??= "Two legs came out at the same strike. Move them apart in Configure.";
    chosen.push({ id: l.id, side: l.side, kind: l.kind, lots: l.lots * how.boost, strike, contractId, price });
  }
  return { legs: chosen, problem };
}

/** "Buy 25000 PE, sell 25100 PE": in the order they are sent. */
export function legsText(legs: ChosenLeg[]): string {
  const text = [...legs]
    .sort((a, b) => Number(a.side === "SELL") - Number(b.side === "SELL"))
    .map((l) => `${l.side === "BUY" ? "buy" : "sell"} ${l.strike} ${l.kind}${l.lots > 1 ? ` × ${l.lots}` : ""}`)
    .join(", ");
  return text && text[0]!.toUpperCase() + text.slice(1);
}

/** Money received (above 0) or paid for these legs. */
export function netPremium(legs: ChosenLeg[], lotSize: number): number {
  return legs.reduce((sum, l) => sum + (l.side === "SELL" ? 1 : -1) * l.price * l.lots * lotSize, 0);
}

export function offsetText(offset: number): string {
  return offset === 0 ? "ATM" : `ATM ${offset > 0 ? "+" : "−"}${Math.abs(offset)}`;
}
