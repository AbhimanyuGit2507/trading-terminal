import { describe, expect, it } from "vitest";
import type { JournalHabit, JournalTrade } from "@/lib/api/types";
import { calendarWeeks, habitSentence, NO_RULES, tradeName, withHabitRule, worstHabit } from "@/lib/journal";

const habit = (over: Partial<JournalHabit>): JournalHabit => ({
  key: "quick_after_loss",
  title: "Rushing back in after a loss",
  detail: "",
  trades: 12,
  won: 3,
  net: -6000,
  average: -500,
  other_average: 250,
  enough: true,
  rule: { pause_after_loss_min: 30 },
  ...over,
});

describe("journal", () => {
  it("points at the costliest habit that has enough trades", () => {
    const few = habit({ key: "a", net: -90000, enough: false });
    const cheap = habit({ key: "b", net: -100 });
    const main = habit({ key: "c" });
    expect(worstHabit([few, cheap, main])?.key).toBe("c");
    expect(worstHabit([few, habit({ net: 500 })])).toBeNull();
  });

  it("says when a result proves little", () => {
    expect(habitSentence(habit({}))).toContain("12 trades lost");
    expect(habitSentence(habit({ enough: false, trades: 1 }))).toMatch(/^1 trade lost .*Too few to judge/);
  });

  it("adds a habit's rule without loosening a stricter one", () => {
    expect(withHabitRule(NO_RULES, habit({}))).toMatchObject({ enabled: true, pause_after_loss_min: 30 });
    expect(withHabitRule({ ...NO_RULES, pause_after_loss_min: 60 }, habit({})).pause_after_loss_min).toBe(60);
    const most = habit({ rule: { max_trades_per_day: 3 } });
    expect(withHabitRule({ ...NO_RULES, max_trades_per_day: 2 }, most).max_trades_per_day).toBe(2);
    expect(withHabitRule(NO_RULES, habit({ rule: { no_expiry_day: true } })).no_expiry_day).toBe(true);
  });

  it("lays out whole weeks and leaves out the future", () => {
    const weeks = calendarWeeks({ to_day: "2026-12-23", days: [{ day: "2026-12-21", trades: 2, net: -50 }] }, 2);
    expect(weeks.map((w) => w.map((c) => c?.day ?? null))).toEqual([
      ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"],
      ["2026-12-21", "2026-12-22", "2026-12-23", null, null],
    ]);
    expect(weeks[1][0]).toMatchObject({ net: -50, trades: 2 });
  });

  it("names a trade by its legs", () => {
    const leg = { contract_id: "", expiry: "2026-12-29", quantity: 65, entry_price: 1, exit_price: null, expired: false };
    const trade = {
      symbol: "NIFTY",
      legs: [
        { ...leg, option_type: "CE", strike: 25500, side: "SELL" },
        { ...leg, option_type: "FUT", strike: null, side: "BUY" },
      ],
    } as unknown as JournalTrade;
    expect(tradeName(trade)).toMatch(/^NIFTY .*: Sell 25500 CE, Buy FUT$/);
  });
});
