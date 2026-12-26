import { describe, expect, it } from "vitest";
import type { LegQuote, StrategyResponse } from "@/lib/api/types";
import {
  evaluateStrategyPortfolio,
  moneyKind,
  summarizePortfolio,
} from "@/lib/portfolio/portfolioCalc";

function makeStrategy(overrides: Partial<StrategyResponse> = {}): StrategyResponse {
  return {
    id: "strat-1",
    name: "NIFTY Short Straddle",
    symbol: "NIFTY",
    mode: "builder",
    legs: [
      {
        leg_id: "leg-ce",
        symbol: "NIFTY",
        expiry: "2026-11-26",
        strike: 25600,
        option_type: "CE",
        side: "SELL",
        lots: 1,
        lot_size: 65,
        entry_price: 180,
        entry_iv: 0.14,
        contract_id: "NIFTY:2026-11-26:25600:CE",
        enabled: true,
        status: "OPEN",
        exchange: "NSE_FNO",
      },
      {
        leg_id: "leg-pe",
        symbol: "NIFTY",
        expiry: "2026-11-26",
        strike: 25600,
        option_type: "PE",
        side: "SELL",
        lots: 1,
        lot_size: 65,
        entry_price: 170,
        entry_iv: 0.14,
        contract_id: "NIFTY:2026-11-26:25600:PE",
        enabled: true,
        status: "OPEN",
        exchange: "NSE_FNO",
      },
    ],
    closed_legs: [],
    realized_pnl: "500",
    metadata: {},
    notes: null,
    created_at: "2026-11-23T09:20:00+05:30",
    updated_at: "2026-11-23T10:00:00+05:30",
    ...overrides,
  };
}

describe("portfolioCalc", () => {
  it("computes live MTM, realized + total PnL, and net Greeks from quotes", () => {
    const strat = makeStrategy();
    const quotes: Record<string, LegQuote> = {
      "NIFTY:2026-11-26:25600:CE": {
        contract_id: "NIFTY:2026-11-26:25600:CE",
        expiry: "2026-11-26",
        strike: 25600,
        option_type: "CE",
        ltp: 150,
        bid: 149.5,
        ask: 150.5,
        iv: 13.5,
        delta: 0.52,
        gamma: 0.001,
        theta: -12,
        vega: 8,
        forward_price: 25620,
        updated_at: "2026-11-23T10:00:00+05:30",
        is_live: true,
      },
      "NIFTY:2026-11-26:25600:PE": {
        contract_id: "NIFTY:2026-11-26:25600:PE",
        expiry: "2026-11-26",
        strike: 25600,
        option_type: "PE",
        ltp: 160,
        bid: 159.5,
        ask: 160.5,
        iv: 13.8,
        delta: -0.48,
        gamma: 0.001,
        theta: -11,
        vega: 8,
        forward_price: 25620,
        updated_at: "2026-11-23T10:00:00+05:30",
        is_live: true,
      },
    };

    const m = evaluateStrategyPortfolio(strat, quotes);
    // CE: (150 - 180) * -65 = +1950; PE: (160 - 170) * -65 = +650 => unrealized 2600
    expect(m.unrealizedPnl).toBe(2600);
    expect(m.openLegs[0].ivPct).toBeCloseTo(13.5, 4);
    expect(m.openLegs[1].ivPct).toBeCloseTo(13.8, 4);
    expect(m.realizedPnl).toBe(500);
    expect(m.totalPnl).toBe(3100);
    expect(m.pricedCount).toBe(2);
    expect(m.isActive).toBe(true);
    // Net Delta: (-65 * 0.52) + (-65 * -0.48) = -33.8 + 31.2 = -2.6
    expect(m.netDelta).toBeCloseTo(-2.6, 5);
    // Net Theta: -65 * (-12 + -11) = +1495
    expect(m.netTheta).toBeCloseTo(1495, 5);
  });

  it("leaves legs without a price out, counts them, and aggregates included strategies only", () => {
    const s1 = makeStrategy({ id: "s1", realized_pnl: "1000" });
    const s2 = makeStrategy({ id: "s2", legs: [], realized_pnl: "-250" });

    const r1 = evaluateStrategyPortfolio(s1, {});
    const r2 = evaluateStrategyPortfolio(s2, {});

    expect(r1.unrealizedPnl).toBe(0);
    expect(r1.pricedCount).toBe(0);
    expect(r1.openLegs[0]).toMatchObject({ hasPrice: false, ltp: 0, ivPct: 0 });
    expect(r2.isActive).toBe(false);

    const allSummary = summarizePortfolio([r1, r2], null);
    expect(allSummary.totalStrategies).toBe(2);
    expect(allSummary.activeStrategies).toBe(1);
    expect(allSummary.unpricedCount).toBe(2);
    expect(allSummary.totalPnl).toBe(750);

    const onlyS1 = summarizePortfolio([r1, r2], new Set(["s1"]));
    expect(onlyS1.includedStrategies).toBe(1);
    expect(onlyS1.totalPnl).toBe(1000);
  });
});

describe("real and pretend money", () => {
  it("tells them apart, also after everything is closed", () => {
    const [leg] = makeStrategy().legs;
    expect(moneyKind(makeStrategy())).toBe("PAPER");
    expect(moneyKind(makeStrategy({ mode: "simulator" }))).toBe("PRACTICE");
    expect(moneyKind(makeStrategy({ legs: [{ ...leg, placed_mode: "DHAN_LIVE" }] }))).toBe("REAL");
    const closed = { ...leg, lots_closed: 1, exit_price: 90, realized_pnl: 1, closed_at: "2026-12-02T10:00:00Z", placed_mode: "DHAN_LIVE" };
    expect(moneyKind(makeStrategy({ legs: [], closed_legs: [closed] as StrategyResponse["closed_legs"] }))).toBe("REAL");
  });
});
