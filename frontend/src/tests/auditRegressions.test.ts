import { beforeEach, describe, expect, it, vi } from "vitest";
import * as apiClient from "@/lib/api/client";
import { buildPayoffTableRows } from "@/lib/quant/payoff";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { useStrategyStore } from "@/stores/strategyStore";

describe("Audit Regression Fixes", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useStrategyStore.setState({
      workspaceMode: "builder",
      strategyId: "strat-test",
      strategyName: "Test Strategy",
      legs: [],
      lotMultiplier: 1,
      closedLegs: [],
      realizedPnl: 0,
      dailyMaxLossLimit: -15000,
      autoSquareOffOnMaxLoss: true,
      maxLossTriggered: true,
      isExecuting: false,
      lastExecutionNotice: null,
      noticeSeq: 0,
      whatIf: {
        targetSpot: 25000,
        targetDatetimeIso: "2026-12-01T10:00:00.000Z",
        ivShiftPct: 0,
        spotPinned: true,
        timePinned: true,
      },
    });
    useMarketStore.setState({
      symbol: "NIFTY",
      spot: 25000,
      asOfIso: "2026-12-01T10:00:00+05:30",
      feedStatus: "LIVE_DHAN",
      activeLegQuotes: {},
    });
    useRiskStore.setState({
      executionMode: "PAPER_LIVE",
      productType: "MARGIN",
      orderType: "MARKET",
    });
  });

  it("clearStrategy resets maxLossTriggered and switchWorkspaceMode preserves circuit-breaker limits", () => {
    const store = useStrategyStore.getState();
    store.switchWorkspaceMode("builder", "simulator");
    expect(useStrategyStore.getState().workspaceMode).toBe("simulator");
    store.switchWorkspaceMode("simulator", "builder");
    const backToBuilder = useStrategyStore.getState();
    expect(backToBuilder.workspaceMode).toBe("builder");
    expect(backToBuilder.dailyMaxLossLimit).toBe(-15000);
    expect(backToBuilder.autoSquareOffOnMaxLoss).toBe(true);

    backToBuilder.clearStrategy();
    expect(useStrategyStore.getState().maxLossTriggered).toBe(false);
  });

  it("squareOffAll preserves disabled legs and forces SIMULATOR in simulator workspaceMode", async () => {
    const execSpy = vi.spyOn(apiClient, "executeOrders").mockResolvedValue({
      idempotency_key: "test-idem",
      deduplicated: false,
      trading_mode: "SIMULATOR",
      action: "SQUARE_OFF_ALL",
      fills: [
        {
          order_id: "ord-1",
          slice_index: 1,
          total_slices: 1,
          is_parent: true,
          contract_id: "NSE_FNO:NIFTY:2026-12-03:25000:CE",
          side: "BUY",
          action: "SQUARE_OFF_ALL",
          lots: 1,
          quantity: 65,
          fill_price: "110",
          status: "FILLED",
          is_super_order: false,
          executed_at: "2026-12-01T10:05:00+05:30",
        },
      ],
      realized_pnl_delta: "0",
    });

    useStrategyStore.setState({
      workspaceMode: "simulator",
      legs: [
        {
          leg_id: "open-1",
          contract_id: "NSE_FNO:NIFTY:2026-12-03:25000:CE",
          symbol: "NIFTY",
          exchange: "NSE_FNO",
          expiry: "2026-12-03",
          strike: 25000,
          option_type: "CE",
          side: "SELL",
          lots: 1,
          lot_size: 65,
          entry_price: 130,
          entry_iv: 0.14,
          enabled: true,
          status: "OPEN",
        },
        {
          leg_id: "disabled-1",
          contract_id: "NSE_FNO:NIFTY:2026-12-03:25200:CE",
          symbol: "NIFTY",
          exchange: "NSE_FNO",
          expiry: "2026-12-03",
          strike: 25200,
          option_type: "CE",
          side: "BUY",
          lots: 1,
          lot_size: 65,
          entry_price: 60,
          entry_iv: 0.14,
          enabled: false,
          status: "OPEN",
        },
      ],
    });

    await useStrategyStore.getState().squareOffAll();
    expect(execSpy).toHaveBeenCalledTimes(1);
    expect(execSpy.mock.calls[0]?.[0].trading_mode).toBe("SIMULATOR");

    const next = useStrategyStore.getState();
    // Disabled leg must remain untouched while active leg was exited
    expect(next.legs).toHaveLength(1);
    expect(next.legs[0]?.leg_id).toBe("disabled-1");
    // Realized P&L fallback computed when server returned 0: (130 - 110) * 65 = +1300
    expect(next.realizedPnl).toBe(1300);
  });

  it("buildPayoffTableRows anchors to market spot", () => {
    const rows = buildPayoffTableRows({
      spot: 25013.4,
      legs: [
        {
          leg_id: "l1",
          symbol: "NIFTY",
          expiry: "2026-12-03",
          strike: 25000,
          option_type: "CE",
          side: "SELL",
          lots: 1,
          lot_size: 65,
          entry_price: 150,
          entry_iv: 0.14,
          enabled: true,
          status: "OPEN",
        },
      ],
      baseDtIso: "2026-12-01T10:00:00+05:30",
      targetDtIso: "2026-12-01T10:00:00+05:30",
      ivShiftPct: 0,
      realizedPnl: 0,
      includeCharges: false,
      breakevens: [25150],
    });

    expect(rows.some((r) => r.isCurrentSpot)).toBe(true);
    expect(rows.some((r) => r.isBreakeven)).toBe(true);
  });

  it("loadSavedStrategy restores saved preset legs, multiplier, realized P&L, and noticeSeq", () => {
    const loadChainSpy = vi
      .spyOn(useMarketStore.getState(), "loadChain")
      .mockResolvedValue({} as never);
    const refreshQuotesSpy = vi
      .spyOn(useMarketStore.getState(), "refreshActiveLegQuotes")
      .mockResolvedValue(undefined);

    useStrategyStore.getState().loadSavedStrategy({
      id: "saved-xyz",
      name: "xyz",
      symbol: "BANKNIFTY",
      mode: "builder",
      legs: [
        {
          leg_id: "leg-1",
          contract_id: "NSE_FNO:BANKNIFTY:2026-12-24:52000:CE",
          symbol: "BANKNIFTY",
          exchange: "NSE_FNO",
          expiry: "2026-12-24",
          strike: 52000,
          option_type: "CE",
          side: "SELL",
          lots: 2,
          lot_size: 30,
          entry_price: 240,
          entry_iv: 0.16,
          enabled: true,
          status: "OPEN",
        },
      ],
      closed_legs: [],
      realized_pnl: "450",
      metadata: { lot_multiplier: 3 },
      created_at: "2026-12-01T10:00:00Z",
      updated_at: "2026-12-01T10:00:00Z",
    });

    const next = useStrategyStore.getState();
    expect(next.strategyId).toBe("saved-xyz");
    expect(next.strategyName).toBe("xyz");
    expect(next.lotMultiplier).toBe(3);
    expect(next.realizedPnl).toBe(450);
    expect(next.noticeSeq).toBe(1);
    expect(next.lastExecutionNotice).toContain("xyz");
    expect(loadChainSpy).toHaveBeenCalledWith("BANKNIFTY");
    expect(refreshQuotesSpy).toHaveBeenCalledWith([
      "NSE_FNO:BANKNIFTY:2026-12-24:52000:CE",
    ]);
  });
});
