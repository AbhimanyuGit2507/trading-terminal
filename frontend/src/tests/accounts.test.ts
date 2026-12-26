import { beforeEach, describe, expect, it, vi } from "vitest";
import { copiesText, copyingAccounts, hasCopyProblem, loginText } from "@/lib/accounts";
import * as api from "@/lib/api/client";
import type { AccountCopy, BrokerAccount, ExecutionResult, StrategyLeg } from "@/lib/api/types";
import { useAccountsStore } from "@/stores/accountsStore";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { paperModeFor, useStrategyStore } from "@/stores/strategyStore";

const CID = "NSE_FNO:NIFTY:2027-01-07:24400:CE";

function account(over: Partial<BrokerAccount> = {}): BrokerAccount {
  return {
    id: "m",
    name: "Mum",
    lot_multiplier: 1,
    copy_trades: true,
    live_orders: false,
    stopped: false,
    dhan: { connected: false, mode: "NO_TOKEN" },
    ...over,
  } as BrokerAccount;
}

const copy = (over: Partial<AccountCopy> = {}): AccountCopy => ({
  account_id: "m",
  name: "Mum",
  status: "DONE",
  lots: 2,
  message: "",
  ...over,
});

const LEG: StrategyLeg = {
  leg_id: "a", contract_id: CID, symbol: "NIFTY", exchange: "NSE_FNO", expiry: "2027-01-07", strike: 24400,
  option_type: "CE", side: "SELL", lots: 1, lot_size: 65, entry_price: 100, entry_iv: 0.14, enabled: true, status: "OPEN",
};

function answer(accounts: AccountCopy[]): ExecutionResult {
  return {
    idempotency_key: "k", trading_mode: "PAPER_LIVE", executed_at: "2027-01-04T10:00:00+05:30", complete: true, accounts,
    fills: [{
      contract_id: CID, side: "SELL", lots: 1, quantity: 65, filled_qty: 65, fill_price: 100, status: "FILLED",
      slice_index: 0, total_slices: 1, leg_id: "a",
    }],
  } as unknown as ExecutionResult;
}

describe("which accounts take a new trade", () => {
  const paper = account();
  const live = account({ id: "r", name: "Ravi", live_orders: true });

  it("sends real trades only where real orders were switched on", () => {
    expect(copyingAccounts([paper, live], "DHAN_LIVE")).toEqual([live]);
    expect(copyingAccounts([paper, live], "PAPER_LIVE")).toEqual([paper, live]);
  });

  it("leaves out stopped and switched-off accounts, the sandbox and replays", () => {
    expect(copyingAccounts([account({ stopped: true }), account({ copy_trades: false })], "PAPER_LIVE")).toEqual([]);
    expect(copyingAccounts([live], "DHAN_SANDBOX")).toEqual([]);
    expect(copyingAccounts([live], "SIMULATOR")).toEqual([]);
    expect(copyingAccounts([live], "PAPER")).toEqual([]);
  });
});

describe("results in words", () => {
  it("names every account", () => {
    const list = [copy(), copy({ name: "Ravi", status: "PROBLEM", lots: 0, message: "Insufficient funds." })];
    expect(copiesText(list)).toBe("Mum: done, 2 lots. Ravi: PROBLEM, Insufficient funds.");
    expect(hasCopyProblem(list)).toBe(true);
    expect(hasCopyProblem([copy({ status: "SKIPPED" })])).toBe(false);
    expect(copiesText(undefined)).toBe("");
  });

  it("says when a login has run out", () => {
    const dhan = { client_id_masked: "10****01", trading_ready: false } as BrokerAccount["dhan"];
    expect(loginText(account({ dhan })).ok).toBe(false);
    expect(loginText(account({ dhan })).text).toContain("expired");
  });
});

describe("a value the server can't accept", () => {
  it("is explained in words", () => {
    expect(api.detailText([{ msg: "Input should be less than or equal to 50", loc: [] }])).toBe(
      "This value should be less than or equal to 50."
    );
    expect(api.detailText("Give the account a name.")).toBe("Give the account a name.");
  });
});

describe("placing a trade with extra accounts", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useAccountsStore.setState({ accounts: [account(), account({ id: "x", copy_trades: false })] });
    useRiskStore.setState({ executionMode: "PAPER_LIVE" });
    useMarketStore.setState({ feedStatus: "LIVE_DHAN" });
    useStrategyStore.setState({ legs: [{ ...LEG }], closedLegs: [], isExecuting: false, workspaceMode: "builder", lotMultiplier: 1 });
    vi.spyOn(api, "createStrategy").mockRejectedValue(new Error("offline"));
  });

  it("names the accounts and reports what each one did", async () => {
    const send = vi.spyOn(api, "executeOrders").mockResolvedValue(answer([copy()]));
    const res = await useStrategyStore.getState().placePlans();
    expect(send.mock.calls[0]?.[0].account_ids).toEqual(["m"]);
    expect(res.message).toContain("Mum: done, 2 lots.");
    expect(useStrategyStore.getState().noticeTone).toBe("ok");
  });

  it("shows a copy problem in red without treating the own order as failed", async () => {
    vi.spyOn(api, "executeOrders").mockResolvedValue(
      answer([copy({ status: "PROBLEM", lots: 0, message: "Token expired" })])
    );
    const res = await useStrategyStore.getState().placePlans();
    expect(res.ok).toBe(true);
    expect(useStrategyStore.getState().noticeTone).toBe("err");
    expect(useStrategyStore.getState().legs[0]?.placed_mode).toBe("PAPER_LIVE");
  });

  it("does not name accounts for practice on recorded prices", async () => {
    useMarketStore.setState({ feedStatus: "DISCONNECTED" });
    const send = vi.spyOn(api, "executeOrders").mockResolvedValue(answer([]));
    await useStrategyStore.getState().placePlans();
    expect(send.mock.calls[0]?.[0]).toMatchObject({ trading_mode: "SIMULATOR", account_ids: [] });
    expect(paperModeFor("simulator", "LIVE_DHAN")).toBe("SIMULATOR");
  });

  it("closes a live paper trade as one, so its copies close too, even if the prices went away", async () => {
    useMarketStore.setState({ feedStatus: "DISCONNECTED" });
    useStrategyStore.setState({ legs: [{ ...LEG, placed_mode: "PAPER_LIVE" }] });
    const send = vi.spyOn(api, "executeOrders").mockResolvedValue({ ...answer([copy()]), fills: [] });
    await useStrategyStore.getState().squareOffAll();
    expect(send.mock.calls[0]?.[0]).toMatchObject({ trading_mode: "PAPER_LIVE", action: "SQUARE_OFF_ALL" });
  });
});
