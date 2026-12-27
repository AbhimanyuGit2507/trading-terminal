import type {
  BacktestLegRule,
  BacktestRunRequest,
  BacktestRunResponse,
  BreakoutRule,
  CompareResponse,
  TogetherResponse,
  VaryField,
} from "@/lib/api/types";
import type { Verdict } from "@/lib/automation";
import { formatInr } from "@/lib/format";

export function newLeg(
  option_type: "CE" | "PE",
  side: "BUY" | "SELL",
  strike_offset = 0,
  stop_loss_pct: number | null = null,
  when: BacktestLegRule["when"] = "BOTH"
): BacktestLegRule {
  return {
    option_type,
    side,
    lots: 1,
    strike_selection: "ATM_OFFSET",
    strike_offset,
    target_value: 0,
    stop_loss_pct,
    target_pct: null,
    trail_sl_pct: null,
    wait_trade_pct: null,
    reentry: "NONE",
    max_reentries: 1,
    when,
  };
}

export const DEFAULT_BREAKOUT: BreakoutRule = {
  watch: "INDEX",
  range_until: "09:45",
  last_entry: "14:00",
  buffer_pct: 0,
  stop_at: "OTHER_SIDE",
  target_x: null,
  max_trades: 1,
};

export function newRequest(from_date: string, to_date: string): BacktestRunRequest {
  return {
    symbol: "NIFTY",
    from_date,
    to_date,
    entry_time: "09:20",
    exit_time: "15:15",
    strategy_type: "intraday",
    weekdays: [0, 1, 2, 3, 4],
    expiry_only: false,
    overall_sl_inr: null,
    overall_target_inr: null,
    include_charges: true,
    expiry_rule: "CURRENT",
    days_to_expiry: null,
    slippage_pct: 0.5,
    move_sl_to_cost: false,
    lock_profit_trigger_inr: null,
    lock_profit_floor_inr: 0,
    lock_profit_step_inr: null,
    lock_profit_raise_inr: 0,
    breakout: null,
    vix_min: null,
    vix_max: null,
    gap_min_pct: null,
    gap_max_pct: null,
    legs: [newLeg("CE", "SELL", 0, 25), newLeg("PE", "SELL", 0, 25)],
  };
}

export interface ReadyStrategy {
  id: string;
  name: string;
  idea: string;
  risk: string;
  rules: Partial<BacktestRunRequest>;
}

/** Starting points, not recommendations: each still has to pass a test and paper trading. */
export const READY_STRATEGIES: ReadyStrategy[] = [
  {
    id: "straddle",
    name: "Morning straddle",
    idea: "Sell the call and the put nearest the price, each with a 25% stop.",
    risk: "Earns on quiet days. A jump past the stops costs more than planned.",
    rules: { legs: [newLeg("CE", "SELL", 0, 25), newLeg("PE", "SELL", 0, 25)] },
  },
  {
    id: "expiry_straddle",
    name: "Expiry-day straddle",
    idea: "The same trade, only on expiry day, when premium fades fastest.",
    risk: "Expiry afternoons can move very fast.",
    rules: { expiry_only: true, legs: [newLeg("CE", "SELL", 0, 25), newLeg("PE", "SELL", 0, 25)] },
  },
  {
    id: "strangle",
    name: "Wide strangle",
    idea: "Sell a call and a put four strikes away, each with a 30% stop.",
    risk: "Smaller premium, more room. Big moves still hurt.",
    rules: { legs: [newLeg("CE", "SELL", 4, 30), newLeg("PE", "SELL", -4, 30)] },
  },
  {
    id: "iron_fly",
    name: "Iron fly",
    idea: "A straddle with a bought call and put four strikes away.",
    risk: "The loss is capped, but four legs cost more to trade.",
    rules: { legs: [newLeg("CE", "SELL"), newLeg("PE", "SELL"), newLeg("CE", "BUY", 4), newLeg("PE", "BUY", -4)] },
  },
  {
    id: "orb_buy",
    name: "Opening range breakout",
    idea: "Watch the price until 9:45. Buy a call if it breaks above, a put if it breaks below.",
    risk: "You can lose only the premium, but most breakouts fail.",
    rules: {
      entry_time: "09:15",
      breakout: DEFAULT_BREAKOUT,
      legs: [newLeg("CE", "BUY", 0, null, "UP"), newLeg("PE", "BUY", 0, null, "DOWN")],
    },
  },
  {
    id: "orb_spread",
    name: "Breakout with a spread",
    idea: "The same breakout, but sell the option the price is moving away from, with a hedge.",
    risk: "Both profit and loss are capped.",
    rules: {
      entry_time: "09:15",
      breakout: DEFAULT_BREAKOUT,
      legs: [
        newLeg("PE", "SELL", 0, null, "UP"),
        newLeg("PE", "BUY", -4, null, "UP"),
        newLeg("CE", "SELL", 0, null, "DOWN"),
        newLeg("CE", "BUY", 4, null, "DOWN"),
      ],
    },
  },
  {
    id: "premium_breakout",
    name: "Premium breakdown",
    idea: "Watch each option until 9:45 and sell it only once its premium falls below its morning range.",
    risk: "Exits when the premium returns to the top of the range.",
    rules: {
      entry_time: "09:20",
      breakout: { ...DEFAULT_BREAKOUT, watch: "PREMIUM" },
      legs: [newLeg("CE", "SELL"), newLeg("PE", "SELL")],
    },
  },
];

/** A ready strategy on the index and dates already chosen, with every other setting back to normal. */
export function applyReady(ready: ReadyStrategy, current: BacktestRunRequest): BacktestRunRequest {
  return { ...newRequest(current.from_date, current.to_date), symbol: current.symbol, ...structuredClone(ready.rules) };
}

// ------------------------------------------------------------------ in plain words

export function strikeText(leg: BacktestLegRule): string {
  if (leg.strike_selection === "PREMIUM") return `with a premium near ₹${leg.target_value}`;
  if (leg.strike_selection === "DELTA") return `with a delta near ${leg.target_value}`;
  if (leg.strike_selection === "STRADDLE_WIDTH") return `${leg.target_value}× the straddle premium away`;
  const away = leg.option_type === "CE" ? leg.strike_offset : -leg.strike_offset;
  if (away === 0) return "at the money";
  return `${Math.abs(away)} strike${Math.abs(away) === 1 ? "" : "s"} ${away > 0 ? "out of" : "in"} the money`;
}

function legText(leg: BacktestLegRule): string {
  const rules = [
    leg.stop_loss_pct ? `stop ${leg.stop_loss_pct}%` : "",
    leg.target_pct ? `target ${leg.target_pct}%` : "",
    leg.trail_sl_pct ? `trailing stop ${leg.trail_sl_pct}%` : "",
    leg.wait_trade_pct ? `waits for ${leg.wait_trade_pct > 0 ? "+" : ""}${leg.wait_trade_pct}%` : "",
    leg.reentry && leg.reentry !== "NONE" ? `re-enters up to ${leg.max_reentries}×` : "",
  ].filter(Boolean);
  const what = `${leg.side === "SELL" ? "sell" : "buy"} ${leg.lots} lot${leg.lots === 1 ? "" : "s"} of the ${leg.option_type} ${strikeText(leg)}`;
  return rules.length > 0 ? `${what} (${rules.join(", ")})` : what;
}

const list = (legs: BacktestLegRule[]) => legs.map(legText).join(", ");

/** What the strategy does on a day, in sentences someone can check against their intention. */
export function describeStrategy(req: BacktestRunRequest): string[] {
  const { breakout: b, legs } = req;
  const lines: string[] = [];
  if (!b) {
    lines.push(`At ${req.entry_time}, ${list(legs)}.`);
  } else if (b.watch === "INDEX") {
    lines.push(`Watch ${req.symbol} from ${req.entry_time} to ${b.range_until}.`);
    const up = legs.filter((l) => l.when !== "DOWN");
    const down = legs.filter((l) => l.when !== "UP");
    if (up.length > 0) lines.push(`If it then rises above that range: ${list(up)}.`);
    if (down.length > 0) lines.push(`If it falls below: ${list(down)}.`);
    lines.push(`No new trade after ${b.last_entry}${b.max_trades > 1 ? `, at most ${b.max_trades} a day` : ""}.`);
    if (b.stop_at !== "NONE") lines.push(`Exit if ${req.symbol} comes back to the ${b.stop_at === "MIDDLE" ? "middle" : "other side"} of the range.`);
    if (b.target_x) lines.push(`Take profit once ${req.symbol} has moved ${b.target_x}× the range height.`);
  } else {
    lines.push(`At ${req.entry_time}, pick the options and watch their premiums until ${b.range_until}.`);
    lines.push(`Each leg enters when its own premium leaves its range, until ${b.last_entry}: ${list(legs)}.`);
    if (b.stop_at !== "NONE") lines.push(`A leg exits if its premium comes back to the ${b.stop_at === "MIDDLE" ? "middle" : "other side"} of its range.`);
  }
  if (req.overall_sl_inr) lines.push(`Overall SL ${formatInr(req.overall_sl_inr)}.`);
  if (req.overall_target_inr) lines.push(`Overall target ${formatInr(req.overall_target_inr)}.`);
  if (req.lock_profit_trigger_inr) {
    const rise = req.lock_profit_step_inr
      ? `, and ${formatInr(req.lock_profit_raise_inr)} more for every further ${formatInr(req.lock_profit_step_inr)}`
      : "";
    lines.push(`After a profit of ${formatInr(req.lock_profit_trigger_inr)}, keep at least ${formatInr(req.lock_profit_floor_inr)}${rise}.`);
  }
  if (req.move_sl_to_cost) lines.push("When one leg is stopped, move the other stops to their entry price.");
  const when =
    req.strategy_type === "btst" ? " on the next trading day" : req.strategy_type === "positional" ? " on expiry day" : "";
  lines.push(`Close everything at ${req.exit_time}${when}.`);
  const days = [
    req.expiry_only ? "expiry days" : "",
    req.days_to_expiry?.length ? `${req.days_to_expiry.join(", ")} trading days before expiry` : "",
    req.weekdays.length < 5 ? req.weekdays.map((d) => ["Mon", "Tue", "Wed", "Thu", "Fri"][d]).join(", ") : "",
    req.vix_min != null || req.vix_max != null ? `India VIX ${req.vix_min ?? 0} to ${req.vix_max ?? "any"}` : "",
    req.gap_min_pct != null || req.gap_max_pct != null ? `opening gap ${req.gap_min_pct ?? 0}% to ${req.gap_max_pct ?? "any"}%` : "",
  ].filter(Boolean);
  if (days.length > 0) lines.push(`Only trade: ${days.join("; ")}.`);
  return lines;
}

/** How many settings hidden by the simple view are switched on, so none works unseen. */
export function hiddenSettings(req: BacktestRunRequest): number {
  const normal = newRequest(req.from_date, req.to_date);
  const keys = [
    "strategy_type", "expiry_rule", "slippage_pct", "include_charges", "move_sl_to_cost", "expiry_only",
    "lock_profit_trigger_inr", "vix_min", "vix_max", "gap_min_pct", "gap_max_pct",
  ] as const;
  return (
    keys.filter((k) => (req[k] ?? null) !== (normal[k] ?? null)).length +
    (req.weekdays.length < 5 ? 1 : 0) +
    (req.days_to_expiry?.length ? 1 : 0) +
    req.legs.filter((l) => l.trail_sl_pct || l.wait_trade_pct || (l.reentry && l.reentry !== "NONE")).length
  );
}

/** Mistakes worth stopping before a long test. The server checks the rest. */
export function requestProblem(req: BacktestRunRequest): string | null {
  if (!req.from_date || !req.to_date) return "Choose both dates.";
  if (req.from_date > req.to_date) return "The From date is after the To date.";
  if (req.weekdays.length === 0) return "Choose at least one weekday.";
  if (req.breakout && req.breakout.range_until <= req.entry_time) return "The range must end after it starts.";
  if (req.breakout && req.breakout.last_entry < req.breakout.range_until) return "The last entry must be after the range ends.";
  if (req.strategy_type === "intraday" && req.exit_time <= (req.breakout?.range_until ?? req.entry_time)) {
    return "The exit time must be after the entry.";
  }
  return null;
}

// ------------------------------------------------------------------------ verdicts

const MIN_TRADES = 30;

/** How far one backtest can be trusted. */
export function backtestVerdict(res: BacktestRunResponse): Verdict {
  const { trades, total_pnl: total } = res;
  if (trades.length === 0 && res.days_tested === 0) {
    const detail = "No day in these dates could be tested. Check that prices are stored for them, and that your rules don't leave out every day.";
    return { tone: "caution", title: "Nothing was tested", detail };
  }
  if (trades.length === 0) {
    return { tone: "caution", title: "No trades", detail: "The rules never led to a trade in these dates." };
  }
  if (total <= 0) {
    return { tone: "bad", title: "This lost money", detail: "Don't trade it like this. Change the idea, not just one number." };
  }
  const problems: string[] = [];
  if (trades.length < MIN_TRADES) problems.push(`${trades.length} trades are too few to tell skill from luck`);
  if (res.worse_fills_pnl != null && res.worse_fills_pnl <= 0) {
    problems.push("the profit disappears with 1% more slippage");
  }
  const recent = trades.slice(Math.floor(trades.length * 0.7)).reduce((sum, t) => sum + t.net_pnl, 0);
  if (trades.length >= MIN_TRADES && recent <= 0) problems.push("it did not make money in the latest third of its trades");
  const best = trades.map((t) => t.net_pnl).sort((a, b) => b - a).slice(0, 3).reduce((a, b) => a + b, 0);
  if (trades.length >= MIN_TRADES && best >= total) problems.push("without its three best trades it would have lost");
  if (problems.length > 0) {
    const text = problems.join("; ");
    return { tone: "caution", title: "Made money, but don't trust it yet", detail: `${text[0].toUpperCase()}${text.slice(1)}.` };
  }
  return {
    tone: "good",
    title: "Held up in this test",
    detail: "Next, compare similar settings, then paper trade it. A good past is not a promise.",
  };
}

export const VARY_FIELDS: Array<{
  field: VaryField;
  label: string;
  values: Array<number | string | null>;
  show: (v: number | string | null) => string;
  breakout?: "ANY" | "INDEX";
}> = [
  { field: "stop_loss_pct", label: "Leg SL", values: [15, 25, 35, 50, 75, null], show: (v) => (v === null ? "None" : `${v}%`) },
  { field: "target_pct", label: "Leg target", values: [25, 50, 75, null], show: (v) => (v === null ? "None" : `${v}%`) },
  { field: "strike_shift", label: "Strikes further out", values: [0, 1, 2, 4], show: (v) => `+${v}` },
  { field: "range_until", label: "Range ends", values: ["09:30", "09:45", "10:00", "10:15"], show: String, breakout: "ANY" },
  {
    field: "breakout_stop",
    label: "Breakout stop",
    values: ["NONE", "MIDDLE", "OTHER_SIDE"],
    show: (v) => ({ NONE: "None", MIDDLE: "Middle", OTHER_SIDE: "Other side" })[String(v)] ?? String(v),
    breakout: "ANY",
  },
  { field: "buffer_pct", label: "Breakout buffer", values: [0, 0.05, 0.1, 0.2], show: (v) => `${v}%`, breakout: "INDEX" },
  { field: "entry_time", label: "Entry time", values: ["09:20", "09:45", "10:15", "11:00"], show: String },
  { field: "exit_time", label: "Exit time", values: ["12:30", "14:00", "15:00", "15:15"], show: String },
  { field: "days_to_expiry", label: "Days to expiry", values: [0, 1, 2, 3, 4], show: (v) => (v === 0 ? "Expiry day" : `${v}`) },
  { field: "vix_max", label: "Highest VIX", values: [13, 16, 20, null], show: (v) => (v === null ? "Any" : `${v}`) },
  { field: "slippage_pct", label: "Slippage", values: [0, 0.5, 1, 2], show: (v) => `${v}%` },
];

export function varyFieldsFor(req: BacktestRunRequest) {
  return VARY_FIELDS.filter((f) => {
    if (f.breakout && !req.breakout) return false;
    if (f.breakout === "INDEX" && req.breakout?.watch !== "INDEX") return false;
    if (f.field === "entry_time" && req.breakout) return false; // it starts the range, so "Range ends" fits better
    if (f.field === "days_to_expiry" && req.expiry_only) return false;
    return f.field !== "strike_shift" || req.legs.every((l) => l.strike_selection === "ATM_OFFSET");
  });
}

function currentValue(field: VaryField, req: BacktestRunRequest): number | string | null | undefined {
  if (field === "range_until") return req.breakout?.range_until;
  if (field === "breakout_stop") return req.breakout?.stop_at;
  if (field === "buffer_pct") return req.breakout?.buffer_pct;
  if (field === "strike_shift") return 0;
  if (field === "days_to_expiry") return undefined;
  if (field === "stop_loss_pct" || field === "target_pct") {
    const having = req.legs.map((l) => l[field] ?? null).filter((v) => v !== null);
    if (having.length === 0) return null;
    return having.every((v) => v === having[0]) ? having[0] : undefined;
  }
  return req[field];
}

/** The usual values to try, plus the one in use, so your own settings are always in the table. */
export function valuesToTry(field: VaryField, req: BacktestRunRequest): Array<number | string | null> {
  const spec = VARY_FIELDS.find((f) => f.field === field);
  const values = [...(spec?.values ?? [])];
  const mine = currentValue(field, req);
  if (mine !== undefined && !values.includes(mine)) values.push(mine);
  return values.sort((a, b) => (a === null ? 1 : b === null ? -1 : a < b ? -1 : a > b ? 1 : 0));
}

export function compareVerdict(res: CompareResponse): Verdict {
  const total = res.variants.length;
  if (res.best_earlier == null || res.best_earlier_later_rank == null) {
    return { tone: "caution", title: "Nothing to compare", detail: "None of these settings traded in the earlier dates." };
  }
  const good = res.variants.filter((v) => v.earlier.net_pnl > 0 && v.later.net_pnl > 0).length;
  const best = res.variants[res.best_earlier];
  const rank = `The setting that was best earlier came ${res.best_earlier_later_rank} of ${total} on the later dates.`;
  if (good >= total * 0.7) {
    return { tone: "good", title: "Most settings worked in both periods", detail: `${good} of ${total} made money earlier and later, so the idea does not hang on one number. ${rank}` };
  }
  if (good === 0) {
    return { tone: "bad", title: "None of these settings worked", detail: `No setting made money in both periods. ${rank}` };
  }
  if (good < total * 0.3 || best.later.net_pnl <= 0) {
    return { tone: "bad", title: "This looks like luck", detail: `Only ${good} of ${total} settings made money in both periods. ${rank}` };
  }
  return { tone: "caution", title: "Mixed", detail: `${good} of ${total} settings made money in both periods. ${rank}` };
}

export function togetherVerdict(res: TogetherResponse): Verdict {
  const apart = res.members.reduce((sum, m) => sum + m.stats.max_drawdown, 0);
  const fall = res.combined.max_drawdown;
  let pair: [string, string] | null = null;
  let most = 0.6;
  res.likeness.forEach((row, i) =>
    row.forEach((v, j) => {
      if (j > i && v !== null && v > most) {
        most = v;
        pair = [res.members[i].name, res.members[j].name];
      }
    })
  );
  const falls = `Max drawdown together was ${formatInr(fall)}. Added up one by one it is ${formatInr(apart)}.`;
  if (res.combined.net_pnl <= 0) return { tone: "bad", title: "Together they lost money", detail: falls };
  if (res.combined.trades < MIN_TRADES) {
    return { tone: "caution", title: "Too few days to judge", detail: `Only ${res.combined.trades} days had a trade. ${falls}` };
  }
  if (pair) {
    return { tone: "caution", title: "Some of these are nearly the same bet", detail: `${pair[0]} and ${pair[1]} mostly win and lose on the same days. ${falls}` };
  }
  return { tone: "good", title: "They spread the risk", detail: falls };
}
