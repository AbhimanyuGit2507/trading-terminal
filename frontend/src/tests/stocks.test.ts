import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { StockDay, StockRow, Stocks } from "@/lib/api/types";
import { getIstDateStr } from "@/lib/format";
import { expectedMovePct, findStocks, isIndex, priceDigits, sharesAhead, sortStocks, spotContractId, stockWarning } from "@/lib/stocks";
import { bannedToday, useStocksStore } from "@/stores/stocksStore";

const row = (symbol: string, name: string, day: Partial<StockDay> | null = null, rest: Partial<StockRow> = {}): StockRow =>
  ({ symbol, name, industry: "", lot_size: 1, banned: false, iv_rank: null, iv_percentile: null, iv_days: 0, day, ...rest }) as StockRow;

const LIST = [
  row("ITC", "ITC", { spot: 297, straddle: 11.88, change_pct: 0.5 }),
  row("M&M", "Mahindra & Mahindra", { spot: 3442, change_pct: -1.8 }),
  row("TECHM", "Tech Mahindra", { spot: 890, change_pct: null }),
  row("BAJAJ-AUTO", "Bajaj Auto", { spot: 9000, change_pct: 2 }),
];
const names = (rows: StockRow[]) => rows.map((r) => r.symbol);

describe("stocks", () => {
  it("tells indices from stocks", () => {
    expect([isIndex("NIFTY"), isIndex("ITC")]).toEqual([true, false]);
    expect([spotContractId("SENSEX"), spotContractId("M&M")]).toEqual(["IDX_I:SENSEX:SPOT", "NSE_EQ:M&M:SPOT"]);
    expect([priceDigits("NIFTY"), priceDigits("IDEA")]).toEqual([1, 2]);
  });

  it("finds a stock by symbol or any word of its name, the closest first", () => {
    expect(names(findStocks(LIST, "mahindra"))).toEqual(["M&M", "TECHM"]);
    expect(names(findStocks(LIST, "m&m"))[0]).toBe("M&M");
    expect(names(findStocks(LIST, "bajaj auto"))).toEqual(["BAJAJ-AUTO"]);
    expect(findStocks(LIST, "zzz")).toEqual([]);
    expect(findStocks(LIST, "  ")).toHaveLength(4);
  });

  it("sorts, with missing figures last in both directions", () => {
    expect(names(sortStocks(LIST, "change", true))).toEqual(["BAJAJ-AUTO", "ITC", "M&M", "TECHM"]);
    expect(names(sortStocks(LIST, "change", false))).toEqual(["M&M", "ITC", "BAJAJ-AUTO", "TECHM"]);
  });

  it("works out the expected move, or says nothing", () => {
    expect(expectedMovePct(LIST[0]!.day)).toBeCloseTo(4);
    expect(expectedMovePct(LIST[1]!.day)).toBeNull();
    expect(expectedMovePct(null)).toBeNull();
  });

  it("warns about bans, the expiry day and the week before", () => {
    const ask = (over: object) => stockWarning({ symbol: "ITC", expiry: "2026-12-29", today: "2026-12-28", banned: false, ...over });
    expect(ask({})?.text).toContain("1 day away");
    expect(ask({ today: "2026-12-29" })?.text).toContain("expire today");
    expect(ask({ banned: true })?.text).toContain("ban list");
    expect(ask({ today: "2026-12-14" })).toBeNull();
    expect(ask({ today: "2026-12-30" })).toBeNull();
    expect(ask({ symbol: "NIFTY", banned: true })).toBeNull();
  });

  it("says when a held stock contract is about to become shares", () => {
    const held = (id: string | null) => sharesAhead(id, "2026-12-28");
    expect(held("NSE_FNO:ITC:2026-12-29:297.5:CE")).toBe("Ends tomorrow in real ITC shares, not cash. Close it before then.");
    expect(held("NSE_FNO:M&M:2026-12-28:FUT")).toContain("Ends today");
    expect(held("NSE_FNO:ITC:2027-01-25:300:CE")).toBeNull();
    expect(held("NSE_FNO:NIFTY:2026-12-29:26000:CE")).toBeNull();
    expect(held("NSE_EQ:ITC:SPOT")).toBeNull();
    expect(held(null)).toBeNull();
  });

  describe("what this browser remembers", () => {
    beforeEach(() => {
      const kept = new Map<string, string>();
      const localStorage = { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => kept.set(k, v) };
      vi.stubGlobal("window", { localStorage });
      useStocksStore.setState({ starred: [], recent: [], data: null });
    });

    afterEach(() => vi.unstubAllGlobals());

    it("keeps stars and the last six stocks", () => {
      const store = useStocksStore.getState();
      store.toggleStar("ITC");
      for (const s of ["A", "B", "C", "D", "E", "F", "G", "C"]) store.used(s);
      useStocksStore.setState({ starred: [], recent: [] });
      useStocksStore.getState().restore();
      expect(useStocksStore.getState().starred).toEqual(["ITC"]);
      expect(useStocksStore.getState().recent).toEqual(["C", "G", "F", "E", "D", "B"]);
      window.localStorage.setItem("tradefastly_stocks_v1", "not json");
      expect(() => useStocksStore.getState().restore()).not.toThrow();
    });

    it("only trusts a ban list of today", () => {
      const data = { ban_day: getIstDateStr(), stocks: [row("SAIL", "SAIL", null, { banned: true })] } as unknown as Stocks;
      expect([bannedToday(data, "SAIL"), bannedToday(data, "ITC")]).toEqual([true, false]);
      expect(bannedToday({ ...data, ban_day: "2020-01-01" }, "SAIL")).toBe(false);
    });
  });
});
