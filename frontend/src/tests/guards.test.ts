import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DhanSync, GuardsState, OrderLine, StrategyGuard } from "@/lib/api/types";
import { contractSync, orderSync, worstSync } from "@/lib/dhanSync";
import { levelText, needsWatching, newExits, ringing, slippageText, slippageTone } from "@/lib/guards";
import { restorePage, showPortfolio } from "@/lib/navigation";
import { type Book, absorbExits, applyResult, markPending } from "@/lib/orders/book";
import type { ClosedLegRecord, ExecutionResult, StrategyLeg } from "@/lib/api/types";
import { useUiStore } from "@/stores/uiStore";

const KEY = "5f0c9f0e-0000-4000-8000-000000000001";
const leg = (id: string, lots = 2, more: Partial<StrategyLeg> = {}) =>
  ({
    leg_id: id, contract_id: `NIFTY|2026-01-29|CE|2500${id}`, symbol: "NIFTY", expiry: "2026-01-29", option_type: "CE", strike: 25000,
    side: "SELL", lots, lot_size: 65, entry_price: 100, status: "OPEN", enabled: true, placed_mode: "PAPER_LIVE", ...more,
  }) as StrategyLeg;
const record = (id: string, lots: number, pnl: number, key = KEY) =>
  ({ id: `${key}-${id}`, leg_id: id, lots_closed: lots, realized_pnl: pnl, exit_key: key }) as unknown as ClosedLegRecord;
const book = (legs: StrategyLeg[], closedLegs: ClosedLegRecord[] = [], realizedPnl = 0): Book => ({ legs, closedLegs, realizedPnl });

describe("exits made by the server", () => {
  it("closes the same leg on the screen, once", () => {
    const saved = { legs: [leg("b")], closed_legs: [record("a", 2, 500)] };
    const first = absorbExits(book([leg("a"), leg("b")], [], 100), saved);
    expect(first.changed).toBe(true);
    expect(first.filledLots).toBe(2);
    expect(first.book.legs.map((l) => l.leg_id)).toEqual(["b"]);
    expect(first.book.realizedPnl).toBe(600);
    const again = absorbExits(first.book, saved);
    expect(again.changed).toBe(false);
    expect(again.book).toBe(first.book);
  });

  it("keeps lots that were added on the screen and clears the mark of that exit", () => {
    const mine = leg("a", 3, { pending_action: "EXIT", pending_key: KEY, pending_lots: 2 });
    const { book: after } = absorbExits(book([mine]), { legs: [], closed_legs: [record("a", 2, 10)] });
    expect(after.legs).toHaveLength(1);
    expect(after.legs[0]!.lots).toBe(1);
    expect(after.legs[0]!.pending_action ?? null).toBeNull();
  });

  it("marks a leg that is being closed, so this screen does not close it too", () => {
    const closing = leg("a", 2, { pending_action: "EXIT", pending_key: KEY, pending_lots: 2 });
    const { book: after, changed } = absorbExits(book([leg("a"), leg("b")]), { legs: [closing, leg("b")], closed_legs: [] });
    expect(changed).toBe(true);
    expect(after.legs[0]).toMatchObject({ pending_action: "EXIT", pending_key: KEY, pending_lots: 2 });
    expect(after.legs[1]!.pending_action ?? null).toBeNull();
  });

  it("does not take an old mark back after the exit was booked here", () => {
    const closing = leg("a", 2, { pending_action: "EXIT", pending_key: KEY, pending_lots: 1 });
    const here = book([leg("a", 1)], [record("a", 1, 50)], 50);
    expect(absorbExits(here, { legs: [closing], closed_legs: [] }).changed).toBe(false);
  });

  it("leaves closed records without a key alone", () => {
    const old = { ...record("a", 1, 5), exit_key: null };
    expect(absorbExits(book([leg("a")]), { legs: [leg("a")], closed_legs: [old] }).changed).toBe(false);
  });

  it("writes the key of the order on what this screen closes", () => {
    const marked = markPending(book([leg("a")]), new Map([["a", 2]]), "EXIT", KEY);
    const result = {
      trading_mode: "PAPER_LIVE", action: "SQUARE_OFF_ALL", complete: true,
      fills: [{ order_id: "o", is_parent: false, contract_id: leg("a").contract_id, side: "BUY", lots: 2, quantity: 130, filled_qty: 130, fill_price: "90", status: "FILLED" }],
    } as unknown as ExecutionResult;
    const { book: after } = applyResult(marked, KEY, result);
    expect(after.closedLegs.map((c) => c.exit_key)).toEqual([KEY]);
  });
});

const guard = (more: Partial<StrategyGuard> = {}) =>
  ({ strategy_id: "s1", name: "Condor", real: false, mode: "ASSISTED", asks_first: false, stop: null, target: null, margin: null, legs: [], alerts: [], blind: null, exits: 0, ...more }) as StrategyGuard;
const state = (...guards: StrategyGuard[]): GuardsState => ({ automatic_real: false, guards });
const alert = (s: string) => ({ level: "strategy:stop", kind: "stop", state: s, leg_id: null, name: "", text: "", at: "2026-01-20T05:00:00Z", message: null }) as StrategyGuard["alerts"][number];

describe("levels", () => {
  it("writes levels in rupees or in per cent", () => {
    expect(levelText(null)).toBe("--");
    expect(levelText({ value: 125000, unit: "INR", rupees: 125000 })).toContain("1,25,000");
    expect(levelText({ value: 2, unit: "PCT", rupees: 3200 })).toMatch(/^2% \(.*3,200\)$/);
  });

  it("rings only while an answer is missing, real money first", () => {
    const paper = guard({ alerts: [alert("RINGING")] });
    const real = guard({ strategy_id: "s2", real: true, alerts: [alert("RINGING"), alert("KEPT")] });
    expect(ringing(state(paper, real)).map((r) => r.guard.strategy_id)).toEqual(["s2", "s1"]);
    expect(ringing(state(guard({ alerts: [alert("EXITING"), alert("REACHED")] })))).toEqual([]);
  });

  it("notices exits of the server when they start and when they are booked", () => {
    const quiet = state(guard({ exits: 1 }));
    expect(newExits(quiet, quiet)).toEqual([]);
    expect(newExits(quiet, state(guard({ exits: 1, alerts: [alert("EXITING")] })))).toEqual(["s1"]);
    expect(newExits(quiet, state(guard({ exits: 2 })))).toEqual(["s1"]);
  });

  it("keeps the page awake only while something is watched", () => {
    expect(needsWatching(null)).toBe(false);
    expect(needsWatching(state(guard()))).toBe(false);
    const stop = { value: 1, unit: "INR" as const, rupees: 1 };
    const legs = [{ leg_id: "a", contract_id: "C1", side: "SELL", lots: 1, stop: null, target: null, at_dhan: false }] as StrategyGuard["legs"];
    expect(needsWatching(state(guard({ stop, legs })))).toBe(true);
    expect(needsWatching(state(guard({ stop })))).toBe(false); // everything is closed
  });

  it("shows slippage as lost, gained or not known", () => {
    expect([1.24, -0.3, 0.01, null].map(slippageText)).toEqual(["+1.2%", "−0.3%", "0.0%", "--"]);
    expect(slippageTone(1)).toContain("rose");
    expect(slippageTone(-1)).toContain("emerald");
  });
});

const sync: DhanSync = {
  connected: true, problem: null, checked_at: "2026-01-20T05:00:00Z",
  contracts: [{ contract_id: "C1", app_quantity: 130, dhan_quantity: 65, status: "MISMATCH", detail: "App 130, Dhan 65" }],
  orders: [],
};
const order = (more: Partial<OrderLine>) => ({ id: "o1", money: "real", quantity: 130, filled: 0, status: "REJECTED", problem: null, ...more }) as OrderLine;

describe("the label of Dhan", () => {
  it("is not known without an answer, and says when it was last checked", () => {
    expect(contractSync(null, "C1")).toBeNull();
    expect(contractSync(sync, "C1")!.status).toBe("MISMATCH");
    const lost = contractSync({ ...sync, connected: false, problem: "Dhan does not answer.", contracts: [] }, "C1")!;
    expect(lost).toEqual({ status: "UNKNOWN", detail: "Dhan does not answer. Last checked at 10:30." });
  });

  it("shows only real orders and gives the reason of a failure", () => {
    expect(orderSync(sync, order({ money: "paper" }))).toBeNull();
    expect(orderSync(sync, order({ problem: "Margin" }))).toEqual({ status: "FAILED", detail: "Refused: Margin" });
    expect(orderSync(sync, order({ filled: 130 }))!.status).toBe("FILLED");
    expect(orderSync(sync, order({ status: "PART_TRADED", filled: 65 }))).toEqual({ status: "WAITING", detail: "65 of 130" });
  });

  it("puts the most serious label on the strategy", () => {
    const of = (status: "IN_SYNC" | "WAITING" | "MISMATCH") => ({ status, detail: "" });
    expect(worstSync([of("IN_SYNC"), of("MISMATCH"), of("WAITING"), null])!.status).toBe("MISMATCH");
    expect(worstSync([null])).toBeNull();
  });
});

describe("the order view of Portfolio", () => {
  beforeEach(() => {
    const kept = new Map<string, string>();
    vi.stubGlobal("window", { sessionStorage: { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => kept.set(k, v) } });
    useUiStore.setState({ navMode: "builder", portfolioView: "strategies" });
  });

  it("is what an old saved Orders page opens", () => {
    window.sessionStorage.setItem("tradefastly_page", "orders");
    restorePage();
    expect(useUiStore.getState()).toMatchObject({ navMode: "portfolio", portfolioView: "orders" });
  });

  it("is still there after a refresh", async () => {
    await showPortfolio("orders", { tab: "dhan" });
    expect(useUiStore.getState().ordersView.tab).toBe("dhan");
    useUiStore.setState({ navMode: "builder", portfolioView: "strategies" });
    restorePage();
    expect(useUiStore.getState()).toMatchObject({ navMode: "portfolio", portfolioView: "orders" });
  });
});
