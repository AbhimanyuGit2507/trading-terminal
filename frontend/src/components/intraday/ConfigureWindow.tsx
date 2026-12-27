"use client";

import { Plus, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { BUTTON, Choice, FIELD, NumberBox, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { Window } from "@/components/ui/Window";
import { listStrategies, saveIntradayButtons } from "@/lib/api/client";
import type { IntradayButtons, IntradayPlan, IntradayPlanLeg, StrategyResponse } from "@/lib/api/types";
import { type Chain, READY_PLANS, chooseLegs, offsetText, planFromStrategy } from "@/lib/intradayPlan";
import { useIntradayStore } from "@/stores/intradayStore";
import { useMarketStore } from "@/stores/marketStore";

const LABEL = "text-[11px] font-semibold text-slate-400";
const MOST_LEGS = 8;

function LegRow({ leg, chain, onChange, onRemove }: {
  leg: IntradayPlanLeg;
  chain: Chain;
  onChange: (leg: IntradayPlanLeg) => void;
  onRemove: (() => void) | null;
}) {
  const now = chooseLegs([leg], chain, { boost: 1, matchPremium: false }).legs[0];
  const name = `leg ${leg.id}`;
  return (
    <li className="flex flex-wrap items-end gap-x-3 gap-y-2 py-3">
      <Choice label={`Buy or sell, ${name}`} value={leg.side} onChange={(side) => onChange({ ...leg, side })} options={[{ value: "BUY", label: "Buy" }, { value: "SELL", label: "Sell" }]} />
      <Choice label={`Call or put, ${name}`} value={leg.kind} onChange={(kind) => onChange({ ...leg, kind })} options={[{ value: "CE", label: "CE" }, { value: "PE", label: "PE" }]} />
      <div>
        <div className={LABEL}>Strike{now ? ` (now ${now.strike}${now.price ? `, ₹${now.price.toFixed(2)}` : ""})` : ""}</div>
        <div className="mt-1 flex items-center gap-1">
          <button type="button" aria-label={`One strike lower, ${name}`} className={QUIET_BUTTON} disabled={leg.offset <= -60} onClick={() => onChange({ ...leg, offset: leg.offset - 1 })}>
            −
          </button>
          <span className="w-16 text-center font-mono text-xs font-bold tabular-nums">{offsetText(leg.offset)}</span>
          <button type="button" aria-label={`One strike higher, ${name}`} className={QUIET_BUTTON} disabled={leg.offset >= 60} onClick={() => onChange({ ...leg, offset: leg.offset + 1 })}>
            +
          </button>
        </div>
      </div>
      <label className={LABEL}>
        Lots
        <NumberBox required min={1} max={500} step={1} value={leg.lots} onChange={(v) => onChange({ ...leg, lots: v ?? 0 })} className={`${FIELD} mt-1 block w-16 py-2`} aria-label={`Lots, ${name}`} />
      </label>
      <label className={LABEL}>
        Premium, ₹
        <NumberBox min={0.05} step="any" placeholder="None" value={leg.premium} onChange={(premium) => onChange({ ...leg, premium })} className={`${FIELD} mt-1 block w-20 py-2`} aria-label={`Premium to match, ${name}`} />
      </label>
      <div className="flex min-h-9 items-center gap-3 text-xs font-bold">
        <label className="flex cursor-pointer items-center gap-1.5 text-emerald-400">
          <input type="checkbox" className="h-4 w-4 accent-emerald-500" checked={leg.up} onChange={(e) => onChange({ ...leg, up: e.target.checked })} aria-label={`UP trades ${name}`} />
          UP
        </label>
        <label className="flex cursor-pointer items-center gap-1.5 text-rose-400">
          <input type="checkbox" className="h-4 w-4 accent-rose-500" checked={leg.down} onChange={(e) => onChange({ ...leg, down: e.target.checked })} aria-label={`DOWN trades ${name}`} />
          DOWN
        </label>
      </div>
      {onRemove && (
        <button type="button" aria-label={`Remove ${name}`} onClick={onRemove} className={`${QUIET_BUTTON} ml-auto`}>
          <Trash2 className="h-3.5 w-3.5" />
        </button>
      )}
    </li>
  );
}

/** Which strategy the big buttons trade, and which of its legs belong to UP and DOWN. */
export function ConfigureWindow({ buttons, chain, onClose }: { buttons: IntradayButtons; chain: Chain; onClose: () => void }) {
  const saved = useIntradayStore((s) => s.saved);
  const instruments = useMarketStore((s) => s.instruments);
  const [draft, setDraft] = useState(buttons);
  const [strategies, setStrategies] = useState<StrategyResponse[] | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let gone = false;
    listStrategies().then(
      (all) => !gone && setStrategies(all),
      (err) => !gone && setProblem(`Your saved strategies could not be loaded: ${errorText(err)}`)
    );
    return () => {
      gone = true;
    };
  }, []);

  const plan = draft.plans.find((p) => p.id === draft.active) ?? null;
  const ready = READY_PLANS.find((p) => p.id === draft.active);
  const origin = strategies?.find((s) => s.id === draft.active);
  const known = new Set([...READY_PLANS.map((p) => p.id), ...(strategies ?? []).map((s) => s.id)]);
  const orphans = draft.plans.filter((p) => !known.has(p.id)); // its strategy was deleted in the Builder

  const use = (next: IntradayPlan) =>
    setDraft((d) => ({ ...d, active: next.id, plans: [...d.plans.filter((p) => p.id !== next.id), next] }));
  const read = (strategy: StrategyResponse) => {
    const step = instruments.find((i) => i.symbol === strategy.symbol)?.strike_step ?? 0;
    const made = planFromStrategy(strategy, step);
    setNote(made.plan || !made.note ? made.note : `"${strategy.name}" can't be used here. ${made.note}`);
    if (made.plan) use(made.plan);
  };
  const pick = (id: string) => {
    setNote(null);
    const have = draft.plans.find((p) => p.id === id);
    if (have) return use(have);
    const template = READY_PLANS.find((p) => p.id === id);
    if (template) return use({ id: template.id, name: template.name, legs: template.legs });
    const strategy = strategies?.find((s) => s.id === id);
    if (strategy) read(strategy);
  };
  const setLegs = (legs: IntradayPlanLeg[]) => plan && use({ ...plan, legs });
  const addLeg = () => {
    if (!plan) return;
    const id = String(Math.max(0, ...plan.legs.map((l) => Number(l.id) || 0)) + 1);
    setLegs([...plan.legs, { id, side: "BUY", kind: "CE", offset: 0, lots: 1, premium: null, up: true, down: false }]);
  };

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      saved({ buttons: await saveIntradayButtons(draft) });
      onClose();
    } catch (err) {
      setProblem(errorText(err));
      setBusy(false);
    }
  };

  const tick = (label: string, about: string, key: "one_tap" | "undo") => (
    <label className="flex cursor-pointer items-start gap-2 py-1.5 text-xs text-slate-200">
      <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-blue-500" checked={draft[key]} onChange={(e) => setDraft({ ...draft, [key]: e.target.checked })} />
      <span>
        <b>{label}</b>
        <span className="block text-[11px] text-slate-400">{about}</span>
      </span>
    </label>
  );

  return (
    <Window title="Set up the buttons" onClose={onClose}>
      <form onSubmit={(e) => void save(e)} className="flex min-h-0 flex-1 flex-col">
        <div className="terminal-scroll min-h-0 flex-1 overflow-auto px-4 py-3">
          <label className={LABEL}>
            Strategy
            <span className="mt-1 flex flex-wrap items-center gap-2">
              <select aria-label="Strategy" className={`${FIELD} min-w-56 py-2 text-sm`} value={draft.active ?? ""} onChange={(e) => pick(e.target.value)}>
                {!plan && <option value="">Choose a strategy</option>}
                <optgroup label="Ready to use">
                  {READY_PLANS.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </optgroup>
                {((strategies ?? []).length > 0 || orphans.length > 0) && (
                  <optgroup label="My saved strategies">
                    {(strategies ?? []).map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name} ({s.symbol})
                      </option>
                    ))}
                    {orphans.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>
              {origin && plan && (
                <button type="button" className={QUIET_BUTTON} onClick={() => read(origin)}>
                  Read it again from the Builder
                </button>
              )}
            </span>
          </label>
          {strategies?.length === 0 && (
            <p className="mt-1 text-[11px] text-slate-400">A strategy you save in the Builder shows up in this list.</p>
          )}
          {ready && <p className="mt-1 text-xs text-slate-300">{ready.about}</p>}
          {note && <p className="mt-1 text-xs text-amber-300">{note}</p>}

          {plan && (
            <>
              <p className="mt-3 text-[11px] text-slate-400">
                Tick UP or DOWN to link a leg to that button. SIDEWAYS always trades all legs. Strikes are counted from the one at
                the money at the moment you press.
              </p>
              <ul className="divide-y divide-slate-800">
                {plan.legs.map((l) => (
                  <LegRow
                    key={l.id}
                    leg={l}
                    chain={chain}
                    onChange={(next) => setLegs(plan.legs.map((x) => (x.id === l.id ? next : x)))}
                    onRemove={plan.legs.length > 1 ? () => setLegs(plan.legs.filter((x) => x.id !== l.id)) : null}
                  />
                ))}
              </ul>
              {plan.legs.length < MOST_LEGS && (
                <button type="button" onClick={addLeg} className={QUIET_BUTTON}>
                  <Plus className="h-3.5 w-3.5" /> Add a leg
                </button>
              )}
              <p className="mt-2 text-[11px] text-slate-400">
                Premium is used only with “Match premium”: the app then takes the strike whose price is nearest to it.
              </p>
            </>
          )}

          <div className="mt-3 border-t border-slate-800 pt-3">
            <div className="flex flex-wrap items-end gap-4">
              <label className={LABEL}>
                Boost power: times the lots
                <NumberBox required min={2} max={10} step={1} value={draft.boost} onChange={(v) => setDraft({ ...draft, boost: v ?? 0 })} className={`${FIELD} mt-1 block w-20 py-2`} />
              </label>
              <div>
                <div className={LABEL}>Product at Dhan</div>
                <div className="mt-1 flex">
                  <Choice label="Product at Dhan" value={draft.product_type} onChange={(product_type) => setDraft({ ...draft, product_type })} options={[{ value: "MARGIN", label: "NRML" }, { value: "INTRADAY", label: "MIS" }]} />
                </div>
              </div>
            </div>
            <div className="mt-2">
              {tick("Real orders with one tap", "Without this, UP, DOWN, SIDEWAYS and EXIT ALL ask for a second tap when real money is on.", "one_tap")}
              {tick(
                "Undo if the sold options are refused",
                "The margin is checked before anything is sent. If Dhan still refuses the sold options after the bought ones filled, the app sells the bought ones again by itself. Without this it tells you, and you decide.",
                "undo"
              )}
            </div>
          </div>
        </div>
        <div className="border-t border-slate-800 px-4 py-3">
          <div className="flex gap-2">
            <button type="submit" disabled={busy || !plan} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
              {busy ? "Saving…" : "Save"}
            </button>
            <button type="button" onClick={onClose} className={QUIET_BUTTON}>
              Cancel
            </button>
          </div>
          <Problem text={problem} />
        </div>
      </form>
    </Window>
  );
}
