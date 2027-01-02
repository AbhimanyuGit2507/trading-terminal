import { describe, expect, it } from "vitest";
import type { IntradayLevel } from "@/lib/api/types";
import { ALL_SLOTS, type Draft, draftOf, draftProblem, levelIn, levelText, reachedLevels, realText, sameDraft, trailText } from "@/lib/intradayLevels";

const level = (over: Partial<IntradayLevel> = {}): IntradayLevel => ({
  id: "l", day: "2026-12-29", trading_mode: "PAPER_LIVE", button: "UP", kind: "ENTRY", symbol: "NIFTY", above: true, first_level: 24600,
  level: 24600, trail: null, passed: false, trades: true, boost: false, match_premium: false, expiry: "2026-12-29", status: "WAITING",
  message: null, acted_at: null, ...over,
});
const draft = (at: number | null, trades = true): Draft => ({ level: at, trail: null, trades });

describe("levels of the buttons", () => {
  it("finds a limit by side, mode and instrument", () => {
    const low = level({ id: "low", button: "ALL", kind: "STOP", above: false });
    const [above, below, , stop] = ALL_SLOTS;
    expect(levelIn([low], below!, "PAPER_LIVE", "NIFTY")).toBe(low);
    expect(levelIn([low], above!, "PAPER_LIVE", "NIFTY")).toBeUndefined();
    expect(levelIn([low], below!, "DHAN_LIVE", "NIFTY")).toBeUndefined();
    expect(levelIn([low], below!, "PAPER_LIVE", "SENSEX")).toBeUndefined();
    const overall = level({ button: "ALL", kind: "STOP", symbol: null, above: false, level: -5000, first_level: -5000 });
    expect(levelIn([overall], below!, "PAPER_LIVE", "NIFTY")).toBeUndefined();
    expect(levelIn([overall], stop!, "PAPER_LIVE", "NIFTY")).toBe(overall);
  });

  it("says what a level does", () => {
    expect(levelText(level())).toBe("NIFTY UP: Enter UP 24,600, trades at once");
    expect(levelText(level({ kind: "TARGET", trades: false }))).toBe("NIFTY UP: Target 24,600, alert only");
    expect(levelText(level({ button: "ALL", kind: "STOP", symbol: null, above: false, level: -5000 }))).toBe("EXIT ALL: Overall stop loss -₹5,000, closes at once");
    expect(trailText(level({ trail: 20, level: 24560 }))).toBe("trailed from 24,600");
    expect(trailText(level({ kind: "TARGET", trail: 20, passed: true }))).toContain("reached");
  });

  it("refuses limits on the wrong side", () => {
    expect(draftProblem({ above: draft(null), below: draft(null), target: draft(10), stop: draft(9) }, 24500)).toBeNull();
    expect(draftProblem({ above: draft(24000) }, 24500)).toContain("Exit above");
  });

  it("asks before real money only about what trades by itself", () => {
    const [above, , target] = ALL_SLOTS;
    expect(realText("NIFTY", [{ slot: above!, draft: draft(24600, false) }])).toBeNull();
    expect(realText("NIFTY", [{ slot: target!, draft: draft(null) }])).toBeNull();
    expect(realText("NIFTY", [{ slot: above!, draft: draft(24600) }, { slot: target!, draft: draft(5000) }])).toBe(
      "The app will close every NIFTY trade with NIFTY at 24,600, and close every trade with a profit of ₹5,000, without asking again."
    );
  });

  it("starts a finished level as empty", () => {
    const [, , , stop] = ALL_SLOTS;
    expect(draftOf(undefined, stop!).trades).toBe(true);
    expect(draftOf(level({ status: "DONE" }), stop!).level).toBeNull();
    expect(draftOf(level({ kind: "STOP", symbol: null, level: -5000 }), stop!).level).toBe(5000);
    expect(sameDraft(draft(null, true), draft(null, false))).toBe(true);
    expect(sameDraft(draft(1, true), draft(1, false))).toBe(false);
  });

  it("reports what was reached until it was seen", () => {
    const all = [level({ id: "a", status: "DONE", acted_at: "1" }), level({ id: "b", status: "REACHED", acted_at: "2" }), level({ id: "c" }), level({ id: "d", status: "OFF" })];
    expect(reachedLevels(all, new Set()).map((l) => l.id)).toEqual(["b", "a"]);
    expect(reachedLevels(all, new Set(["b"])).map((l) => l.id)).toEqual(["a"]);
  });
});
