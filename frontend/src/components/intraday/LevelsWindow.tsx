"use client";

import { useRef, useState } from "react";
import { BUTTON, Choice, FIELD, NumberBox, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { Window } from "@/components/ui/Window";
import { removeIntradayLevel, saveIntradayLevel } from "@/lib/api/client";
import type { IntradayLevel } from "@/lib/api/types";
import { type Draft, type LevelButton, type LevelRequest, type LevelSlot, buttonName, draftOf, draftProblem, isWaiting, levelIn, realText, sameDraft, slotsOf } from "@/lib/intradayLevels";
import { showPrice } from "@/lib/prices";
import { useIntradayStore } from "@/stores/intradayStore";

const LABEL = "text-[11px] font-semibold text-slate-400";

function trailNote(s: LevelSlot, trail: number | null, symbol: string): string {
  const x = trail ? (s.rupees ? `₹${trail}` : `${trail} points`) : s.rupees ? "this many rupees" : "this many points";
  if (s.kind === "ENTRY") return `Each time ${symbol} moves ${x} away from the level, the level follows by as much.`;
  if (s.kind === "TARGET") return `At the target the trade stays open, and closes once ${x} are given back from the best.`;
  if (s.rupees) return `Each time the profit grows by ${x}, the stop loss moves up by as much.`;
  return `Each time ${symbol} ${s.above ? "falls" : "rises"} ${x}, the level ${s.above ? "falls" : "rises"} by as much. It never goes back.`;
}

/** The levels of one button: where to enter, take the profit and get out. */
export function LevelsWindow({ button, symbol, spot, mode, setup, levels, about, onClose }: {
  button: LevelButton;
  symbol: string;
  spot: number;
  mode: "PAPER_LIVE" | "DHAN_LIVE";
  /** How an entry chooses its options: what is ticked on the page now. */
  setup: Pick<LevelRequest, "expiry" | "boost" | "match_premium" | "atm_basis" | "account_ids">;
  levels: IntradayLevel[];
  /** What this button would trade now. */
  about: string | null;
  onClose: () => void;
}) {
  const slots = slotsOf(button);
  const real = mode === "DHAN_LIVE";
  const current = (s: LevelSlot) => levelIn(levels, button, s, mode, symbol);
  // What was there when the window opened: a trailed level may move meanwhile.
  const [before] = useState(() => Object.fromEntries(slots.map((s) => [s.key, draftOf(current(s), s)])) as Record<string, Draft>);
  const [drafts, setDrafts] = useState(before);
  const [agreed, setAgreed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // Sent again after a lost answer, a level must stay the same level.
  const ids = useRef(new Map<string, string>());
  const { load, took } = useIntradayStore();

  const change = (key: string, part: Partial<Draft>) => {
    setAgreed(null);
    setProblem(null);
    setDrafts((d) => ({ ...d, [key]: { ...d[key]!, ...part } }));
  };
  const changed = slots.map((s) => ({ slot: s, draft: drafts[s.key]! })).filter(({ slot: s, draft }) => !sameDraft(draft, before[s.key]!));
  const question = real ? realText(button, symbol, changed) : null;

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    const wrong = draftProblem(button, drafts, spot);
    if (wrong) return setProblem(wrong);
    if (question && agreed !== question) return setAgreed(question);
    setBusy(true);
    setProblem(null);
    try {
      for (const { slot: s, draft } of changed) {
        const old = current(s);
        if (draft.level === null) {
          if (old && isWaiting(old)) took(await removeIntradayLevel(old.id));
          continue;
        }
        const entry = s.kind === "ENTRY";
        const req: LevelRequest = {
          trading_mode: mode,
          button,
          kind: s.kind,
          symbol: s.rupees ? null : symbol,
          above: s.above,
          level: draft.level,
          trail: draft.trail,
          trades: draft.trades,
          ...(entry ? { ...setup, confirmed: real && draft.trades } : {}),
        };
        const same = JSON.stringify(req);
        if (!ids.current.has(same)) ids.current.set(same, crypto.randomUUID());
        took(await saveIntradayLevel({ ...req, id: ids.current.get(same)! }));
      }
      onClose();
    } catch (err) {
      setProblem(errorText(err));
      setAgreed(null);
      void load();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Window title={`Levels: ${buttonName(button)}`} onClose={onClose}>
      <form onSubmit={(e) => void save(e)} className="flex min-h-0 flex-col" aria-label={`Levels of ${buttonName(button)}`}>
        <div className="overflow-y-auto px-4">
          <p className="flex flex-wrap items-baseline justify-between gap-2 border-b border-slate-800 py-3 text-xs text-slate-300">
            <span>
              <b className="text-slate-100">{symbol}</b> now{" "}
              <b className="font-mono text-sm tabular-nums text-slate-100">{showPrice(spot)}</b>
            </span>
            <span className={`rounded px-2 py-0.5 text-[11px] font-bold text-white ${real ? "bg-rose-600" : "bg-blue-600"}`}>{real ? "Real money" : "Paper"}</span>
          </p>
          <ul className="divide-y divide-slate-800">
            {slots.map((s) => {
              const d = drafts[s.key]!;
              const unit = s.rupees ? "₹" : "";
              const name = s.rupees ? `${s.label}, ₹` : s.label;
              return (
                <li key={s.key} className="py-3">
                  <div className="flex flex-wrap items-end gap-3">
                    <label className="text-xs font-bold text-slate-100">
                      {name}
                      <NumberBox
                        min={0.05}
                        step="any"
                        placeholder="None"
                        inputMode="decimal"
                        aria-label={name}
                        value={d.level}
                        disabled={busy}
                        onChange={(level) => change(s.key, { level })}
                        className={`${FIELD} mt-1 block w-32 py-2 text-sm`}
                      />
                    </label>
                    <label className={LABEL}>
                      Trail by{unit ? `, ${unit}` : ", points"}
                      <NumberBox
                        min={0.05}
                        step="any"
                        placeholder="Off"
                        inputMode="decimal"
                        aria-label={`Trail by, ${s.label}`}
                        value={d.trail}
                        disabled={busy || d.level === null}
                        onChange={(trail) => change(s.key, { trail })}
                        className={`${FIELD} mt-1 block w-24 py-2 text-sm`}
                      />
                    </label>
                    <Choice
                      label={`What to do, ${s.label}`}
                      value={d.trades ? "trade" : "tell"}
                      onChange={(v) => change(s.key, { trades: v === "trade" })}
                      options={[
                        { value: "tell", label: "Alert only" },
                        { value: "trade", label: s.kind === "ENTRY" ? "Trade at once" : "Close at once" },
                      ]}
                    />
                  </div>
                  {d.level !== null && d.trail !== null && <p className="mt-1.5 text-[11px] text-slate-400">{trailNote(s, d.trail, symbol)}</p>}
                </li>
              );
            })}
          </ul>
          <div className="space-y-1.5 border-t border-slate-800 py-3 text-[11px] leading-relaxed text-slate-400">
            {button === "ALL" ? (
              <p>
                The two {symbol} levels close every {symbol} trade of this page. The overall amounts count all open trades together, before charges, and
                close all of them.
              </p>
            ) : (
              <>
                {about && <p>{`“Enter” trades what ${button} would trade at that moment. Now: ${about}.`}</p>}
                <p>An entry works once, and only if the price crosses it while the app is watching. If the market opens beyond it, you get an alert instead.</p>
                <p>Target and stop loss close only what {button} opened. They can be set before the trade, and wait for it.</p>
              </>
            )}
            <p>Levels work for one trading day, also with this page closed.</p>
            {real && <p>After a restart of its server the app is on Paper. Then no real trade opens at a level until you switch to Live again. Closing still works.</p>}
          </div>
        </div>
        <div className="border-t border-slate-800 px-4 py-3">
          {question && agreed === question && (
            <p role="alert" className="mb-2 rounded-lg border border-rose-500/50 bg-rose-950/40 p-2.5 text-xs text-slate-100">
              <b>Real money.</b> {question} Press the button again if you want that.
            </p>
          )}
          <Problem text={problem} />
          <div className="mt-1 flex gap-2">
            <button type="submit" disabled={busy || changed.length === 0} className={`${BUTTON} ${question && agreed === question ? "bg-rose-600 hover:bg-rose-500" : "bg-blue-600 hover:bg-blue-500"}`}>
              {busy ? "Saving…" : question && agreed === question ? "Yes, save" : "Save levels"}
            </button>
            <button type="button" onClick={onClose} className={QUIET_BUTTON}>
              Cancel
            </button>
          </div>
        </div>
      </form>
    </Window>
  );
}
