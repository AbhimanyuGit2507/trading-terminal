import { describe, expect, it } from "vitest";
import type { IntradayLevel } from "@/lib/api/types";
import { type Draft, draftOf, draftProblem, levelIn, levelText, reachedLevels, realText, sameDraft, slotsOf, trailText } from "@/lib/intradayLevels";

const level = (over: Partial<IntradayLevel> = {}): IntradayLevel => ({
  id: "l", day: "2026-12-29", trading_mode: "PAPER_LIVE", button: "UP", kind: "ENTRY", symbol: "NIFTY", above: true, first_level: 24600,
  level: 24600, trail: null, passed: false, trades: true, boost: false, match_premium: false, expiry: "2026-12-29", status: "WAITING",
  message: null, acted_at: null, ...over,
});
const draft = (at: number | null, trades = true): Draft => ({ level: at, trail: null, trades });

describe("levels of the buttons", () => {
  it("knows which side the exits are on", () => {
    const sides = (b: "UP" | "DOWN" | "SIDEWAYS" | "ALL") => slotsOf(b).map((s) => s.above);
    expect(sides("UP")).toEqual([null, true, false]);
    expect(sides("DOWN")).toEqual([null, false, true]);
    expect(sides("SIDEWAYS")).toEqual([null, true, false]);
    expect(slotsOf("ALL").filter((s) => s.rupees).map((s) => s.label)).toEqual(["Overall target", "Overall stop loss"]);
  });

  it("finds a level by button, side, mode and instrument", () => {
    const low = level({ id: "low", button: "SIDEWAYS", kind: "STOP", above: false });
    const [, above, below] = slotsOf("SIDEWAYS");
    expect(levelIn([low], "SIDEWAYS", below!, "PAPER_LIVE", "NIFTY")).toBe(low);
    expect(levelIn([low], "SIDEWAYS", above!, "PAPER_LIVE", "NIFTY")).toBeUndefined();
    expect(levelIn([low], "SIDEWAYS", below!, "DHAN_LIVE", "NIFTY")).toBeUndefined();
    expect(levelIn([low], "SIDEWAYS", below!, "PAPER_LIVE", "SENSEX")).toBeUndefined();
    const overall = level({ button: "ALL", kind: "STOP", symbol: null, above: false, level: -5000, first_level: -5000 });
    expect(levelIn([overall], "ALL", slotsOf("ALL")[1]!, "PAPER_LIVE", "NIFTY")).toBeUndefined();
    expect(levelIn([overall], "ALL", slotsOf("ALL")[3]!, "PAPER_LIVE", "NIFTY")).toBe(overall);
  });

  it("says what a level does", () => {
    expect(levelText(level())).toBe("NIFTY UP: Enter 24,600, trades at once");
    expect(levelText(level({ kind: "TARGET", trades: false }))).toBe("NIFTY UP: Target 24,600, alert only");
    expect(levelText(level({ button: "ALL", kind: "STOP", symbol: null, above: false, level: -5000 }))).toBe("EXIT ALL: Overall stop loss -₹5,000, closes at once");
    expect(trailText(level({ trail: 20, level: 24560 }))).toBe("trailed from 24,600");
    expect(trailText(level({ kind: "TARGET", trail: 20, passed: true }))).toContain("reached");
  });

  it("refuses levels on the wrong side", () => {
    expect(draftProblem("UP", { enter: draft(24600), target: draft(24700), stop: draft(24550) }, 24500)).toBeNull();
    expect(draftProblem("UP", { enter: draft(24600), target: draft(24590), stop: draft(null) }, 24500)).toContain("above the level to enter");
    expect(draftProblem("DOWN", { enter: draft(null), target: draft(24600), stop: draft(null) }, 24500)).toContain("below the price now");
    expect(draftProblem("ALL", { above: draft(null), below: draft(null), target: draft(10), stop: draft(9) }, 24500)).toBeNull();
    expect(draftProblem("ALL", { above: draft(24000) }, 24500)).toContain("Exit above");
  });

  it("asks before real money only about what trades by itself", () => {
    const [enter, target] = slotsOf("UP");
    expect(realText("UP", "NIFTY", [{ slot: enter!, draft: draft(24600, false) }])).toBeNull();
    expect(realText("UP", "NIFTY", [{ slot: target!, draft: draft(null) }])).toBeNull();
    expect(realText("UP", "NIFTY", [{ slot: enter!, draft: draft(24600) }, { slot: target!, draft: draft(24700) }])).toBe(
      "The app will open UP with NIFTY at 24,600, and close UP with NIFTY at 24,700, without asking again."
    );
  });

  it("starts an entry as an alert, and a finished level as empty", () => {
    const [enter, target] = slotsOf("UP");
    expect(draftOf(undefined, enter!).trades).toBe(false);
    expect(draftOf(undefined, target!).trades).toBe(true);
    expect(draftOf(level({ status: "DONE" }), enter!).level).toBeNull();
    expect(draftOf(level({ kind: "STOP", symbol: null, level: -5000 }), target!).level).toBe(5000);
    expect(sameDraft(draft(null, true), draft(null, false))).toBe(true);
    expect(sameDraft(draft(1, true), draft(1, false))).toBe(false);
  });

  it("reports what was reached until it was seen", () => {
    const all = [level({ id: "a", status: "DONE", acted_at: "1" }), level({ id: "b", status: "REACHED", acted_at: "2" }), level({ id: "c" }), level({ id: "d", status: "OFF" })];
    expect(reachedLevels(all, new Set()).map((l) => l.id)).toEqual(["b", "a"]);
    expect(reachedLevels(all, new Set(["b"])).map((l) => l.id)).toEqual(["a"]);
  });
});
