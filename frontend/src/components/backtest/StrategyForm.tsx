"use client";

import { Play, Plus, Trash2 } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { SymbolSelect } from "@/components/stocks/SymbolSelect";
import { DatePicker } from "@/components/ui/DatePicker";
import { BUTTON, CARD, Choice, FIELD, NumberBox, Problem, QUIET_BUTTON, TH } from "@/components/ui/panel";
import type { BacktestLegRule, BacktestRunRequest, BreakoutRule } from "@/lib/api/types";
import {
  applyReady,
  DEFAULT_BREAKOUT,
  describeStrategy,
  hiddenSettings,
  newLeg,
  READY_STRATEGIES,
  requestProblem,
  strikeText,
} from "@/lib/strategies";
import { getIstDateStr } from "@/lib/format";
import { useLabStore } from "@/stores/labStore";

const INPUT = `${FIELD} w-full min-w-0`;
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"];
const ENTRY_KINDS = [
  { value: "TIME", label: "At a set time" },
  { value: "INDEX", label: "Price breakout" },
  { value: "PREMIUM", label: "Premium breakout" },
] as const;

function Labelled({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block min-w-0">
      <span className="mb-1 block text-[11px] font-medium text-slate-300">{label}</span>
      {children}
      {hint && <span className="mt-0.5 block text-[11px] leading-snug text-slate-400">{hint}</span>}
    </label>
  );
}

function Check({ label, hint, checked, onChange }: { label: string; hint: string; checked: boolean; onChange: (on: boolean) => void }) {
  return (
    <label className="flex cursor-pointer items-start gap-2 text-xs text-slate-200">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="mt-0.5 accent-blue-500" />
      <span>
        {label}
        <span className="block text-[11px] leading-snug text-slate-400">{hint}</span>
      </span>
    </label>
  );
}

const VIEWS = [
  { value: "ALL", label: "All settings" },
  { value: "SIMPLE", label: "Simple view" },
] as const;
type View = (typeof VIEWS)[number]["value"];
const VIEW_KEY = "tradefastly_backtest_view";

function savedView(): View {
  try {
    return window.localStorage.getItem(VIEW_KEY) === "SIMPLE" ? "SIMPLE" : "ALL";
  } catch {
    return "ALL";
  }
}

export function StrategyForm({ stored, running, error, onTest }: { stored: string; running: boolean; error: string | null; onTest: () => void }) {
  const request = useLabStore((s) => s.request);
  const patch = useLabStore((s) => s.patch);
  const setDates = useLabStore((s) => s.setDates);
  const open = useLabStore((s) => s.open);
  const [view, setView] = useState<View>(savedView);
  const more = view === "ALL";
  const { breakout } = request;
  const problem = requestProblem(request);
  const hidden = hiddenSettings(request);

  const setBreakout = (change: Partial<BreakoutRule>) => breakout && patch({ breakout: { ...breakout, ...change } });
  const setLeg = (idx: number, change: Partial<BacktestLegRule>) =>
    patch({ legs: request.legs.map((l, i) => (i === idx ? { ...l, ...change } : l)) });
  const chooseEntry = (kind: "TIME" | "INDEX" | "PREMIUM") => {
    if (kind === "TIME") return patch({ breakout: null, legs: request.legs.map((l) => ({ ...l, when: "BOTH" })) });
    const next = { ...(breakout ?? DEFAULT_BREAKOUT), watch: kind };
    // These two only mean something when the price of the index or share decides.
    if (kind === "PREMIUM") Object.assign(next, { target_x: null, max_trades: 1 });
    patch({ breakout: next, legs: kind === "PREMIUM" ? request.legs.map((l) => ({ ...l, when: "BOTH" as const })) : request.legs });
  };

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (!problem) onTest();
      }}
      className={`${CARD} space-y-4`}
    >
      <div>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h1 className="text-sm font-bold text-slate-100">Options Backtester</h1>
            <p className="mt-0.5 text-xs text-slate-400">Start from a ready strategy or set your own rules.</p>
          </div>
          <Choice
            label="Settings shown"
            options={VIEWS}
            value={view}
            onChange={(next) => {
              setView(next);
              try {
                window.localStorage.setItem(VIEW_KEY, next);
              } catch {
                // It still switches, it just isn't remembered.
              }
            }}
          />
        </div>
        <div className="mt-2 flex gap-2 overflow-x-auto pb-1 sm:grid sm:grid-cols-2 sm:overflow-visible sm:pb-0 lg:grid-cols-4">
          {READY_STRATEGIES.map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => open(r.name, applyReady(r, request))}
              className="flex w-60 shrink-0 flex-col items-start rounded-lg border border-slate-800 bg-slate-900/60 p-2.5 text-left sm:w-auto hover:border-blue-500/60"
            >
              <span className="block text-xs font-bold text-slate-100">{r.name}</span>
              <span className="mt-0.5 block text-[11px] leading-snug text-slate-300">{r.idea}</span>
              <span className="mt-1 block text-[11px] leading-snug text-slate-400">{r.risk}</span>
            </button>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 border-t border-slate-800 pt-3 sm:grid-cols-3 lg:grid-cols-5 xl:grid-cols-6">
        <Labelled label="Index or stock">
          <SymbolSelect value={request.symbol} onChange={(symbol) => patch({ symbol })} className={INPUT} />
        </Labelled>
        <Labelled label="From">
          <DatePicker label="From" value={request.from_date} max={getIstDateStr()} onChange={(day) => setDates(day, request.to_date, true)} className={INPUT} />
        </Labelled>
        <Labelled label="To">
          <DatePicker label="To" value={request.to_date} max={getIstDateStr()} onChange={(day) => setDates(request.from_date, day, true)} className={INPUT} />
        </Labelled>
        <Labelled label="Overall SL ₹">
          <NumberBox min={1} placeholder="Off" value={request.overall_sl_inr} onChange={(v) => patch({ overall_sl_inr: v || null })} className={INPUT} />
        </Labelled>
        <Labelled label="Overall target ₹">
          <NumberBox min={1} placeholder="Off" value={request.overall_target_inr} onChange={(v) => patch({ overall_target_inr: v || null })} className={INPUT} />
        </Labelled>
        <p className="col-span-full text-[11px] text-slate-400">Prices stored here: {stored}</p>
      </div>

      <div className="space-y-3 border-t border-slate-800 pt-3">
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-xs font-bold text-slate-100">When to enter</span>
          <Choice label="When to enter" options={ENTRY_KINDS} value={breakout?.watch ?? "TIME"} onChange={chooseEntry} />
        </div>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5 xl:grid-cols-6">
          <Labelled label={breakout ? "Start watching" : "Enter at"}>
            <input type="time" value={request.entry_time} onChange={(e) => patch({ entry_time: e.target.value })} className={INPUT} />
          </Labelled>
          {breakout && (
            <>
              <Labelled label="Range ends">
                <input type="time" value={breakout.range_until} onChange={(e) => setBreakout({ range_until: e.target.value })} className={INPUT} />
              </Labelled>
              <Labelled label="No entry after">
                <input type="time" value={breakout.last_entry} onChange={(e) => setBreakout({ last_entry: e.target.value })} className={INPUT} />
              </Labelled>
            </>
          )}
          <Labelled label="Exit at">
            <input type="time" value={request.exit_time} onChange={(e) => patch({ exit_time: e.target.value })} className={INPUT} />
          </Labelled>
          {breakout && (
            <>
              <Labelled label="Exit if it comes back to">
                <select value={breakout.stop_at} onChange={(e) => setBreakout({ stop_at: e.target.value as BreakoutRule["stop_at"] })} className={INPUT}>
                  <option value="OTHER_SIDE">The other side of the range</option>
                  <option value="MIDDLE">The middle of the range</option>
                  <option value="NONE">No, keep the trade</option>
                </select>
              </Labelled>
              <Labelled label="Extra distance %" hint="0 enters on any new high or low">
                <NumberBox min={0} max={20} step={0.01} value={breakout.buffer_pct} onChange={(v) => setBreakout({ buffer_pct: Math.max(0, v ?? 0) })} className={INPUT} />
              </Labelled>
            </>
          )}
          {breakout?.watch === "INDEX" && (
            <>
              <Labelled label="Target, × range height">
                <NumberBox min={0.1} max={20} step={0.1} placeholder="Off" value={breakout.target_x} onChange={(v) => setBreakout({ target_x: v || null })} className={INPUT} />
              </Labelled>
              <Labelled label="Trades a day, at most">
                <select value={breakout.max_trades} onChange={(e) => setBreakout({ max_trades: Number(e.target.value) })} className={INPUT}>
                  {[1, 2, 3, 4, 5].map((n) => (
                    <option key={n}>{n}</option>
                  ))}
                </select>
              </Labelled>
            </>
          )}
        </div>
      </div>

      <Legs request={request} more={more} setLeg={setLeg} patch={patch} />

      {more && (
        <div className="border-t border-slate-800 pt-3">
          <h2 className="text-xs font-bold text-slate-100">Expiry, filters and costs</h2>
          <MoreSettings request={request} patch={patch} />
        </div>
      )}
      {!more && hidden > 0 && (
        <p className="border-t border-slate-800 pt-3 text-xs text-amber-200">
          {hidden} {hidden === 1 ? "setting" : "settings"} not shown here {hidden === 1 ? "is" : "are"} in use. Choose All settings to see {hidden === 1 ? "it" : "them"}.
        </p>
      )}

      <div className="flex flex-wrap items-end justify-between gap-3 border-t border-slate-800 pt-3">
        <div className="min-w-0 flex-1 basis-80">
          <h2 className="text-[11px] font-medium text-slate-400">What this does each day</h2>
          <p className="mt-0.5 text-xs leading-relaxed text-slate-200">{describeStrategy(request).join(" ")}</p>
          <Problem text={problem ?? error} />
        </div>
        <button type="submit" disabled={running || problem !== null} className={`${BUTTON} w-full bg-blue-600 hover:bg-blue-500 sm:w-auto sm:px-6`}>
          <Play className="h-3.5 w-3.5" />
          {running ? <RunningFor /> : "Start backtest"}
        </button>
        {running && (
          <p className="basis-full text-right text-xs text-slate-400">A few months take seconds, several years a minute or more.</p>
        )}
      </div>
    </form>
  );
}

/** Counts the seconds, so that a long test does not look stuck. */
function RunningFor() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  return <span className="tabular-nums">Running backtest… {seconds} s</span>;
}

/** A table cell on wide screens; on a phone the fields wrap, each with its own label. */
function Cell({ label, children }: { label: string; children: ReactNode }) {
  return (
    <td className="px-1 py-1 sm:px-2">
      <span className="mb-0.5 block text-[11px] text-slate-400 sm:hidden">{label}</span>
      {children}
    </td>
  );
}

function Legs({
  request,
  more,
  setLeg,
  patch,
}: {
  request: BacktestRunRequest;
  more: boolean;
  setLeg: (idx: number, change: Partial<BacktestLegRule>) => void;
  patch: (change: Partial<BacktestRunRequest>) => void;
}) {
  const sides = request.breakout?.watch === "INDEX";
  const num = `${FIELD} w-20`;
  return (
    <div className="border-t border-slate-800 pt-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-xs font-bold text-slate-100">Legs</h2>
        <button type="button" onClick={() => patch({ legs: [...request.legs, newLeg("CE", "SELL")] })} className={QUIET_BUTTON}>
          <Plus className="h-3.5 w-3.5" />
          Add leg
        </button>
      </div>
      <div className="mt-2 overflow-x-auto">
        <table className="block w-full whitespace-nowrap text-xs sm:table">
          <thead className="hidden text-left text-[11px] text-slate-400 sm:table-header-group">
            <tr>
              {sides && <th className={TH}>If the price breaks</th>}
              <th className={TH}>Side</th>
              <th className={TH}>Type</th>
              <th className={TH}>Lots</th>
              <th className={TH}>Strike</th>
              <th className={TH}>SL %</th>
              <th className={TH}>Target %</th>
              {more && (
                <>
                  <th className={TH}>Trail SL %</th>
                  <th className={TH} title="Enter only after the premium has moved this much. 10 = up 10%, -10 = down 10%.">
                    Wait &amp; trade %
                  </th>
                  <th className={TH}>Re-entry after SL</th>
                </>
              )}
              <th />
            </tr>
          </thead>
          <tbody className="block sm:table-row-group">
            {request.legs.map((leg, idx) => (
              <tr key={idx} className="flex flex-wrap items-start gap-x-2 border-b border-slate-800 py-2 align-top last:border-0 sm:table-row sm:border-0">
                {sides && (
                  <Cell label="If the price breaks">
                    <select aria-label="If the price breaks" value={leg.when} onChange={(e) => setLeg(idx, { when: e.target.value as BacktestLegRule["when"] })} className={FIELD}>
                      <option value="UP">Above</option>
                      <option value="DOWN">Below</option>
                      <option value="BOTH">Either way</option>
                    </select>
                  </Cell>
                )}
                <Cell label="Side">
                  <select aria-label="Side" value={leg.side} onChange={(e) => setLeg(idx, { side: e.target.value as "BUY" | "SELL" })} className={FIELD}>
                    <option value="SELL">Sell</option>
                    <option value="BUY">Buy</option>
                  </select>
                </Cell>
                <Cell label="Type">
                  <select aria-label="Type" value={leg.option_type} onChange={(e) => setLeg(idx, { option_type: e.target.value as "CE" | "PE" })} className={FIELD}>
                    <option>CE</option>
                    <option>PE</option>
                  </select>
                </Cell>
                <Cell label="Lots">
                  <NumberBox aria-label="Lots" min={1} max={500} step={1} required value={leg.lots} onChange={(v) => v && setLeg(idx, { lots: Math.max(1, Math.trunc(v)) })} className={`${FIELD} w-16`} />
                </Cell>
                <Cell label="Strike">
                  <div className="flex gap-1">
                    <select
                      aria-label="How to choose the strike"
                      value={leg.strike_selection}
                      onChange={(e) => {
                        const how = e.target.value as BacktestLegRule["strike_selection"];
                        const start = { ATM_OFFSET: 0, PREMIUM: 50, DELTA: 0.3, STRADDLE_WIDTH: 1 }[how];
                        setLeg(idx, { strike_selection: how, target_value: start });
                      }}
                      className={FIELD}
                    >
                      <option value="ATM_OFFSET">ATM ± strikes</option>
                      <option value="PREMIUM">Closest premium ₹</option>
                      <option value="DELTA">Closest delta</option>
                      <option value="STRADDLE_WIDTH">Straddle width</option>
                    </select>
                    {leg.strike_selection === "ATM_OFFSET" ? (
                      <NumberBox aria-label="Strikes above or below ATM" step={1} value={leg.strike_offset} onChange={(v) => setLeg(idx, { strike_offset: Math.trunc(v ?? 0) })} className={`${FIELD} w-16`} />
                    ) : (
                      <NumberBox
                        aria-label="Value"
                        min={0}
                        step={leg.strike_selection === "PREMIUM" ? 5 : 0.05}
                        value={leg.target_value}
                        onChange={(v) => setLeg(idx, { target_value: Math.max(0, v ?? 0) })}
                        className={num}
                      />
                    )}
                  </div>
                  <span className="text-[11px] text-slate-400">{strikeText(leg)}</span>
                </Cell>
                <Cell label="SL %">
                  <NumberBox aria-label="SL %" min={1} max={500} placeholder="None" value={leg.stop_loss_pct} onChange={(v) => setLeg(idx, { stop_loss_pct: v || null })} className={num} />
                </Cell>
                <Cell label="Target %">
                  <NumberBox aria-label="Target %" min={1} max={500} placeholder="None" value={leg.target_pct} onChange={(v) => setLeg(idx, { target_pct: v || null })} className={num} />
                </Cell>
                {more && (
                  <>
                    <Cell label="Trail SL %">
                      <NumberBox aria-label="Trail SL %" min={1} max={500} placeholder="None" value={leg.trail_sl_pct} onChange={(v) => setLeg(idx, { trail_sl_pct: v || null })} className={num} />
                    </Cell>
                    <Cell label="Wait & trade %">
                      <NumberBox
                        aria-label="Wait & trade %"
                        min={-90}
                        max={500}
                        placeholder="None"
                        disabled={request.breakout != null}
                        title={request.breakout ? "Not used with a breakout entry" : undefined}
                        value={leg.wait_trade_pct}
                        onChange={(v) => setLeg(idx, { wait_trade_pct: v || null })}
                        className={num}
                      />
                    </Cell>
                    <Cell label="Re-entry after SL">
                      <div className="flex gap-1">
                        <select
                          aria-label="Re-entry after SL"
                          value={leg.reentry}
                          disabled={!leg.stop_loss_pct && !leg.trail_sl_pct}
                          onChange={(e) => setLeg(idx, { reentry: e.target.value as BacktestLegRule["reentry"] })}
                          className={FIELD}
                        >
                          <option value="NONE">None</option>
                          <option value="COST">At cost</option>
                          <option value="ASAP">ASAP, new strike</option>
                        </select>
                        {leg.reentry !== "NONE" && (
                          <NumberBox aria-label="Maximum re-entries" min={1} max={10} value={leg.max_reentries} onChange={(v) => setLeg(idx, { max_reentries: Math.min(10, Math.max(1, Math.trunc(v ?? 1))) })} className={`${FIELD} w-14`} />
                        )}
                      </div>
                    </Cell>
                  </>
                )}
                <td className="ml-auto self-end px-1 py-1 text-right sm:px-2">
                  <button
                    type="button"
                    aria-label="Remove this leg"
                    disabled={request.legs.length <= 1}
                    onClick={() => patch({ legs: request.legs.filter((_, i) => i !== idx) })}
                    className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-rose-400 disabled:opacity-30"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

const parseDays = (text: string) =>
  text.split(",").map((v) => v.trim()).filter((v) => /^\d+$/.test(v)).map(Number);

function MoreSettings({ request, patch }: { request: BacktestRunRequest; patch: (change: Partial<BacktestRunRequest>) => void }) {
  const [dte, setDte] = useState("");
  if (parseDays(dte).join() !== (request.days_to_expiry ?? []).join()) setDte((request.days_to_expiry ?? []).join(", "));
  const toggleDay = (day: number) =>
    patch({
      weekdays: request.weekdays.includes(day) ? request.weekdays.filter((d) => d !== day) : [...request.weekdays, day].sort((a, b) => a - b),
    });
  return (
    <div className="mt-3 space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5 xl:grid-cols-6">
        <Labelled label="Strategy type">
          <select value={request.strategy_type} onChange={(e) => patch({ strategy_type: e.target.value as BacktestRunRequest["strategy_type"] })} className={INPUT}>
            <option value="intraday">Intraday</option>
            <option value="btst">BTST</option>
            <option value="positional">Positional</option>
          </select>
        </Labelled>
        <Labelled label="Expiry">
          <select value={request.expiry_rule} onChange={(e) => patch({ expiry_rule: e.target.value as BacktestRunRequest["expiry_rule"] })} className={INPUT}>
            <option value="CURRENT">Nearest</option>
            <option value="NEXT">The one after</option>
            <option value="MONTHLY">Monthly</option>
          </select>
        </Labelled>
        <Labelled label="Days to expiry" hint="0 is expiry day">
          <input
            type="text"
            placeholder="Any, or 0, 1, 2"
            value={dte}
            onChange={(e) => {
              setDte(e.target.value);
              const days = parseDays(e.target.value);
              patch({ days_to_expiry: days.length > 0 ? days : null });
            }}
            className={INPUT}
          />
        </Labelled>
        <Labelled label="Slippage %" hint="On every entry and exit">
          <NumberBox min={0} max={10} step={0.1} value={request.slippage_pct} onChange={(v) => patch({ slippage_pct: Math.max(0, v ?? 0) })} className={INPUT} />
        </Labelled>
        <Labelled label="Lock profit once it reaches ₹">
          <NumberBox min={1} placeholder="Off" value={request.lock_profit_trigger_inr} onChange={(v) => patch({ lock_profit_trigger_inr: v || null })} className={INPUT} />
        </Labelled>
        {request.lock_profit_trigger_inr && (
          <>
            <Labelled label="Then keep at least ₹">
              <NumberBox min={0} value={request.lock_profit_floor_inr} onChange={(v) => patch({ lock_profit_floor_inr: Math.max(0, v ?? 0) })} className={INPUT} />
            </Labelled>
            <Labelled label="For every further ₹">
              <NumberBox min={1} placeholder="Off" value={request.lock_profit_step_inr} onChange={(v) => patch({ lock_profit_step_inr: v || null })} className={INPUT} />
            </Labelled>
            <Labelled label="Keep this much more ₹">
              <NumberBox min={0} value={request.lock_profit_raise_inr} onChange={(v) => patch({ lock_profit_raise_inr: Math.max(0, v ?? 0) })} className={INPUT} />
            </Labelled>
          </>
        )}
        <Labelled label="Lowest India VIX" hint="At the close the day before">
          <NumberBox min={0} step={0.1} placeholder="Any" value={request.vix_min} onChange={(v) => patch({ vix_min: v })} className={INPUT} />
        </Labelled>
        <Labelled label="Highest India VIX" hint="Needs the NSE prices under Automation">
          <NumberBox min={0.1} step={0.1} placeholder="Any" value={request.vix_max} onChange={(v) => patch({ vix_max: v || null })} className={INPUT} />
        </Labelled>
        <Labelled label="Smallest opening gap %">
          <NumberBox min={0} step={0.1} placeholder="Any" value={request.gap_min_pct} onChange={(v) => patch({ gap_min_pct: v })} className={INPUT} />
        </Labelled>
        <Labelled label="Largest opening gap %">
          <NumberBox min={0} step={0.1} placeholder="Any" value={request.gap_max_pct} onChange={(v) => patch({ gap_max_pct: v })} className={INPUT} />
        </Labelled>
      </div>
      <div role="group" aria-label="Weekdays" className="flex flex-wrap items-center gap-1.5">
        <span className="text-[11px] font-medium text-slate-300">Weekdays</span>
        {WEEKDAYS.map((label, day) => (
          <button
            key={label}
            type="button"
            aria-pressed={request.weekdays.includes(day)}
            onClick={() => toggleDay(day)}
            className={`rounded px-2.5 py-1 text-[11px] font-medium ${
              request.weekdays.includes(day) ? "bg-blue-600 text-white" : "border border-slate-700 bg-slate-900 text-slate-400"
            }`}
          >
            {label}
          </button>
        ))}
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <Check label="Expiry days only" hint="Trade only on the day the option expires" checked={request.expiry_only} onChange={(on) => patch({ expiry_only: on })} />
        <Check label="Move SL to cost" hint="When one leg is stopped, the others can no longer lose" checked={request.move_sl_to_cost} onChange={(on) => patch({ move_sl_to_cost: on })} />
        <Check label="Include charges" hint="Brokerage, taxes and exchange fees" checked={request.include_charges} onChange={(on) => patch({ include_charges: on })} />
      </div>
    </div>
  );
}
