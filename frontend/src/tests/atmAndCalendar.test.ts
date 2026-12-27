import { beforeEach, describe, expect, it } from "vitest";
import type { OptionChainRow, OptionChainSnapshot, WsTickFrame } from "@/lib/api/types";
import { atmFor, atTheMoney, nearestStrike } from "@/lib/atm";
import { addDays, addMonths, isDay, longDay, monthWeeks, weekday } from "@/lib/calendar";
import { chosenAtmStrike } from "@/stores/atm";
import { useMarketStore } from "@/stores/marketStore";
import { useUiStore } from "@/stores/uiStore";

// SENSEX as stored on 24 Dec 2026: the index is nearest 82100, its synthetic future nearest 82200.
const row = (strike: number, ce_ltp: number, pe_ltp: number) =>
  ({
    strike, ce_ltp, pe_ltp, ce_iv: 12, pe_iv: 14, ce_oi: 1, pe_oi: 1, ce_oi_change: 0, pe_oi_change: 0,
    ce_contract_id: `C${strike}`, pe_contract_id: `P${strike}`,
  }) as OptionChainRow;
const rows = [row(82000, 605.05, 442.6), row(82100, 562.1, 483.05), row(82200, 508.3, 546.05), row(82300, 465, 599.8)];
const snapshot = {
  symbol: "SENSEX", exchange: "BSE_FNO", expiry: "2026-12-31", as_of: "2026-12-24T15:29:00+05:30",
  spot: 82121.24, futures_price: 82271.5, forward_price: 82162.25, atm_strike: 82200, expiries: [], rows,
} as unknown as OptionChainSnapshot;

describe("strike at the money", () => {
  beforeEach(() => {
    useUiStore.setState({ atmBasis: "spot" });
    useMarketStore.getState().setSnapshot(snapshot);
  });

  it("follows the chosen price", () => {
    const strikes = rows.map((r) => r.strike);
    const prices = { spot: 82121.24, futuresPrice: 82271.5, forwardPrice: 82162.25 };
    expect(atmFor("spot", prices, strikes)).toEqual({ basis: "spot", strike: 82100 });
    expect(atmFor("fut", prices, strikes)).toEqual({ basis: "fut", strike: 82300 });
    expect(atmFor("synth", prices, strikes)).toEqual({ basis: "synth", strike: 82200 });
  });

  it("never passes another price off as the future", () => {
    expect(atmFor("fut", { spot: 82121, futuresPrice: 0, forwardPrice: 0 }, [82100, 82200])).toEqual({ basis: "spot", strike: 82100 });
    expect(nearestStrike(0, [82100])).toBe(0);
    expect(nearestStrike(82121, [])).toBe(0);
  });

  it("is worked out from the spot price, also when the server names another strike", () => {
    const s = useMarketStore.getState();
    expect([s.atmStrike, s.straddlePremium, s.atmIv]).toEqual([82100, 1045.15, 13]);
    useUiStore.setState({ atmBasis: "synth" });
    expect(chosenAtmStrike()).toBe(82200);
    expect(atTheMoney(rows[2]).straddlePremium).toBe(1054.35);
    expect(atTheMoney(undefined)).toEqual({ atmIv: 0, straddlePremium: 0 });
  });

  it("moves with every live price", () => {
    const tick = (change: object) =>
      useMarketStore.getState().applyTickFrame({
        type: "tick", symbol: "SENSEX", chain_expiry: "2026-12-31", chain_deltas: rows, leg_quotes: {}, ...change,
      } as unknown as WsTickFrame);
    tick({ spot: 82260, futures_price: 82010, forward_price: 82110 });
    expect(useMarketStore.getState().atmStrike).toBe(82300);
    useUiStore.setState({ atmBasis: "fut" });
    expect(chosenAtmStrike()).toBe(82000);
    useUiStore.setState({ atmBasis: "synth" });
    expect(chosenAtmStrike()).toBe(82100);
  });
});

describe("calendar", () => {
  it("lays a month out from Monday", () => {
    const weeks = monthWeeks("2026-12");
    expect(weeks[0]).toEqual([null, "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"]);
    expect(weeks.flat().filter(Boolean)).toHaveLength(31);
    expect(weeks.every((w) => w.length === 7)).toBe(true);
    expect(monthWeeks("2028-02").flat().filter(Boolean)).toHaveLength(29);
    expect(monthWeeks("2027-02")).toHaveLength(4); // starts on Monday, exactly four weeks
  });

  it("counts days and months without a time zone", () => {
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
    expect(addMonths("2026-12-31", 2)).toBe("2027-02-28");
    expect(addMonths("2026-01-31", -1)).toBe("2025-12-31");
    expect(addMonths("2026-05-15", -12)).toBe("2025-05-15");
    expect([weekday("2026-12-28"), weekday("2026-12-27")]).toEqual([0, 6]);
    expect([isDay("2026-12-24"), isDay(""), isDay("2026-13-01")]).toEqual([true, false, false]);
    expect(longDay("2026-12-24")).toBe("24 Dec 2026");
  });
});
