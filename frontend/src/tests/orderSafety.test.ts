import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "@/lib/api/client";
import type { ExecutionResult, LegQuote, OptionChainRow, StrategyLeg } from "@/lib/api/types";
import { formatIstShort } from "@/lib/format";
import { applyResult, bookPnl, dropWarning, getEffectiveLegs, guardsAreBlind, legsToSquareOff, touchedExit } from "@/lib/orders/book";
import { estimateLegCharges } from "@/lib/quant/charges";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { useStrategyStore } from "@/stores/strategyStore";

const EXPIRY = "2026-12-08";
const cid = (strike: number, type = "CE") => `NSE_FNO:NIFTY:${EXPIRY}:${strike}:${type}`;

function leg(over: Partial<StrategyLeg> = {}): StrategyLeg {
  const strike = over.strike ?? 24400;
  return {
    leg_id: "a",
    contract_id: cid(strike),
    symbol: "NIFTY",
    exchange: "NSE_FNO",
    expiry: EXPIRY,
    strike,
    option_type: "CE",
    side: "SELL",
    lots: 2,
    lot_size: 65,
    entry_price: 100,
    entry_iv: 0.14,
    enabled: true,
    status: "OPEN",
    ...over,
  };
}

function quote(strike: number, ltp: number, is_live = true): LegQuote {
  return {
    contract_id: cid(strike),
    expiry: EXPIRY,
    strike,
    option_type: "CE",
    ltp,
    bid: ltp,
    ask: ltp,
    iv: 14,
    delta: 0.5,
    gamma: 0,
    theta: 0,
    vega: 0,
    forward_price: 24420,
    updated_at: "2026-12-02T09:20:00+05:30",
    is_live,
  };
}

function result(
  fills: Array<{ strike: number; side: "BUY" | "SELL"; filled: number; qty?: number; price: number; status?: string; error?: string }>,
  mode = "DHAN_LIVE"
): ExecutionResult {
  return {
    idempotency_key: "k",
    deduplicated: false,
    trading_mode: mode,
    action: "OPEN_LEGS",
    realized_pnl_delta: "0",
    complete: true,
    fills: fills.map((f) => ({
      order_id: "o",
      slice_index: 1,
      total_slices: 1,
      is_parent: false,
      is_super_order: false,
      contract_id: cid(f.strike),
      side: f.side,
      action: "OPEN_LEGS",
      lots: (f.qty ?? f.filled) / 65,
      quantity: f.qty ?? f.filled,
      filled_qty: f.filled,
      fill_price: String(f.price),
      status: f.status ?? "TRADED",
      oms_error: f.error ?? null,
      executed_at: "2026-12-02T03:51:00Z",
    })),
  } as unknown as ExecutionResult;
}

const store = () => useStrategyStore.getState();

beforeEach(() => {
  vi.restoreAllMocks();
  vi.spyOn(api, "createStrategy").mockRejectedValue(new Error("offline"));
  vi.spyOn(api, "updateStrategy").mockRejectedValue(new Error("offline"));
  vi.spyOn(api, "getBatchQuotes").mockResolvedValue({});
  vi.spyOn(api, "getOrderBatch").mockRejectedValue(new api.ApiError("Not found", 404));
  useStrategyStore.setState({
    workspaceMode: "builder",
    strategyId: null,
    legs: [],
    closedLegs: [],
    realizedPnl: 0,
    lotMultiplier: 1,
    isExecuting: false,
    dailyMaxLossLimit: null,
    profitTarget: null,
    autoSquareOffOnMaxLoss: true,
    maxLossTriggered: false,
    requotingLegId: null,
  });
  useMarketStore.setState({
    symbol: "NIFTY",
    selectedChainExpiry: EXPIRY,
    strikes: [],
    rowsByStrike: {},
    strikeStep: 50,
    instruments: [],
    activeLegQuotes: {},
    asOfIso: "2026-12-02T09:20:00+05:30",
    feedStatus: "LIVE_DHAN",
  });
  useRiskStore.setState({ executionMode: "DHAN_LIVE", orderType: "LIMIT", limitBufferTicks: 2 });
});

describe("order results", () => {
  const pending = (over: Partial<StrategyLeg> = {}) =>
    leg({ pending_action: "OPEN", pending_key: "k", pending_lots: 2, ...over });
  const book = (legs: StrategyLeg[]) => ({ legs, closedLegs: [], realizedPnl: 0 });

  it("turns a partial fill into a placed leg plus a plan for the rest", () => {
    const { book: next, problems } = applyResult(
      book([pending()]),
      "k",
      result([{ strike: 24400, side: "SELL", filled: 65, qty: 130, price: 101, status: "CANCELLED" }])
    );
    const placed = next.legs.find((l) => l.placed_mode);
    const rest = next.legs.find((l) => !l.placed_mode);
    expect(placed).toMatchObject({ lots: 1, entry_price: 101, placed_mode: "DHAN_LIVE" });
    expect(rest).toMatchObject({ lots: 1, pending_action: null });
    expect(problems[0]).toContain("only 1 of 2 lots filled");
  });

  it("keeps a leg pending while Dhan is still working the order", () => {
    const change = applyResult(
      book([pending()]),
      "k",
      result([{ strike: 24400, side: "SELL", filled: 65, qty: 130, price: 101, status: "PART_TRADED" }])
    );
    expect(change.changed).toBe(false);
    expect(change.book.legs[0].pending_action).toBe("OPEN");
  });

  it("puts a rejected leg back as a plan and says why", () => {
    const change = applyResult(
      book([pending()]),
      "k",
      result([
        { strike: 24400, side: "SELL", filled: 0, qty: 130, price: 0, status: "REJECTED", error: "Insufficient funds" },
      ])
    );
    expect(change.book.legs[0]).toMatchObject({ lots: 2, pending_action: null });
    expect(change.book.legs[0].placed_mode ?? null).toBeNull();
    expect(change.problems[0]).toContain("Insufficient funds");
  });

  it("books an exit from the real fill price and keeps both times", () => {
    const change = applyResult(
      book([
        leg({
          placed_mode: "DHAN_LIVE",
          entry_time: "2026-12-01T04:00:00Z",
          pending_action: "EXIT",
          pending_key: "k",
          pending_lots: 2,
        }),
      ]),
      "k",
      result([{ strike: 24400, side: "BUY", filled: 130, price: 90 }])
    );
    expect(change.book.legs).toHaveLength(0);
    expect(change.realized).toBe(1300);
    expect(change.book.closedLegs[0]).toMatchObject({
      entry_time: "2026-12-01T04:00:00Z",
      closed_at: "2026-12-02T03:51:00Z",
    });
  });
});

describe("leg rules", () => {
  it("never multiplies a leg that is already placed", () => {
    const legs = getEffectiveLegs([leg(), leg({ leg_id: "b", placed_mode: "DHAN_LIVE" })], 3);
    expect(legs.map((l) => l.lots)).toEqual([6, 2]);
  });

  it("squares off placed legs even when unticked, and never unplaced plans beside Dhan legs", () => {
    const ids = legsToSquareOff([
      leg({ leg_id: "placed", placed_mode: "DHAN_LIVE", enabled: false }),
      leg({ leg_id: "plan" }),
    ]).map((l) => l.leg_id);
    expect(ids).toEqual(["placed"]);
  });

  it("reads stops and targets the right way round for bought and sold legs", () => {
    const sold = leg({ stop_loss_price: 130, target_price: 60 });
    expect([touchedExit(sold, 131), touchedExit(sold, 59), touchedExit(sold, 100)]).toEqual([
      "Stop loss",
      "Target",
      null,
    ]);
    const bought = leg({ side: "BUY", stop_loss_price: 70, target_price: 150 });
    expect([touchedExit(bought, 69), touchedExit(bought, 151)]).toEqual(["Stop loss", "Target"]);
  });
});

describe("sending orders", () => {
  it("does not lose or resend an order whose answer never came back", async () => {
    const send = vi.spyOn(api, "executeOrders").mockRejectedValue(new TypeError("network down"));
    useStrategyStore.setState({ legs: [leg()] });

    const res = await store().placePlans();
    expect(res).toMatchObject({ ok: false, pending: true });
    const key = store().legs[0].pending_key;
    expect(key).toBeTruthy();

    // Placing again sends nothing, because the leg is no longer a plan.
    await store().placePlans();
    expect(send).toHaveBeenCalledTimes(1);

    const lookup = vi
      .spyOn(api, "getOrderBatch")
      .mockResolvedValue(result([{ strike: 24400, side: "SELL", filled: 130, price: 101.5 }]));
    await store().syncPendingOrders();
    expect(lookup).toHaveBeenCalledWith(key);
    expect(store().legs[0]).toMatchObject({
      placed_mode: "DHAN_LIVE",
      entry_price: 101.5,
      pending_action: null,
    });
  });

  it("restores the plan when the server clearly refuses", async () => {
    vi.spyOn(api, "executeOrders").mockRejectedValue(new api.ApiError("Kill switch active", 403));
    useStrategyStore.setState({ legs: [leg()] });
    const res = await store().placePlans();
    expect(res).toMatchObject({ ok: false, pending: false });
    expect(res.message).toContain("Kill switch active");
    expect(store().legs[0].pending_action).toBeNull();
  });

  it("exits a Dhan leg at Dhan even after the screen was switched to Paper", async () => {
    const send = vi
      .spyOn(api, "executeOrders")
      .mockResolvedValue(result([{ strike: 24400, side: "BUY", filled: 130, price: 90 }]));
    useRiskStore.setState({ executionMode: "PAPER_LIVE" });
    useStrategyStore.setState({ legs: [leg({ placed_mode: "DHAN_LIVE" })] });
    await store().squareOffAll();
    expect(send.mock.calls[0][0]).toMatchObject({ trading_mode: "DHAN_LIVE" });
    expect(send.mock.calls[0][0].legs[0].limit_price).toBeNull();
    expect(store().realizedPnl).toBe(1300);
  });
});

describe("loss limit", () => {
  const arm = (is_live: boolean) => {
    useStrategyStore.setState({
      legs: [leg({ placed_mode: "DHAN_LIVE" })],
      dailyMaxLossLimit: 1000,
    });
    useMarketStore.setState({ activeLegQuotes: { [cid(24400)]: quote(24400, 150, is_live) } });
  };

  it("never closes a real position on a price that is not live", () => {
    const send = vi.spyOn(api, "executeOrders");
    arm(false);
    store().evaluateGuards();
    expect(send).not.toHaveBeenCalled();
  });

  it("pauses the limit while any leg has no price, since the loss could be hidden there", () => {
    const send = vi.spyOn(api, "executeOrders");
    arm(true);
    useStrategyStore.setState({ legs: [leg({ placed_mode: "DHAN_LIVE" }), leg({ leg_id: "b", strike: 24500, placed_mode: "DHAN_LIVE" })] });
    store().evaluateGuards();
    expect(send).not.toHaveBeenCalled();
    const { legs } = store();
    const { activeLegQuotes: quotes } = useMarketStore.getState();
    expect(guardsAreBlind(legs, quotes)).toBe(true);
    expect(bookPnl(legs, 0, quotes)).toMatchObject({ unrealized: -6500, unpriced: 1 });
  });

  it("closes it on a live price, and tries again if the exit is refused", async () => {
    const send = vi.spyOn(api, "executeOrders").mockRejectedValue(new api.ApiError("Refused", 400));
    arm(true);
    store().evaluateGuards();
    await vi.waitFor(() => expect(store().isExecuting).toBe(false));
    expect(send).toHaveBeenCalledTimes(1);
    expect(store().maxLossTriggered).toBe(false);
  });
});

describe("without a price", () => {
  it("adds no leg and says so", () => {
    store().addLeg(leg({ entry_price: 0 }));
    expect(store().legs).toEqual([]);
    expect(store().lastExecutionNotice).toBe("No price is available for 24400 CE right now. It was not added.");
  });

  it("sends no made-up price: the server is asked, and it refuses if it has none", async () => {
    const send = vi
      .spyOn(api, "executeOrders")
      .mockRejectedValue(new api.ApiError("No price is available for NIFTY 24400 CE right now", 400));
    useMarketStore.setState({ feedStatus: "DISCONNECTED" });
    useStrategyStore.setState({ workspaceMode: "simulator", legs: [leg()] });
    await store().placePlans();
    expect(send.mock.calls[0][0].legs[0].limit_price).toBeNull();
    expect(store().legs[0]).toMatchObject({ entry_price: 100, pending_action: null });
    useStrategyStore.setState({ legs: [leg({ placed_mode: "SIMULATOR" })] });
    const res = await store().exitLegs([{ legId: "a" }]);
    expect(send.mock.calls[1][0].legs[0].limit_price).toBeNull();
    expect(res).toMatchObject({ ok: false, pending: false });
    expect(store().legs).toHaveLength(1);
  });
});

describe("after an independent review", () => {
  const placed = (over: Partial<StrategyLeg> = {}) => leg({ placed_mode: "DHAN_LIVE", ...over });
  const pendingExit = result([
    { strike: 24400, side: "BUY", filled: 0, qty: 130, price: 200, status: "PENDING" },
  ]);
  const rejectedExit = result([
    { strike: 24400, side: "BUY", filled: 0, qty: 130, price: 200, status: "REJECTED", error: "RMS" },
  ]);

  it.each(["loss", "target"] as const)(
    "the %s limit fires again if its exit is rejected later",
    async (kind) => {
      const send = vi.spyOn(api, "executeOrders").mockResolvedValue(pendingExit);
      const price = kind === "loss" ? 200 : 20;
      useStrategyStore.setState({
        legs: [placed()],
        dailyMaxLossLimit: kind === "loss" ? 1000 : null,
        profitTarget: kind === "target" ? 1000 : null,
      });
      useMarketStore.setState({ activeLegQuotes: { [cid(24400)]: quote(24400, price) } });
      const clock = vi.spyOn(Date, "now");
      let now = 4_000_000_000_000 + (kind === "loss" ? 0 : 9e6);
      clock.mockImplementation(() => now);
      store().evaluateGuards();
      await vi.waitFor(() => expect(store().legs[0].pending_action).toBe("EXIT"));
      await vi.waitFor(() => expect(store().isExecuting).toBe(false));
      store().evaluateGuards();
      expect(send).toHaveBeenCalledTimes(1);

      vi.spyOn(api, "getOrderBatch").mockResolvedValue(rejectedExit);
      await store().syncPendingOrders();
      now += 3_600_000;
      store().evaluateGuards();
      await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2));
      await vi.waitFor(() => expect(store().isExecuting).toBe(false));
    }
  );

  it("a refusal is checked: if an order did go out, the leg is not forgotten", async () => {
    vi.spyOn(api, "executeOrders").mockRejectedValue(new api.ApiError("Token expired", 400));
    vi.spyOn(api, "getOrderBatch").mockResolvedValue(
      result([{ strike: 24400, side: "SELL", filled: 130, price: 101 }])
    );
    useStrategyStore.setState({ legs: [leg()] });
    await store().placePlans();
    expect(store().legs[0]).toMatchObject({ placed_mode: "DHAN_LIVE", entry_price: 101 });
  });

  it("opening an old saved copy can't turn a real position back into a plan", () => {
    useStrategyStore.setState({ strategyId: "S", legs: [placed()] });
    store().loadSavedStrategy({
      id: "S", name: "X", symbol: "NIFTY", mode: "builder", legs: [leg()], closed_legs: [],
      realized_pnl: "0", metadata: {},
    } as never);
    expect(store().legs[0].placed_mode).toBe("DHAN_LIVE");
  });

  it("opens saved strategies from a fresh copy", async () => {
    const fresh = {
      id: "S2", name: "Y", symbol: "NIFTY", mode: "builder", legs: [placed()], closed_legs: [],
      realized_pnl: "0", metadata: {},
    } as never;
    const get = vi.spyOn(api, "getStrategy").mockResolvedValue(fresh);
    expect(await store().openSavedStrategy("S2")).toBe(true);
    expect(get).toHaveBeenCalledWith("S2");
    expect(store().legs[0].placed_mode).toBe("DHAN_LIVE");
  });

  it("keeps MARGIN and INTRADAY positions apart, each with its own product", async () => {
    const send = vi.spyOn(api, "executeOrders");
    const fill = (product_type: string) => {
      const r = result([{ strike: 24400, side: "SELL", filled: 65, price: 100 }]);
      return { ...r, fills: r.fills.map((f) => ({ ...f, product_type })) } as ExecutionResult;
    };
    send.mockResolvedValueOnce(fill("MARGIN")).mockResolvedValueOnce(fill("INTRADAY"));
    useStrategyStore.setState({ legs: [leg({ lots: 1 })] });
    await store().placePlans();
    useStrategyStore.setState({ legs: [...store().legs, leg({ leg_id: "b", lots: 1 })] });
    await store().placePlans();
    expect(store().legs.map((l) => [l.lots, l.product_type])).toEqual([
      [1, "MARGIN"],
      [1, "INTRADAY"],
    ]);
  });
});

describe("OBS8: strike buttons and trade time", () => {
  const row = (strike: number, ce: number) =>
    ({ strike, ce_contract_id: cid(strike), pe_contract_id: cid(strike, "PE"), ce_ltp: ce, ce_iv: 13 }) as OptionChainRow;

  it("moves one strike up, reprices the leg and clears the old stop", async () => {
    useMarketStore.setState({
      strikes: [24350, 24400, 24450],
      rowsByStrike: { 24350: row(24350, 130), 24400: row(24400, 100), 24450: row(24450, 78) },
    });
    useStrategyStore.setState({ legs: [leg({ stop_loss_price: 130 })] });
    await store().shiftLegStrike("a", 1);
    expect(store().legs[0]).toMatchObject({
      strike: 24450,
      contract_id: cid(24450),
      entry_price: 78,
      entry_time: "2026-12-02T09:20:00+05:30",
      stop_loss_price: null,
    });
    await store().shiftLegStrike("a", 1); // no strike above: nothing changes
    expect(store().legs[0].strike).toBe(24450);
  });

  it("fetches a price when the leg's expiry is not the one on screen", async () => {
    useMarketStore.setState({ selectedChainExpiry: "2026-12-01" });
    vi.spyOn(api, "getBatchQuotes").mockResolvedValue({ [cid(24350)]: quote(24350, 131) });
    useStrategyStore.setState({ legs: [leg()] });
    await store().shiftLegStrike("a", -1);
    expect(store().legs[0]).toMatchObject({ strike: 24350, entry_price: 131 });
  });

  it("refuses to change the strike of an executed leg", async () => {
    useStrategyStore.setState({ legs: [leg({ placed_mode: "PAPER_LIVE" })] });
    await store().shiftLegStrike("a", 1);
    expect(store().legs[0].strike).toBe(24400);
  });

  it("stamps the time on a new leg and shows it in Indian time", () => {
    store().addLeg(leg());
    expect(store().legs[0].entry_time).toBe("2026-12-02T09:20:00+05:30");
    expect(formatIstShort("2026-11-03T03:46:00Z")).toBe("03 Nov, 09:16");
  });
});

it("charges the tax rate that applied on the trade date", () => {
  const on = (date: string) => estimateLegCharges(100, 1000, "SELL", "CE", "NSE_FNO", 1, date);
  expect(on("2026-12-01") - on("2025-12-01")).toBeCloseTo(50, 0);
  expect(on("2025-12-01") - on("2024-01-01")).toBeCloseTo(37.5, 0);
});

describe("a real trade in the simulator", () => {
  beforeEach(() => vi.restoreAllMocks());

  it("can't be opened there, and is never booked as closed at a past price", async () => {
    const send = vi.spyOn(api, "executeOrders");
    const real = leg({ placed_mode: "DHAN_LIVE" });
    useStrategyStore.setState({ workspaceMode: "simulator", legs: [], isExecuting: false, strategyId: null });
    const saved = { id: "s", name: "Mine", symbol: "NIFTY", legs: [real], closed_legs: [], realized_pnl: "0" };
    expect(useStrategyStore.getState().loadSavedStrategy(saved as never)).toBe(false);
    expect(useStrategyStore.getState().legs).toEqual([]);

    useStrategyStore.setState({ legs: [real] });
    const res = await useStrategyStore.getState().squareOffAll();
    expect(res.ok).toBe(false);
    expect(send).not.toHaveBeenCalled();
    expect(useStrategyStore.getState().legs).toEqual([real]);
    useStrategyStore.setState({ workspaceMode: "builder", legs: [] });
  });

  it("asks before open trades leave the screen", () => {
    expect(dropWarning([leg()])).toBeNull();
    expect(dropWarning([leg({ placed_mode: "PAPER_LIVE" })])).toContain("paper trade");
    expect(dropWarning([leg({ placed_mode: "DHAN_LIVE" })])).toContain("stays open at Dhan");
  });
});
