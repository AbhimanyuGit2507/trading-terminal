import { describe, expect, it } from "vitest";
import type { IntradayLevel, IntradayPlan, IntradayRun, IntradayTrade } from "@/lib/api/types";
import { adoptions, currentRun, firstChoice, firstPlace, markersOf, openRuns, pct, sliderRange, toStep } from "@/lib/intradayRuns";

const run = (over: Partial<IntradayRun>): IntradayRun => ({ id: "r", current: true, symbol: "NIFTY", trading_mode: "PAPER_LIVE", open: true, closed: false, running: ["UP"], ...over }) as IntradayRun;
const level = (over: Partial<IntradayLevel>): IntradayLevel => ({ id: "l", run_id: "r", button: "RUN", kind: "STOP", symbol: "NIFTY", level: 24000, status: "WAITING", ...over }) as IntradayLevel;

describe("running strategies", () => {
  it("finds the one of the page by index and money", () => {
    const runs = [run({ id: "a", symbol: "SENSEX" }), run({ id: "b", trading_mode: "DHAN_LIVE" }), run({ id: "c" }), run({ id: "d", current: false })];
    expect(currentRun(runs, { symbol: "NIFTY", expiry: "", mode: "PAPER_LIVE" })?.id).toBe("c");
    expect(openRuns([runs[3]!, runs[2]!], "PAPER_LIVE").map((r) => r.id)).toEqual(["c", "d"]);
    expect(openRuns(runs, "DHAN_LIVE").map((r) => r.id)).toEqual(["b"]);
  });

  it("offers open options for the legs of the new strategy, each leg once", () => {
    const chain = { atm: 24000, strikes: [23950, 24000, 24050, 24100], rows: {} };
    const plan = { id: "n", name: "New", legs: [{ id: "1", side: "SELL", kind: "CE", offset: 1, lots: 1 }, { id: "2", side: "BUY", kind: "CE", offset: 2, lots: 1 }] } as IntradayPlan;
    const trade = (id: string, side: string, strike: number, kind = "CE") =>
      ({ id, run_id: "r", side, status: "OPEN", open_lots: 1, contract_id: `NSE_FNO:NIFTY:2026-12-29:${strike}:${kind}` }) as IntradayTrade;
    const list = adoptions(run({}), [trade("same", "SELL", 24050), trade("again", "SELL", 24050), trade("near", "BUY", 24050), trade("put", "SELL", 24000, "PE"), { ...trade("gone", "SELL", 24050), status: "CLOSED" }], plan, chain);
    expect(list.map((a) => [a.trade.id, a.fits.map((f) => f.id)])).toEqual([["same", ["1"]], ["again", ["1"]], ["near", ["2"]], ["put", []]]);
    expect(firstChoice(list)).toEqual({ same: "1" });
  });
});

describe("the slider", () => {
  it("shows the markers of its own strategy that still count", () => {
    const all = [level({}), level({ id: "up", kind: "ENTRY", button: "UP" }), level({ id: "x", run_id: "other", kind: "TARGET" }), level({ id: "off", kind: "TRAIL", status: "OFF" })];
    expect(Object.entries(markersOf(all, "r")).map(([k, l]) => [k, l.id])).toEqual([["STOP", "l"], ["UP", "up"]]);
    expect(markersOf(all, undefined)).toEqual({});
  });

  it("keeps the price in the middle and every marker on it", () => {
    const near = sliderRange("INDEX", 24000, []);
    expect([near.min, near.max]).toEqual([23856, 24144]);
    const far = sliderRange("INDEX", 24000, [24400]);
    expect(far.max).toBeGreaterThan(24400);
    expect(far.max - 24000).toBeCloseTo(24000 - far.min);
    expect(sliderRange("PCT", 1, [-8]).min).toBeLessThan(-8);
  });

  it("starts a marker on the side where it makes sense", () => {
    expect(firstPlace("UP", "INDEX", 24000, [])).toBe(24048);
    expect(firstPlace("DOWN", "INDEX", 24000, [])).toBe(23952);
    expect(firstPlace("TARGET", "INDEX", 24000, ["UP"])).toBe(24096);
    expect(firstPlace("TARGET", "INDEX", 24000, ["DOWN"])).toBe(23904);
    expect(firstPlace("STOP", "INDEX", 24000, ["DOWN"])).toBe(24048);
    expect(firstPlace("STOP", "PCT", 0.5, ["DOWN"])).toBe(-1);
    expect(firstPlace("TARGET", "PCT", 0.5, [])).toBe(2);
    expect(firstPlace("TRAIL", "PCT", 2.5, ["UP"])).toBe(1.5);
  });

  it("moves in whole steps", () => {
    expect(toStep(24000.37, 0.05)).toBe(24000.35);
    expect([pct(1.5), pct(-2), pct(0)]).toEqual(["+1.5%", "−2%", "0%"]);
  });
});
