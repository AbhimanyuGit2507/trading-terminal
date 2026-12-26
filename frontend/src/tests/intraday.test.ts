import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "@/lib/api/client";
import type { IntradayState, IntradayTrade, MinuteCandle } from "@/lib/api/types";
import {
  candleIsCurrent,
  candleMove,
  clockText,
  defaultExitTime,
  exitRange,
  exitsText,
  isOpenTrade,
  istClock,
  levelPrice,
  lotsWithin,
  openingProblem,
  points,
  resultAt,
  statusText,
} from "@/lib/intraday";
import { useIntradayStore } from "@/stores/intradayStore";

const SETTINGS = { exit_time: "15:25", expiry_exit_time: "14:25", stop_pct: null, target_pct: null, max_loss_inr: null };
const NOON = new Date("2026-12-29T12:00:00+05:30");

const trade = (over: Partial<IntradayTrade> = {}): IntradayTrade => ({
  id: "t", contract_id: "c", name: "NIFTY 24400 CE", side: "BUY", lots: 1, open_lots: 1, filled_lots: 1, trading_mode: "PAPER_LIVE",
  product_type: "MARGIN", auto_exit: true, exit_at: "2026-12-29T09:55:00Z", status: "OPEN",
  opened_at: "2026-12-29T05:00:00Z", accounts: [], ...over,
}) as IntradayTrade;

describe("exit times", () => {
  it("uses the expiry-day time only on the day the option expires", () => {
    expect(defaultExitTime(SETTINGS, "2026-12-29", "MARGIN", true, NOON)).toBe("14:25");
    expect(defaultExitTime(SETTINGS, "2027-01-05", "MARGIN", true, NOON)).toBe("15:25");
  });

  it("leaves real MIS trades before Dhan's own exit", () => {
    expect(defaultExitTime(SETTINGS, "2027-01-05", "INTRADAY", true, NOON)).toBe("15:20");
    expect(defaultExitTime(SETTINGS, "2027-01-05", "INTRADAY", false, NOON)).toBe("15:25");
    expect(defaultExitTime(SETTINGS, "2026-12-29", "INTRADAY", true, NOON)).toBe("14:25");
  });

  it("shows Indian time wherever the browser is", () => {
    expect(istClock("2026-12-29T09:55:00Z")).toBe("15:25");
    expect([clockText("15:25"), clockText("09:05"), clockText("12:00")]).toEqual(["3:25 PM", "9:05 AM", "12:00 PM"]);
    expect(statusText(trade())).toBe("Closes at 3:25 PM");
    expect(statusText(trade({ auto_exit: false }))).toBe("No timed exit");
  });
});

describe("stop loss and target", () => {
  it("puts a percentage on the right side of the price, at a price Dhan accepts", () => {
    expect(levelPrice("stop", "BUY", 101.3, { pct: 20 })).toBe(81.05);
    expect(levelPrice("target", "BUY", 100, { pct: 50 })).toBe(150);
    expect(levelPrice("stop", "SELL", 100, { pct: 30 })).toBe(130);
    expect(levelPrice("target", "SELL", 100, { pct: 50 })).toBe(50);
    expect(levelPrice("stop", "BUY", 100, { price: 77 })).toBe(77);
    expect(levelPrice("stop", "BUY", 100, null)).toBeNull();
  });

  it("says what is lost at the stop, and how many lots fit a limit", () => {
    expect(resultAt("BUY", 100, 80, 65)).toBe(-1300);
    expect(resultAt("SELL", 100, 130, 65)).toBe(-1950);
    expect(lotsWithin(5000, "BUY", 100, 80, 65)).toBe(3);
    expect(lotsWithin(1000, "BUY", 100, 80, 65)).toBe(0);
  });

  it("lets a trade run until just before the option stops trading", () => {
    expect([exitRange(false).max, exitRange(true).max]).toEqual(["15:44", "15:29"]);
  });

  it("puts the exits in words", () => {
    expect(exitsText(trade())).toBe("");
    expect(exitsText(trade({ stop_price: 80, target_price: 150 }))).toBe("Stop loss ₹80, target ₹150");
  });

  it("says beside the button when a trade did not simply open", () => {
    expect(openingProblem(trade())).toBeNull();
    expect(openingProblem(trade({ status: "FAILED", message: "No funds." }))).toBe("Nothing was opened. No funds.");
    expect(openingProblem(trade({ lots: 3, filled_lots: 1 }))).toBe("Only 1 of 3 lots were filled.");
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
    const old = { settings: SETTINGS, trades: [] } as IntradayState;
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
