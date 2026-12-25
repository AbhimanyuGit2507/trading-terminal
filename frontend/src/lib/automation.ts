import type { CondorRule, CondorTestResponse, PaperRule, SellCheck } from "@/lib/api/types";

/** Fixed before the first test was run, so the result isn't picked from many tries. */
export const DEFAULT_RULE: CondorRule = {
  days_before_expiry: 3,
  strike_distance: 1.5,
  wing_points: 200,
  min_iv_edge: 0,
  max_vix: null,
  stop_loss_x: 2,
  target_pct: null,
  lots: 1,
};

/** About a month of trading days on paper before anyone thinks about real money. */
export const PAPER_DAYS_NEEDED = 20;

export type Tone = "good" | "caution" | "bad";
export interface Verdict {
  tone: Tone;
  title: string;
  detail: string;
}

export function sellVerdict(check: SellCheck): Verdict {
  const gap = `Options expect movement of ${check.implied_vol.toFixed(1)}% a year. NIFTY has really been moving ${check.realised_vol.toFixed(1)}%.`;
  if (check.edge < 0) {
    return { tone: "bad", title: "Not worth selling now", detail: `${gap} You would be paid less than the risk.` };
  }
  if ((check.edge_percentile ?? 0) >= 50) {
    return { tone: "good", title: "Options are paying more than usual", detail: gap };
  }
  return { tone: "caution", title: "Only a small premium", detail: `${gap} The gap is smaller than on a typical day.` };
}

/** How far a test result can be trusted. It fails if any one of these checks fails. */
export function testVerdict(test: CondorTestResponse): Verdict {
  const { overall, last_year: recent, worse_fills: worse, variants } = test;
  if (overall.trades === 0) {
    return { tone: "caution", title: "No trades", detail: "The rule never traded in these dates." };
  }
  if (overall.net_pnl <= 0) {
    return { tone: "bad", title: "This rule lost money", detail: "Do not trade it." };
  }
  const recentWinners = variants.filter((v) => v.last_year_pnl > 0).length;
  const problems: string[] = [];
  if (recent.net_pnl <= 0) problems.push("it did not make money in the last 12 months");
  if (recentWinners < variants.length / 2) {
    problems.push(
      `only ${recentWinners} of ${variants.length} similar settings made money in the last 12 months, so this one may be luck`
    );
  }
  if (worse.net_pnl <= 0) problems.push("the profit disappears if the prices you get are a little worse");
  if (problems.length > 0) {
    return {
      tone: "caution",
      title: "Made money, but too fragile for real money",
      detail: `${problems.join("; ").replace(/^./, (c) => c.toUpperCase())}.`,
    };
  }
  return {
    tone: "good",
    title: "Held up in every check",
    detail: "Past results still don't promise future ones. Paper trade it next.",
  };
}

export function describeRule(rule: PaperRule["rule"]): string {
  const parts = [
    `Sell ${rule.lots} lot${rule.lots > 1 ? "s" : ""} ${rule.days_before_expiry} trading day${rule.days_before_expiry > 1 ? "s" : ""} before expiry, near the close`,
    `strikes ${rule.strike_distance}× the expected move away`,
    `hedges ${rule.wing_points} points further`,
    rule.stop_loss_x ? `exit if the loss reaches ${rule.stop_loss_x}× the premium` : "no stop loss",
  ];
  if (rule.target_pct) parts.push(`take profit at ${rule.target_pct}% of the premium`);
  if (rule.min_iv_edge != null) {
    parts.push(
      rule.min_iv_edge === 0
        ? "only when options cost more than NIFTY's recent movement"
        : `only when options are at least ${rule.min_iv_edge} points above NIFTY's recent movement`
    );
  }
  if (rule.max_vix) parts.push(`not when VIX is above ${rule.max_vix}`);
  return `${parts.join(", ")}.`;
}
