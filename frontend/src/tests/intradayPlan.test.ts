import { describe, expect, it } from "vitest";
import type { OptionChainRow, StrategyResponse } from "@/lib/api/types";
import { planFromStrategy, strikeNow } from "@/lib/intradayPlan";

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

describe("the strike a leg means now", () => {
  it("counts from the one at the money", () => {
    expect(strikeNow({ kind: "CE", offset: 2 }, CHAIN)).toEqual({ strike: 25100, price: 125 });
    expect(strikeNow({ kind: "PE", offset: -2 }, CHAIN)).toEqual({ strike: 24900, price: 125 });
  });

  it("is not known outside the list or without the strike at the money", () => {
    expect(strikeNow({ kind: "PE", offset: -40 }, CHAIN)).toBeNull();
    expect(strikeNow({ kind: "PE", offset: 0 }, { ...CHAIN, atm: 0 })).toBeNull();
    const dead = { ...CHAIN, rows: { ...ROWS, 24900: { ...ROWS[24900]!, pe_ltp: 0 } } };
    expect(strikeNow({ kind: "PE", offset: -2 }, dead)).toEqual({ strike: 24900, price: 0 });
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
    expect(plan!.legs.map((l) => [l.offset, l.lots])).toEqual([[4, 2], [-4, 2]]);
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
