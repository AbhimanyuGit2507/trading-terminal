import { describe, expect, it } from "vitest";
import type { ScreenerRow } from "@/lib/api/types";
import { READY_SCREENERS, blankScreener, columnsOf, rangeText, sameFilters, screen } from "@/lib/screener";

const row = (symbol: string, more: Partial<ScreenerRow> = {}): ScreenerRow => ({
  symbol, name: symbol, sector: "IT", indices: [], lot_size: 100, banned: false, price: 100, change: 1, change_pct: 1, volume: 10,
  market_cap: 1000, pe: 20, from_high_pct: -5, from_low_pct: 5, iv: null, iv_rank: null, build_up: null, oi_change_pct: null, option_lots: null, ...more,
});
const ROWS = [
  row("A", { market_cap: 10, sector: "Oil", change_pct: -2 }),
  row("B", { market_cap: 30, indices: ["NIFTY 50"], pe: null }),
  row("C", { market_cap: 20, change_pct: null, build_up: "LONG_BUILDUP" }),
  row("D", { market_cap: null }),
];
const names = (by: Partial<ReturnType<typeof blankScreener>>) => screen(ROWS, { ...blankScreener("x"), ...by }).map((r) => r.symbol).join("");

describe("the stock screener", () => {
  it("sorts by size, with unknown figures last whichever way", () => {
    expect(names({})).toBe("BCAD");
    expect(names({ descending: false })).toBe("ACBD");
  });

  it("keeps only what passes every filter", () => {
    expect(names({ sectors: ["Oil"] })).toBe("A");
    expect(names({ indices: ["NIFTY 50"] })).toBe("B");
    expect(names({ build_ups: ["LONG_BUILDUP"] })).toBe("C");
    expect(names({ conditions: [{ field: "pe", min: 10, max: null }] })).toBe("CAD"); // B's is not known
    expect(names({ conditions: [{ field: "pe", min: null, max: null }] })).toBe("BCAD"); // nothing entered yet
    expect(names({ conditions: [{ field: "market_cap", min: 15, max: 25 }] })).toBe("C");
  });

  it("takes the first so many, but never a stock without the figure", () => {
    expect(names({ top: 2 })).toBe("BC");
    expect(names({ sort: "change_pct", top: 20 })).toBe("BDA");
  });

  it("shows the columns that matter, and notices a change worth saving", () => {
    expect(columnsOf({ ...blankScreener("x"), conditions: [{ field: "iv", min: 1 }] })).toContain("iv");
    const top = READY_SCREENERS[0]!;
    expect([top.name, top.top, sameFilters(top, { ...top, name: "Other" }), sameFilters(top, { ...top, top: 10 })]).toEqual(["Top 20 stocks", 20, true, false]);
    expect([rangeText("volume", 1000), rangeText("pe", 5, 20), rangeText("price", null, 500)]).toEqual(["from 1,000", "5 to 20", "up to ₹500"]);
  });
});
