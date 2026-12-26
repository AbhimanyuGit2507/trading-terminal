import { describe, expect, it } from "vitest";
import type { LegQuote, OptionChainSnapshot } from "@/lib/api/types";
import { buildPresetLegs } from "@/lib/presets";
import { priceNotice } from "@/lib/prices";
import { useMarketStore } from "@/stores/marketStore";
import { useStrategyStore } from "@/stores/strategyStore";

function makeMockChain(expiry: string, basePrice = 150): OptionChainSnapshot {
  const strikes = [24100, 24150, 24200, 24250, 24300, 24350, 24400, 24450, 24500, 24550, 24600, 24650];
  return {
    feed_status: "MOCK_FALLBACK",
    symbol: "NIFTY",
    exchange: "NSE_FNO",
    expiry,
    as_of: "2026-11-25T10:00:00+05:30",
    spot: 24350,
    futures_price: 24372,
    forward_price: 24372,
    india_vix: 13.85,
    atm_strike: 24350,
    day_open: 24320,
    spot_change: 30,
    spot_change_pct: 0.12,
    atm_strike_fut: 24350,
    atm_strike_synth: 24350,
    atm_iv: 13.85,
    straddle_premium: basePrice * 2,
    pcr: 1.0,
    total_call_oi: 1000000,
    total_put_oi: 1000000,
    total_call_oi_change: 50000,
    total_put_oi_change: 60000,
    max_pain: 24350,
    lot_size: 65,
    strike_step: 50,
    futures_contract_id: `NSE_FNO:NIFTY:${expiry}:FUT`,
    expiries: [
      {
        expiry_date: "2026-12-01",
        label: "01 Dec 26 (W)",
        is_weekly: true,
        is_monthly: false,
        dte: 6,
        lot_size: 65,
      },
      {
        expiry_date: "2026-12-29",
        label: "29 Dec 26 (M)",
        is_weekly: false,
        is_monthly: true,
        dte: 34,
        lot_size: 65,
      },
    ],
    rows: strikes.map((k) => ({
      strike: k,
      ce_contract_id: `NSE_FNO:NIFTY:${expiry}:${k}:CE`,
      pe_contract_id: `NSE_FNO:NIFTY:${expiry}:${k}:PE`,
      ce_ltp: basePrice,
      ce_bid: basePrice - 0.5,
      ce_ask: basePrice + 0.5,
      ce_iv: 14.2,
      ce_delta: 0.5,
      ce_gamma: 0.0005,
      ce_theta: -12,
      ce_vega: 14,
      ce_oi: 1500000,
      ce_oi_change: 25000,
      pe_ltp: basePrice - 10,
      pe_bid: basePrice - 10.5,
      pe_ask: basePrice - 9.5,
      pe_iv: 14.8,
      pe_delta: -0.5,
      pe_gamma: 0.0005,
      pe_theta: -11,
      pe_vega: 14,
      pe_oi: 1400000,
      pe_oi_change: 18000,
    })),
  };
}

describe("Presets and Multi-Expiry Zustand Store", () => {
  it("builds Short Straddle, Iron Condor, and multi-expiry Calendar Spread legs", () => {
    const near = makeMockChain("2026-12-01", 150);
    const far = makeMockChain("2026-12-29", 390);

    const straddle = buildPresetLegs("short_straddle", near, null, 2);
    expect(straddle).toHaveLength(2);
    expect(straddle[0].strike).toBe(24350);
    expect(straddle[0].side).toBe("SELL");
    expect(straddle[0].lots).toBe(2);

    const condor = buildPresetLegs("iron_condor", near, null, 1);
    expect(condor).toHaveLength(4);
    expect(condor.filter((l) => l.side === "SELL")).toHaveLength(2);
    expect(condor.filter((l) => l.side === "BUY")).toHaveLength(2);

    const calendar = buildPresetLegs("calendar_spread", near, far, 1);
    expect(calendar).toHaveLength(2);
    expect(calendar[0].expiry).toBe("2026-12-01");
    expect(calendar[0].side).toBe("SELL");
    expect(calendar[1].expiry).toBe("2026-12-29");
    expect(calendar[1].side).toBe("BUY");
    expect(calendar[1].entry_price).toBe(390);
  });

  it("builds no preset at all when one of its strikes has no price", () => {
    const chain = makeMockChain("2026-12-01", 150);
    chain.rows = chain.rows.filter((r) => r.strike !== 24600);
    expect(buildPresetLegs("iron_condor", chain)).toEqual([]);
    expect(buildPresetLegs("short_strangle", chain).map((l) => l.strike)).toEqual([24450, 24250]);
    chain.rows = chain.rows.map((r) => (r.strike === 24350 ? { ...r, pe_ltp: 0 } : r));
    expect(buildPresetLegs("short_straddle", chain)).toEqual([]);
    expect(buildPresetLegs("calendar_spread", chain, null)).toEqual([]);
  });

  it("drops what no longer has a price and never averages with a missing side", () => {
    const market = useMarketStore.getState();
    const chain = makeMockChain("2026-12-01", 150);
    const atm = chain.rows.find((r) => r.strike === 24350)!;
    const gone = chain.rows[0].ce_contract_id;
    market.setSnapshot(chain);
    useMarketStore.setState({
      activeLegQuotes: Object.fromEntries(
        [gone, atm.ce_contract_id, atm.pe_contract_id].map((id) => [id, { ltp: 150, is_live: true } as LegQuote])
      ),
    });
    market.applyTickFrame({
      type: "tick", feed_status: "LIVE_DHAN", symbol: "NIFTY", chain_expiry: "2026-12-01",
      as_of: "2026-11-25T10:01:00+05:30", spot: 24365, futures_price: 0, forward_price: 24387, india_vix: 0,
      atm_strike: 24350, chain_deltas: [{ ...atm, ce_ltp: 160, ce_iv: 14, pe_ltp: 0, pe_iv: 0 }], leg_quotes: {}, message: null,
    });
    const now = useMarketStore.getState();
    expect(now.strikes).toEqual([24350]);
    expect([now.atmIv, now.straddlePremium, now.futuresPrice, now.indiaVix]).toEqual([14, 0, 0, 0]);
    expect(now.activeLegQuotes[atm.ce_contract_id]).toMatchObject({ ltp: 160, is_live: true });
    expect(now.activeLegQuotes[atm.pe_contract_id]).toBeUndefined();
    expect(now.activeLegQuotes[gone]).toMatchObject({ ltp: 150, is_live: false });
    market.replaceLegQuotes([gone], {});
    expect(useMarketStore.getState().activeLegQuotes[gone]).toBeUndefined();
  });

  it("says why there are no live prices, and stays quiet when there are", () => {
    const at = { asOf: "2026-12-24T15:29:00+05:30", replay: false, symbol: "NIFTY" };
    const minutesLater = (n: number) => Date.parse(at.asOf) + n * 60_000;
    expect(priceNotice({ ...at, feed: "LIVE_DHAN", hasPrices: true, now: minutesLater(1) })).toBeNull();
    expect(priceNotice({ ...at, feed: "LIVE_DHAN", hasPrices: true, now: minutesLater(600) })?.title).toContain("Not live");
    const open = { ...at, feed: "LIVE_DHAN" as const, hasPrices: true, marketOpen: true };
    expect(priceNotice({ ...open, now: minutesLater(5) })).toBeNull(); // this computer's clock is fast
    expect(priceNotice({ ...open, now: minutesLater(2), stopped: true })?.title).toContain("Prices stopped at");
    expect(priceNotice({ ...open, now: minutesLater(0.1), streaming: false })?.detail).toContain("connection");
    expect(priceNotice({ ...at, feed: "DISCONNECTED", hasPrices: false })).toMatchObject({
      title: "No market prices right now.", action: "dhan", detail: "Dhan is not connected, so there are no live prices.",
    });
    expect(priceNotice({ ...at, feed: "TOKEN_EXPIRED", hasPrices: true })?.title).toContain("Not live");
    expect(priceNotice({ ...at, feed: "LIVE_DHAN", hasPrices: false })?.action).toBeNull();
    expect(priceNotice({ ...at, replay: true, feed: "DISCONNECTED", hasPrices: true })).toBeNull();
    expect(priceNotice({ ...at, replay: true, feed: "DISCONNECTED", hasPrices: false })?.action).toBe("download");
  });

  it("preserves activeLegQuotes across non-viewed expiries on WS tick frames", () => {
    const market = useMarketStore.getState();
    const near = makeMockChain("2026-12-01", 150);
    const farCid = "NSE_FNO:NIFTY:2026-12-29:24350:CE";

    market.setSnapshot(near);
    market.mergeActiveLegQuotes({
      [farCid]: {
        contract_id: farCid,
        expiry: "2026-12-29",
        strike: 24350,
        option_type: "CE",
        ltp: 390,
        bid: 389,
        ask: 391,
        iv: 14.5,
        delta: 0.52,
        gamma: 0.0003,
        theta: -6,
        vega: 28,
        forward_price: 24490,
        updated_at: "2026-11-25T10:00:00+05:30",
        is_live: true,
      },
    });

    market.applyTickFrame({
      type: "tick",
      feed_status: "MOCK_FALLBACK",
      symbol: "NIFTY",
      chain_expiry: "2026-12-01",
      as_of: "2026-11-25T10:01:00+05:30",
      spot: 24365,
      futures_price: 24387,
      forward_price: 24387,
      india_vix: 13.9,
      atm_strike: 24350,
      chain_deltas: near.rows,
      leg_quotes: {
        [farCid]: {
          contract_id: farCid,
          expiry: "2026-12-29",
          strike: 24350,
          option_type: "CE",
          ltp: 398.5,
          bid: 398,
          ask: 399,
          iv: 14.6,
          delta: 0.53,
          gamma: 0.0003,
          theta: -6,
          vega: 28,
          forward_price: 24505,
          updated_at: "2026-11-25T10:01:00+05:30",
          is_live: true,
        },
      },
      message: null,
    });

    const updated = useMarketStore.getState();
    expect(updated.spot).toBe(24365);
    expect(updated.activeLegQuotes[farCid].ltp).toBe(398.5);
  });

  it("supports flip, lot updates, and toggle in strategyStore", () => {
    const store = useStrategyStore.getState();
    store.clearStrategy();
    const near = makeMockChain("2026-12-01", 150);
    const legs = buildPresetLegs("short_straddle", near, null, 1);
    store.replaceWithLegs(legs, "Test Straddle");

    const id0 = useStrategyStore.getState().legs[0].leg_id;
    store.flipLegSide(id0);
    expect(useStrategyStore.getState().legs[0].side).toBe("BUY");

    store.updateLegLots(id0, 4);
    expect(useStrategyStore.getState().legs[0].lots).toBe(4);

    store.toggleLegEnabled(id0);
    expect(useStrategyStore.getState().legs[0].enabled).toBe(false);
  });

  it("nets BUY -> SELL -> BUY clicks cleanly on CE and PE without creating duplicate opposing legs", () => {
    const store = useStrategyStore.getState();
    store.clearStrategy();

    const baseCe = {
      contract_id: "NSE_FNO:NIFTY:2026-12-01:25600:CE",
      symbol: "NIFTY" as const,
      exchange: "NSE_FNO" as const,
      expiry: "2026-12-01",
      strike: 25600,
      option_type: "CE" as const,
      lots: 1,
      lot_size: 65,
      entry_price: 140,
      entry_iv: 0.14,
      enabled: true,
      status: "OPEN" as const,
    };

    // 1. Click B -> BUY 1 CE
    store.addLeg({ ...baseCe, leg_id: "l1", side: "BUY" });
    expect(useStrategyStore.getState().legs).toHaveLength(1);
    expect(useStrategyStore.getState().legs[0]).toMatchObject({ side: "BUY", lots: 1 });

    // 2. Click S -> offsets BUY 1 to 0 (no duplicate SELL leg left alongside BUY)
    store.addLeg({ ...baseCe, leg_id: "l2", side: "SELL" });
    expect(useStrategyStore.getState().legs).toHaveLength(0);

    // 3. Click B again -> clean BUY 1 CE
    store.addLeg({ ...baseCe, leg_id: "l3", side: "BUY" });
    expect(useStrategyStore.getState().legs).toHaveLength(1);
    expect(useStrategyStore.getState().legs[0]).toMatchObject({ side: "BUY", lots: 1 });

    // Ratio partial reduction & crossover on PE: BUY 2 -> SELL 1 => BUY 1 -> SELL 2 => SELL 1
    const basePe = {
      ...baseCe,
      contract_id: "NSE_FNO:NIFTY:2026-12-01:25600:PE",
      option_type: "PE" as const,
    };
    store.addLeg({ ...basePe, leg_id: "p1", side: "BUY", lots: 2 });
    store.addLeg({ ...basePe, leg_id: "p2", side: "SELL", lots: 1 });
    let peLeg = useStrategyStore.getState().legs.find((l) => l.option_type === "PE");
    expect(peLeg).toMatchObject({ side: "BUY", lots: 1 });

    store.addLeg({ ...basePe, leg_id: "p3", side: "SELL", lots: 2 });
    peLeg = useStrategyStore.getState().legs.find((l) => l.option_type === "PE");
    expect(peLeg).toMatchObject({ side: "SELL", lots: 1 });
  });
});
