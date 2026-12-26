import { describe, expect, it } from "vitest";
import type { BacktestRunResponse, CompareResponse, TogetherResponse } from "@/lib/api/types";
import {
  applyReady,
  backtestVerdict,
  compareVerdict,
  describeStrategy,
  hiddenSettings,
  newRequest,
  READY_STRATEGIES,
  requestProblem,
  togetherVerdict,
  valuesToTry,
  varyFieldsFor,
} from "@/lib/strategies";

const base = newRequest("2026-01-01", "2026-06-30");
const ready = (id: string) => applyReady(READY_STRATEGIES.find((r) => r.id === id)!, { ...base, symbol: "SENSEX", overall_sl_inr: 5000 });

function result(pnls: number[], worse: number | null = 1): BacktestRunResponse {
  return {
    total_pnl: pnls.reduce((a, b) => a + b, 0),
    worse_fills_pnl: worse,
    trades: pnls.map((net_pnl) => ({ net_pnl, old_price: false })),
  } as BacktestRunResponse;
}
const steady = Array.from({ length: 60 }, (_, i) => (i % 3 === 0 ? -100 : 100));

describe("ready strategies", () => {
  it("keep the index and dates and clear everything else", () => {
    for (const r of READY_STRATEGIES) {
      const req = applyReady(r, { ...base, symbol: "SENSEX", overall_sl_inr: 5000 });
      expect([req.symbol, req.from_date, req.overall_sl_inr]).toEqual(["SENSEX", "2026-01-01", null]);
      expect(requestProblem(req)).toBeNull();
    }
  });
  it("say what they do", () => {
    expect(describeStrategy(ready("orb_buy")).join(" ")).toBe(
      "Watch SENSEX from 09:15 to 09:45. If it then rises above that range: buy 1 lot of the CE at the money. " +
        "If it falls below: buy 1 lot of the PE at the money. No new trade after 14:00. " +
        "Exit if SENSEX comes back to the other side of the range. Close everything at 15:15."
    );
    expect(describeStrategy(ready("strangle"))[0]).toBe(
      "At 09:20, sell 1 lot of the CE 4 strikes out of the money (stop 30%), sell 1 lot of the PE 4 strikes out of the money (stop 30%)."
    );
  });
  it("count settings that are switched on out of sight", () => {
    expect(hiddenSettings(base)).toBe(0);
    expect(hiddenSettings(ready("expiry_straddle"))).toBe(1);
    expect(hiddenSettings({ ...base, vix_max: 16, weekdays: [0, 1] })).toBe(2);
  });
});

describe("backtest verdict", () => {
  it("calls a result good only when every check passes", () => {
    expect(backtestVerdict(result(steady)).tone).toBe("good");
    expect(backtestVerdict(result(steady.map((v) => -v))).tone).toBe("bad");
    expect(backtestVerdict({ ...result([]), days_tested: 5 }).title).toBe("No trades");
    expect(backtestVerdict({ ...result([]), days_tested: 0 }).title).toBe("Nothing was tested");
    expect(backtestVerdict(result(steady, -5)).detail).toMatch(/1% more slippage/);
    expect(backtestVerdict(result([100, 100])).detail).toMatch(/^2 trades are too few/);
    expect(backtestVerdict(result([...steady.map(() => 100), ...Array(30).fill(-10)])).detail).toMatch(/latest third/);
    expect(backtestVerdict(result([...Array(40).fill(-100), 3000, 3000, 3000])).detail).toMatch(/three best trades/);
  });
});

describe("comparing settings", () => {
  const compared = (pairs: Array<[number, number]>, best: number, rank: number) =>
    ({
      best_earlier: best,
      best_earlier_later_rank: rank,
      variants: pairs.map(([a, b]) => ({ earlier: { net_pnl: a }, later: { net_pnl: b } })),
    }) as CompareResponse;
  it("trusts an idea that works across settings, not one lucky number", () => {
    expect(compareVerdict(compared([[1, 1], [2, 1], [3, 2]], 2, 1)).tone).toBe("good");
    expect(compareVerdict(compared([[5, -1], [-1, 1], [-1, 1]], 0, 3)).title).toBe("None of these settings worked");
    expect(compareVerdict(compared([[5, 1], [-1, 1]], 0, 1)).tone).toBe("caution");
  });
  it("offers only settings the strategy has, and always tries your own value", () => {
    expect(varyFieldsFor(base).map((f) => f.field)).not.toContain("range_until");
    expect(varyFieldsFor(ready("premium_breakout")).map((f) => f.field)).not.toContain("buffer_pct");
    expect(valuesToTry("exit_time", { ...base, exit_time: "14:30" })).toEqual(["12:30", "14:00", "14:30", "15:00", "15:15"]);
    expect(valuesToTry("stop_loss_pct", { ...base, legs: base.legs.map((l) => ({ ...l, stop_loss_pct: 40 })) })).toEqual([15, 25, 35, 40, 50, 75, null]);
  });
});

it("warns when strategies are nearly the same bet", () => {
  const both = (likeness: number, total: number, days = 60) =>
    ({
      members: ["A", "B"].map((name) => ({ name, stats: { max_drawdown: 100 } })),
      combined: { net_pnl: total, max_drawdown: 150, trades: days },
      likeness: [[1, likeness], [likeness, 1]],
    }) as TogetherResponse;
  expect(togetherVerdict(both(0.9, 10)).detail).toMatch(/^A and B mostly win/);
  expect(togetherVerdict(both(0.1, 10)).tone).toBe("good");
  expect(togetherVerdict(both(0.1, -10)).tone).toBe("bad");
  expect(togetherVerdict(both(0.1, 10, 4)).title).toBe("Too few days to judge");
});

it("stops obvious mistakes before a test", () => {
  expect(requestProblem({ ...base, from_date: "2026-07-01" })).toMatch(/From date/);
  expect(requestProblem({ ...base, exit_time: "09:00" })).toMatch(/exit time/);
  expect(requestProblem({ ...ready("orb_buy"), entry_time: "09:50" })).toMatch(/range must end/);
});
