import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "@/lib/api/client";
import type { IntradayRules, IntradayState, IntradayTrade, MinuteCandle } from "@/lib/api/types";
import {
  candleIsCurrent,
  candleMove,
  clockText,
  exitRange,
  exitsText,
  inSets,
  isOpenTrade,
  istClock,
  points,
  resultAt,
  ruleText,
  ruleTime,
  statusText,
  totalPnl,
} from "@/lib/intraday";
import { useIntradayStore } from "@/stores/intradayStore";

const RULES: IntradayRules = {
  real: false,
  rules: [
    { id: "a", kind: "CLOSE_AT", on: true, time: "15:25", days: "NORMAL", unit: "INR" },
    { id: "b", kind: "CLOSE_AT", on: true, time: "14:25", days: "EXPIRY", unit: "INR" },
  ],
};
const NOON = new Date("2026-12-29T12:00:00+05:30");

const trade = (over: Partial<IntradayTrade> = {}): IntradayTrade => ({
  id: "t", contract_id: "c", name: "NIFTY 24400 CE", side: "BUY", lots: 1, open_lots: 1, filled_lots: 1, trading_mode: "PAPER_LIVE",
  product_type: "MARGIN", auto_exit: true, exit_at: "2026-12-29T09:55:00Z", status: "OPEN",
  opened_at: "2026-12-29T05:00:00Z", accounts: [], ...over,
}) as IntradayTrade;

describe("exit times", () => {
  it("uses the expiry-day time only on the day the option expires", () => {
    expect(ruleTime(RULES, "CLOSE_AT", "2026-12-29", NOON)).toBe("14:25"); // a Tuesday
    expect(ruleTime(RULES, "CLOSE_AT", "2027-01-05", NOON)).toBe("15:25");
    expect(ruleTime(RULES, "LAST_ENTRY", "2027-01-05", NOON)).toBeNull();
  });

  it("takes the earliest rule that is on and meant for today", () => {
    const more = (days: "TUE" | "WED", on: boolean): IntradayRules => ({
      real: false,
      rules: [...RULES.rules, { id: "c", kind: "CLOSE_AT", on, time: "13:00", days, unit: "INR" }],
    });
    expect(ruleTime(more("TUE", true), "CLOSE_AT", "2027-01-05", NOON)).toBe("13:00");
    expect(ruleTime(more("TUE", false), "CLOSE_AT", "2027-01-05", NOON)).toBe("15:25");
    expect(ruleTime(more("WED", true), "CLOSE_AT", "2027-01-05", NOON)).toBe("15:25");
  });

  it("puts a rule in words", () => {
    expect(ruleText(RULES.rules[1]!)).toBe("2:25 PM, expiry day");
    const loss = { id: "l", kind: "SET_LOSS", on: true, value: 2000, days: "ALL", unit: "INR" } as const;
    expect(ruleText(loss)).toBe("₹2,000");
    expect(ruleText({ ...loss, value: 30, unit: "PCT" })).toBe("30% of the premium");
  });

  it("shows Indian time wherever the browser is", () => {
    expect(istClock("2026-12-29T09:55:00Z")).toBe("15:25");
    expect([clockText("15:25"), clockText("09:05"), clockText("12:00")]).toEqual(["3:25 PM", "9:05 AM", "12:00 PM"]);
    expect(statusText(trade())).toBe("Closes at 3:25 PM");
    expect(statusText(trade({ auto_exit: false }))).toBe("No closing time");
  });
});

describe("stop loss and target", () => {
  it("says what is won or lost at a price", () => {
    expect(resultAt("BUY", 100, 80, 65)).toBe(-1300);
    expect(resultAt("SELL", 100, 130, 65)).toBe(-1950);
  });

  it("lets a trade run until just before the option stops trading", () => {
    expect([exitRange(false).max, exitRange(true).max]).toEqual(["15:44", "15:29"]);
  });

  it("puts the exits in words", () => {
    expect(exitsText(trade())).toBe("");
    expect(exitsText(trade({ stop_price: 80, target_price: 150 }))).toBe("Stop loss ₹80, target ₹150");
  });

  it("keeps what one press opened together", () => {
    const pair = [trade({ id: "1", set_id: "s", set_name: "UP", pnl: 500 }), trade({ id: "2", set_id: "s", set_name: "UP", pnl: -200 })];
    const sets = inSets([...pair, trade({ id: "3", pnl: null })]);
    expect(sets.map((s) => [s.name, s.trades.length, s.pnl])).toEqual([["UP", 2, 300], [null, 1, null]]);
    expect(totalPnl([pair[0]!, trade({ pnl: null })])).toBeNull(); // half a result would mislead
    expect(isOpenTrade(trade({ status: "COPIES" }))).toBe(true);
  });
});

describe("one-minute candle", () => {
  const candle: MinuteCandle = {
    start: "2026-12-29T12:00:00+05:30", open: 24010, high: 24018, low: 24003.5, last: 24012, whole: true,
  };

  it("counts points from the candle's open", () => {
    expect(candleMove(candle)).toEqual({ open: 24010, now: 2, high: 8, low: -6.5 });
    expect([points(8), points(-6.5), points(0)]).toEqual(["+8.00", "-6.50", "0.00"]);
  });

  it("disappears when prices stop", () => {
    expect(candleIsCurrent(candle, NOON.getTime() + 59_000)).toBe(true);
    expect(candleIsCurrent(candle, NOON.getTime() + 120_000)).toBe(false);
    expect(candleIsCurrent(undefined, NOON.getTime())).toBe(false);
  });
});

describe("the list of trades", () => {
  beforeEach(() => useIntradayStore.setState({ data: null, problem: null }));

  it("ignores an answer that was asked before the last change", async () => {
    const old = { rules: RULES, buttons: { active: null, plans: [], mode: "ASSISTED", product_type: "MARGIN", one_tap: false, undo: false }, stocks: [], trades: [], levels: [], runs: [] } as unknown as IntradayState;
    useIntradayStore.setState({ data: old });
    let answer: (v: IntradayState) => void = () => undefined;
    vi.spyOn(api, "getIntraday").mockReturnValue(new Promise((r) => (answer = r)));
    const loading = useIntradayStore.getState().load();
    useIntradayStore.getState().put(trade());
    answer(old);
    await loading;
    expect(useIntradayStore.getState().data?.trades).toHaveLength(1);
  });
});
