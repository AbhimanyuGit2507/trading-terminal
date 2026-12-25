import { describe, expect, it } from "vitest";
import type { CondorTestResponse, SellCheck } from "@/lib/api/types";
import { DEFAULT_RULE, describeRule, sellVerdict, testVerdict } from "@/lib/automation";

const stats = (net_pnl: number, trades = 100) => ({
  trades, wins: 80, win_rate_pct: 80, net_pnl, avg_win: 1, avg_loss: -1, worst_trade: -1, max_drawdown: 1, profit_factor: 1,
});
function result(net: number, recent: number, worse: number, goodNeighbours: number): CondorTestResponse {
  return {
    from_date: "2021-01-01", to_date: "2026-12-24", last_year_from: "2025-12-24", lot_size: 65,
    overall: stats(net), earlier: stats(net - recent), last_year: stats(recent), without_filter: stats(1), worse_fills: stats(worse),
    years: [], skipped: {}, trades: [],
    variants: Array.from({ length: 96 }, (_, i) => ({
      days_before_expiry: 1, strike_distance: 1, wing_points: 100, filtered: true, trades: 1,
      earlier_pnl: 1, last_year_pnl: i < goodNeighbours ? 1 : -1, max_drawdown: 1,
    })),
  };
}

describe("condor test verdict", () => {
  it("only calls a result good when every check passes", () => {
    expect(testVerdict(result(100, 10, 10, 60)).tone).toBe("good");
    expect(testVerdict(result(-100, 10, -10, 60)).tone).toBe("bad");
    expect(testVerdict(result(100, -10, 10, 60)).detail).toMatch(/last 12 months/);
    expect(testVerdict(result(100, 10, -10, 60)).detail).toMatch(/a little worse/);
  });

  it("warns when a profitable rule has losing neighbours", () => {
    const verdict = testVerdict(result(100, 10, 10, 20));
    expect(verdict.tone).toBe("caution");
    expect(verdict.detail).toMatch(/^Only 20 of 96 similar settings/);
  });
});

describe("sell check verdict", () => {
  const check = (edge: number, edge_percentile: number) =>
    ({ implied_vol: 12, realised_vol: 12 - edge, edge, edge_percentile }) as SellCheck;
  it("follows the gap", () => {
    expect(sellVerdict(check(-0.1, 40)).tone).toBe("bad");
    expect(sellVerdict(check(0.5, 45)).tone).toBe("caution");
    expect(sellVerdict(check(3, 80)).tone).toBe("good");
  });
});

it("describes a rule in one sentence", () => {
  expect(describeRule(DEFAULT_RULE)).toBe(
    "Sell 1 lot 3 trading days before expiry, near the close, strikes 1.5× the expected move away, hedges 200 points further, exit if the loss reaches 2× the premium, only when options cost more than NIFTY's recent movement."
  );
});
