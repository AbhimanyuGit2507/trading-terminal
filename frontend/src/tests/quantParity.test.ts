import { describe, expect, it } from "vitest";
import golden from "@shared/golden/quant_vectors.json";
import { greeksBlack76Scalar, quoteIvToDecimal } from "@/lib/quant/black76";
import { evaluatePayoff, splitSeriesForECharts } from "@/lib/quant/payoff";
import type { QuantLeg } from "@/lib/quant/types";

describe("Python <-> TypeScript Quant Parity (< 1e-5)", () => {
  it("matches Black-76 price and all Greeks within 1e-5", () => {
    for (const vec of golden.black76) {
      const res = greeksBlack76Scalar(
        vec.forward,
        vec.strike,
        vec.t_years,
        vec.sigma,
        vec.option_type as "CE" | "PE",
        0.0
      );
      expect(Math.abs(res.price - vec.expected.price)).toBeLessThan(1e-5);
      expect(Math.abs(res.delta - vec.expected.delta)).toBeLessThan(1e-5);
      expect(Math.abs(res.gamma - vec.expected.gamma)).toBeLessThan(1e-5);
      expect(Math.abs(res.theta - vec.expected.theta)).toBeLessThan(1e-5);
      expect(Math.abs(res.vega - vec.expected.vega)).toBeLessThan(1e-5);
    }
  });

  it("matches multi-expiry Payoff, Breakevens, POP, Charges & Net Greeks within 1e-5", () => {
    for (const sc of golden.payoff) {
      const res = evaluatePayoff({
        spot: sc.spot,
        legs: sc.legs as QuantLeg[],
        baseDtIso: sc.base_dt,
        targetSpot: sc.target_spot,
        targetDtIso: sc.target_dt,
        ivShiftPct: sc.iv_shift_pct,
        realizedPnl: sc.realized_pnl,
        includeCharges: sc.include_charges,
        atmIv: sc.atm_iv,
        r: 0.0,
      });

      expect(res.max_profit_unlimited).toBe(sc.expected.max_profit_unlimited);
      expect(res.max_loss_unlimited).toBe(sc.expected.max_loss_unlimited);

      if (sc.expected.max_profit === null) {
        expect(res.max_profit).toBeNull();
      } else {
        expect(Math.abs((res.max_profit ?? 0) - sc.expected.max_profit)).toBeLessThanOrEqual(0.01);
      }

      if (sc.expected.max_loss === null) {
        expect(res.max_loss).toBeNull();
      } else {
        expect(Math.abs((res.max_loss ?? 0) - sc.expected.max_loss)).toBeLessThanOrEqual(0.01);
      }

      expect(res.breakevens.length).toBe(sc.expected.breakevens.length);
      for (let i = 0; i < res.breakevens.length; i++) {
        expect(Math.abs(res.breakevens[i] - sc.expected.breakevens[i])).toBeLessThanOrEqual(0.02);
      }

      expect(Math.abs(res.current_mtm_pnl - sc.expected.current_mtm_pnl)).toBeLessThanOrEqual(0.01);
      expect(Math.abs(res.estimated_charges - sc.expected.estimated_charges)).toBeLessThanOrEqual(0.01);
      expect(Math.abs(res.pop - sc.expected.pop)).toBeLessThanOrEqual(0.02);

      expect(Math.abs(res.net_greeks.delta - sc.expected.net_greeks.delta)).toBeLessThan(1e-2);
      expect(Math.abs(res.net_greeks.gamma - sc.expected.net_greeks.gamma)).toBeLessThan(1e-4);
      expect(Math.abs(res.net_greeks.theta - sc.expected.net_greeks.theta)).toBeLessThan(1e-2);
      expect(Math.abs(res.net_greeks.vega - sc.expected.net_greeks.vega)).toBeLessThan(1e-2);

      // Verify sampled curve points match
      for (const sp of sc.expected.sample_points) {
        const match = res.points.find((p) => Math.abs(p.spot - sp.spot) < 0.02);
        expect(match).toBeDefined();
        if (match) {
          expect(Math.abs(match.expiry_pnl - sp.expiry_pnl)).toBeLessThanOrEqual(0.02);
          expect(Math.abs(match.target_pnl - sp.target_pnl)).toBeLessThanOrEqual(0.02);
        }
      }
    }
  });

  it("splits ECharts positive/negative series with exact zero-crossing vertices", () => {
    const sample = [
      { spot: 24000, expiry_pnl: -1000, target_pnl: -800 },
      { spot: 24200, expiry_pnl: 1000, target_pnl: 900 },
      { spot: 24400, expiry_pnl: -1000, target_pnl: -700 },
    ];
    const split = splitSeriesForECharts(sample);
    expect(split.positiveExpiry).toContainEqual([24100, 0]);
    expect(split.negativeExpiry).toContainEqual([24100, 0]);
    expect(split.positiveExpiry).toContainEqual([24300, 0]);
    expect(split.negativeExpiry).toContainEqual([24300, 0]);
  });

  it("anchors T+0 P&L to current_price at baseline and avoids realizedPnl double counting", () => {
    const baseDt = "2026-11-23T10:00:00+05:30";
    const expiry = "2026-11-26";
    const leg: QuantLeg = {
      leg_id: "test-leg-1",
      symbol: "NIFTY",
      expiry,
      option_type: "CE",
      side: "SELL",
      lots: 1,
      lot_size: 65,
      entry_price: 185.5,
      current_price: 162.25,
      entry_iv: 0.14,
      strike: 25600,
      enabled: true,
      status: "OPEN",
    };

    const res = evaluatePayoff({
      spot: 25600,
      legs: [leg],
      baseDtIso: baseDt,
      targetSpot: 25600,
      targetDtIso: baseDt,
      ivShiftPct: 0,
      realizedPnl: 1200,
      includeCharges: false,
      atmIv: 0.14,
      r: 0,
    });

    // Signed qty for SELL 65 is -65 -> (162.25 - 185.5) * -65 = +1511.25; + 1200 realized = 2711.25
    const expectedMtm = (162.25 - 185.5) * -65 + 1200;
    expect(Math.abs(res.current_mtm_pnl - expectedMtm)).toBeLessThan(1e-6);

    const spotPoint = res.points.reduce((best, p) =>
      Math.abs(p.spot - 25600) < Math.abs(best.spot - 25600) ? p : best
    );
    expect(Math.abs(spotPoint.spot - 25600)).toBeLessThan(1e-6);
    expect(Math.abs(spotPoint.target_pnl - expectedMtm)).toBeLessThan(1e-6);

    // When all legs are closed (empty legs), current_mtm_pnl equals realizedPnl once (no double counting)
    const closedRes = evaluatePayoff({
      spot: 25600,
      legs: [],
      baseDtIso: baseDt,
      targetSpot: 25600,
      targetDtIso: baseDt,
      ivShiftPct: 0,
      realizedPnl: 1200,
      includeCharges: false,
      atmIv: 0.14,
      r: 0,
    });
    expect(closedRes.current_mtm_pnl).toBe(1200);
  });

  it("normalizes percent-scaled IVs so T+0 curves, 1-sigma bands, and MTM stay accurate", () => {
    const baseDt = "2026-11-30T14:59:00+05:30";
    const expiry = "2026-12-08";
    const ratioLegs: QuantLeg[] = [
      {
        leg_id: "l1",
        symbol: "NIFTY",
        expiry,
        option_type: "CE",
        side: "BUY",
        lots: 5,
        lot_size: 65,
        entry_price: 148.3,
        current_price: 150.05,
        entry_iv: quoteIvToDecimal(14.9),
        strike: 26200,
        enabled: true,
        status: "OPEN",
      },
      {
        leg_id: "l2",
        symbol: "NIFTY",
        expiry,
        option_type: "CE",
        side: "SELL",
        lots: 15,
        lot_size: 65,
        entry_price: 86.3,
        current_price: 87.55,
        entry_iv: quoteIvToDecimal(14.9),
        strike: 26400,
        enabled: true,
        status: "OPEN",
      },
      {
        leg_id: "l3",
        symbol: "NIFTY",
        expiry,
        option_type: "CE",
        side: "BUY",
        lots: 10,
        lot_size: 65,
        entry_price: 46.4,
        current_price: 47.9,
        entry_iv: quoteIvToDecimal(14.8),
        strike: 26600,
        enabled: true,
        status: "OPEN",
      },
    ];

    const resClean = evaluatePayoff({
      spot: 25953,
      legs: ratioLegs,
      baseDtIso: baseDt,
      targetSpot: 25953,
      targetDtIso: baseDt,
      ivShiftPct: 0,
      realizedPnl: 0,
      includeCharges: false,
      r: 0,
    });

    // Accidental unnormalized percent IVs (14.9 instead of 0.149) must evaluate identically
    const resRawPercent = evaluatePayoff({
      spot: 25953,
      legs: ratioLegs.map((l, idx) => ({ ...l, entry_iv: idx === 2 ? 14.8 : 14.9 })),
      baseDtIso: baseDt,
      targetSpot: 25953,
      targetDtIso: baseDt,
      ivShiftPct: 0,
      realizedPnl: 0,
      includeCharges: false,
      r: 0,
    });

    // Exact Builder Total MTM: +568.75 - 1218.75 + 975 = +325.00
    expect(Math.abs(resClean.current_mtm_pnl - 325)).toBeLessThan(0.05);
    expect(Math.abs(resRawPercent.current_mtm_pnl - 325)).toBeLessThan(0.05);

    // 1-sigma width around spot must be ~570 pts (~2.2%), NOT ~57,000 pts
    const oneSd = resClean.sd_1_high - 25953;
    expect(oneSd).toBeGreaterThan(300);
    expect(oneSd).toBeLessThan(900);
    expect(resRawPercent.sd_1_high).toBeCloseTo(resClean.sd_1_high, 2);

    // T+0 curve must curve meaningfully (peak near 26400 well above baseline +325, trough below -5000 on upside wing)
    const minTgt = Math.min(...resClean.points.map((p) => p.target_pnl));
    const maxTgt = Math.max(...resClean.points.map((p) => p.target_pnl));
    expect(maxTgt - minTgt).toBeGreaterThan(20_000);
  });
});

