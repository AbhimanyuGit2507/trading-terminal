"use client";

import { useState } from "react";
import { CommitNumberInput } from "@/components/ui/CommitNumberInput";
import { BUTTON, errorText, FIELD, Problem, QUIET_BUTTON } from "@/components/ui/panel";
import { testRules } from "@/lib/api/client";
import type { DisciplineRules, DisciplineState, RuleReplay, TradeBookName } from "@/lib/api/types";
import { formatInr } from "@/lib/format";

const NUMBERS = [
  { key: "max_trades_per_day", label: "Most trades in a day", unit: "trades" },
  { key: "max_losses_per_day", label: "Stop after losing trades", unit: "losses" },
  { key: "stop_after_loss_inr", label: "Stop after losing", unit: "₹ in closed trades" },
  { key: "pause_after_loss_min", label: "Wait after a loss", unit: "minutes" },
  { key: "approval_over_lots", label: "Ask a second person above", unit: "lots (Live only)" },
] as const;
const TIMES = [
  { key: "no_entry_before", label: "No new trades before" },
  { key: "no_entry_after", label: "No new trades after" },
] as const;
const SWITCHES = [
  { key: "no_bigger_after_loss", label: "No bigger size straight after a loss" },
  { key: "no_uncovered_sells", label: "No option selling without cover" },
  { key: "no_expiry_day", label: "No contracts that expire today" },
  { key: "include_paper", label: "Use these rules for paper trades too" },
] as const;

export function RulesForm({
  draft,
  state,
  book,
  days,
  onChange,
  onSave,
}: {
  draft: DisciplineRules;
  state: DisciplineState;
  book: TradeBookName;
  days: number;
  onChange: (rules: DisciplineRules) => void;
  onSave: (rules: DisciplineRules) => Promise<void>;
}) {
  const [tried, setTried] = useState<RuleReplay | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (change: Partial<DisciplineRules>) => {
    setTried(null);
    onChange({ ...draft, ...change });
  };
  const run = async (step: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await step();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const saved = JSON.stringify(draft) === JSON.stringify(state.from_tomorrow ?? state.rules);

  return (
    <div className="space-y-3 text-xs">
      <label className="flex items-center gap-2 font-semibold text-slate-100">
        <input type="checkbox" checked={draft.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
        Hold me to these rules
      </label>
      <div className="grid gap-2 sm:grid-cols-2 sm:gap-x-6 lg:grid-cols-1">
        {NUMBERS.map(({ key, label, unit }) => (
          <label key={key} className="flex items-center justify-between gap-2 text-slate-300">
            <span>{label}</span>
            <span className="flex items-center gap-1.5">
              <CommitNumberInput
                label={label}
                step={1}
                placeholder="off"
                value={draft[key]}
                onCommit={(v) => set({ [key]: v === null || key === "stop_after_loss_inr" ? v : Math.round(v) })}
                className={`${FIELD} w-20 text-right font-mono`}
              />
              <span className="w-32 text-[11px] text-slate-400">{unit}</span>
            </span>
          </label>
        ))}
        {TIMES.map(({ key, label }) => (
          <label key={key} className="flex items-center justify-between gap-2 text-slate-300">
            <span>{label}</span>
            <span className="flex items-center gap-1.5">
              <input
                type="time"
                value={draft[key] ?? ""}
                onChange={(e) => set({ [key]: e.target.value || null })}
                className={`${FIELD} w-24 [color-scheme:dark]`}
              />
              <span className="w-28" />
            </span>
          </label>
        ))}
      </div>
      <div className="grid gap-1.5 sm:grid-cols-2">
        {SWITCHES.map(({ key, label }) => (
          <label key={key} className="flex items-center gap-2 text-slate-300">
            <input type="checkbox" checked={draft[key]} onChange={(e) => set({ [key]: e.target.checked })} />
            {label}
          </label>
        ))}
      </div>
      <p className="text-[11px] leading-relaxed text-slate-400">
        You can always exit, and always buy cover for something you sold. A stricter rule starts now. A looser one starts
        tomorrow. Rules stop orders sent from this app; trades made in the Dhan app count, but can&apos;t be stopped.
      </p>
      {state.from_tomorrow && (
        <p className="rounded-lg border border-amber-500/40 bg-amber-950/40 px-3 py-2 text-amber-200">
          Part of your last change is looser, so it starts on {state.starts_on}. Until then the stricter rules stay on.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={busy || saved}
          onClick={() => void run(() => onSave(draft))}
          className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}
        >
          {saved ? "Saved" : "Save rules"}
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => void run(async () => setTried(await testRules(draft, book, days)))}
          className={QUIET_BUTTON}
        >
          Try on my past trades
        </button>
      </div>
      <Problem text={error} />
      {tried && (
        <p className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 leading-relaxed text-slate-200">
          {tried.trades === 0
            ? "There are no closed trades in this period to try the rules on."
            : tried.blocked === 0
              ? `These rules would not have stopped any of your ${tried.trades} trades.`
              : `These rules would have stopped ${tried.blocked} of ${tried.trades} trades, ${tried.blocked_won} of them winners. You ended at ${formatInr(tried.net_as_traded)}; with the rules it would have been ${formatInr(tried.net_with_rules)}.${tried.enough ? "" : " That is too few stopped trades to prove much."}`}
        </p>
      )}
    </div>
  );
}
