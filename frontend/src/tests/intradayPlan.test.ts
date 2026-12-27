import { describe, expect, it } from "vitest";
import type { IntradayPlan, OptionChainRow, StrategyResponse } from "@/lib/api/types";
import { READY_PLANS, chooseLegs, legsOf, legsText, netPremium, planFromStrategy } from "@/lib/intradayPlan";

const STRIKES = Array.from({ length: 21 }, (_, i) => 24500 + i * 50); // 24500 to 25500, 25000 in the middle
const ROWS = Object.fromEntries(
  STRIKES.map((k) => [
    k,
    {
      strike: k, ce_contract_id: `CE${k}`, pe_contract_id: `PE${k}`,
      ce_ltp: Math.max(5, 150 - (k - 25000) / 4), pe_ltp: Math.max(5, 150 + (k - 25000) / 4),
    } as OptionChainRow,
  ])
);
const CHAIN = { atm: 25000, strikes: STRIKES, rows: ROWS };
const PLAIN = { boost: 1, matchPremium: false };
const condor = READY_PLANS[0]! as IntradayPlan;

describe("which options a button trades", () => {
  it("splits an iron condor into its two spreads, and SIDEWAYS takes all", () => {
    const strikes = (press: "UP" | "DOWN" | "SIDEWAYS") => legsText(chooseLegs(legsOf(condor, press), CHAIN, PLAIN).legs);
    expect(strikes("UP")).toBe("Buy 24750 PE, sell 24900 PE");
    expect(strikes("DOWN")).toBe("Buy 25250 CE, sell 25100 CE");
    expect(strikes("SIDEWAYS")).toBe("Buy 24750 PE, buy 25250 CE, sell 24900 PE, sell 25100 CE");
  });

  it("multiplies the lots with boost, and counts the money", () => {
    const { legs } = chooseLegs(legsOf(condor, "UP"), CHAIN, { boost: 3, matchPremium: false });
    expect(legs.map((l) => l.lots)).toEqual([3, 3]);
    expect(netPremium(legs, 65)).toBe((125 - 87.5) * 3 * 65);
  });

  it("finds the strike by its premium, never the same one twice", () => {
    const legs = condor.legs.filter((l) => l.kind === "CE").map((l) => ({ ...l, premium: 100 }));
    const found = chooseLegs(legs, CHAIN, { boost: 1, matchPremium: true });
    expect(found.legs.map((l) => l.price)).toEqual([100, 112.5]);
    expect(chooseLegs(legs, CHAIN, PLAIN).legs.map((l) => l.strike)).toEqual([25100, 25250]);
    const wild = chooseLegs([{ ...legs[0]!, premium: 900 }], CHAIN, { boost: 1, matchPremium: true });
    expect(wild.problem).toContain("No CE costs about ₹900");
  });

  it("says why a button can't be pressed", () => {
    expect(chooseLegs([], CHAIN, PLAIN).problem).toContain("No legs are linked");
    expect(chooseLegs([{ ...condor.legs[0]!, offset: -40 }], CHAIN, PLAIN).problem).toContain("not in the list");
    expect(chooseLegs(condor.legs, { ...CHAIN, atm: 0 }, PLAIN).problem).toContain("not known yet");
    const dead = { ...CHAIN, rows: { ...ROWS, 24900: { ...ROWS[24900]!, pe_ltp: 0 } } };
    expect(chooseLegs(condor.legs, dead, PLAIN).problem).toBe("24900 PE has no price right now.");
    const twice = [condor.legs[0]!, { ...condor.legs[1]!, offset: condor.legs[0]!.offset }];
    expect(chooseLegs(twice, CHAIN, PLAIN).problem).toContain("same strike");
  });
});

describe("a strategy saved in the Builder", () => {
  const leg = (side: string, option_type: string, strike: number | null, more = {}) => ({
    side, option_type, strike, lots: 2, status: "OPEN", enabled: true, expiry: "2026-11-24", forward_at_base: 24012, entry_price: 88, ...more,
  });
  const make = (...legs: unknown[]) => planFromStrategy({ id: "s", name: "Mine", symbol: "NIFTY", legs } as StrategyResponse, 50);
  const links = (...legs: unknown[]) => make(...legs).plan!.legs.map((l) => (l.up ? "UP" : "DOWN"));

  it("becomes distances from the money, so an old one still fits today", () => {
    const { plan, note } = make(leg("SELL", "CE", 24200), leg("BUY", "PE", 23800));
    expect(plan!.legs.map((l) => [l.offset, l.lots, l.premium])).toEqual([[4, 2, 88], [-4, 2, 88]]);
    expect(note).toBeNull();
  });

  it("links each side to the way it earns", () => {
    expect(links(leg("SELL", "PE", 23800), leg("BUY", "PE", 23600), leg("SELL", "CE", 24200), leg("BUY", "CE", 24400))).toEqual(["UP", "UP", "DOWN", "DOWN"]);
    expect(links(leg("BUY", "CE", 24000), leg("SELL", "CE", 24200))).toEqual(["UP", "UP"]); // bull call spread
    expect(links(leg("BUY", "PE", 24000), leg("SELL", "PE", 23800))).toEqual(["DOWN", "DOWN"]);
    expect(links(leg("BUY", "CE", 24000), leg("BUY", "PE", 24000))).toEqual(["UP", "DOWN"]);
  });

  it("tells what can't come along", () => {
    expect(make(leg("BUY", "FUT", null)).plan).toBeNull();
    expect(make(leg("BUY", "FUT", null), leg("BUY", "PE", 24000)).note).toContain("future is left out");
    expect(make(leg("BUY", "CE", 24000), leg("SELL", "CE", 24000, { expiry: "2026-12-29" })).note).toContain("different expiries");
    expect(make(leg("BUY", "CE", 24000, { status: "CLOSED" })).plan).toBeNull();
  });
});
