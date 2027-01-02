import { describe, expect, it } from "vitest";
import type { BacktestLegRule, OrderLine, StrategyResponse } from "@/lib/api/types";
import { READY_PLANS } from "@/lib/intradayPlan";
import { byPress, daysOf, statusText } from "@/lib/orderHistory";
import { PRESET_LEGS, STRATEGY_PRESETS } from "@/lib/presets";
import { READY_STRATEGIES, applyReady, newLeg, newRequest } from "@/lib/strategies";
import { shapeOf, shapeOfRules, shapeOfSaved } from "@/lib/strategyShape";

const request = newRequest("2026-12-01", "2026-12-31");

describe("strategy pictures", () => {
  it("says in which market each ready-made one earns, and whether its loss has a limit", () => {
    expect(STRATEGY_PRESETS.map((p) => [p.key, shapeOf(PRESET_LEGS[p.key]).view, shapeOf(PRESET_LEGS[p.key]).lossLimited])).toEqual([
      ["short_straddle", "quiet", false],
      ["long_straddle", "move", true],
      ["short_strangle", "quiet", false],
      ["iron_fly", "quiet", true],
      ["iron_condor", "quiet", true],
      ["bull_call_spread", "rise", true],
      ["bear_put_spread", "fall", true],
      ["calendar_spread", "quiet", true],
    ]);
    expect(READY_PLANS.map((p) => shapeOf(p.legs).view)).toEqual(["quiet", "move", "quiet"]);
    expect(READY_STRATEGIES.map((r) => shapeOfRules(applyReady(r, request)).view)).toEqual(["quiet", "quiet", "quiet", "quiet", "move", "move", "quiet"]);
  });

  it("draws a breakout twice: after a rise and after a fall", () => {
    const orb = READY_STRATEGIES.find((r) => r.id === "orb_buy")!;
    expect(shapeOfRules(applyReady(orb, request)).curves).toHaveLength(2);
  });

  it("finds strikes chosen by price, delta or straddle", () => {
    const by = (strike_selection: BacktestLegRule["strike_selection"], target_value: number) =>
      shapeOfRules({ ...request, legs: [{ ...newLeg("CE", "SELL"), strike_selection, target_value }, { ...newLeg("PE", "SELL"), strike_selection, target_value }] });
    for (const shape of [by("PREMIUM", 60), by("DELTA", 0.2), by("STRADDLE_WIDTH", 1)]) {
      expect([shape.view, shape.lossLimited]).toEqual(["quiet", false]);
      expect(Math.max(...shape.curves[0]!.map((p) => p[1]))).toBeGreaterThan(0);
    }
  });

  it("draws a saved strategy from its own legs, open or closed", () => {
    const leg = { leg_id: "1", contract_id: "x", symbol: "NIFTY", expiry: "2027-01-05", strike: 26000, option_type: "PE", side: "SELL", lot_size: 65, entry_price: 120, entry_time: "2026-12-31T05:00:00Z" };
    const saved = { legs: [{ ...leg, lots: 1, entry_iv: 0.12, enabled: true, status: "OPEN", forward_at_base: 26010 }], closed_legs: [], created_at: "2026-12-31T05:00:00Z" } as unknown as StrategyResponse;
    expect(shapeOfSaved(saved)).toMatchObject({ view: "rise", lossLimited: false });
    const closed = { ...saved, legs: [], closed_legs: [{ ...leg, lots_closed: 1 }] } as unknown as StrategyResponse;
    expect(shapeOfSaved(closed)).toMatchObject({ view: "rise" });
    expect(shapeOfSaved({ ...saved, legs: [], closed_legs: [] })).toBeNull();
  });
});

describe("orders list", () => {
  const none = { from: "", to: "" };
  it("counts weeks from Monday and months from the 1st", () => {
    expect(daysOf("today", "2026-12-31", none)).toEqual({ since: "2026-12-31", until: "2026-12-31" });
    expect(daysOf("week", "2026-12-31", none).since).toBe("2026-12-28");
    expect(daysOf("week", "2027-01-03", none).since).toBe("2026-12-28"); // a Sunday
    expect(daysOf("month", "2026-12-31", none).since).toBe("2026-12-01");
    expect(daysOf("all", "2026-12-31", none)).toEqual({ since: null, until: null });
    expect(daysOf("dates", "2026-12-31", { from: "2026-12-20", to: "2026-12-10" })).toEqual({ since: "2026-12-10", until: "2026-12-20" });
  });

  it("puts orders of one press together, each account on its own", () => {
    const o = (id: string, press: string, account_name: string | null = null) => ({ id, press, account_name }) as OrderLine;
    expect(byPress([o("4", "b"), o("3", "a", "Mum"), o("2", "a"), o("1", "a")]).map((p) => p.map((x) => x.id))).toEqual([["4"], ["3"], ["1", "2"]]);
  });

  it("joins the exits of one Assisted set", () => {
    const exit = (id: string, at: string, group_name = "Assisted UP") =>
      ({ id, press: id, at, group_name, group_id: "intraday", step: "CLOSED", reason: "Stop loss", money: "paper", account_name: null }) as OrderLine;
    const found = byPress([exit("4", "2026-12-31T06:00:30Z"), exit("3", "2026-12-31T06:00:02Z"), exit("2", "2026-12-31T06:00:01Z"), exit("1", "2026-12-31T06:00:00Z", "Assisted DOWN")]);
    expect(found.map((p) => p.map((x) => x.id))).toEqual([["4"], ["2", "3"], ["1"]]);
  });

  it("explains an order that did not simply fill", () => {
    const o = (status: string, filled: number) => ({ status, filled, quantity: 65 }) as OrderLine;
    expect(statusText(o("TRADED", 65))).toBeNull();
    expect(statusText(o("REJECTED", 0))).toBe("Refused");
    expect(statusText(o("PART_TRADED", 30))).toBe("Waiting at Dhan, 30 of 65 filled");
  });
});
