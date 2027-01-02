"use client";

import { useMemo, useState } from "react";
import { BUTTON, FIELD, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { Window } from "@/components/ui/Window";
import { moveIntradayLegs } from "@/lib/api/client";
import type { IntradayPlan, IntradayRun, IntradayTrade } from "@/lib/api/types";
import { type Adoption, adoptions, firstChoice } from "@/lib/intradayRuns";
import type { Chain } from "@/lib/intradayPlan";
import { useIntradayStore } from "@/stores/intradayStore";

function Leg({ item, leg, taken, onPick }: { item: Adoption; leg: string | undefined; taken: Set<string>; onPick: (leg: string | null) => void }) {
  const { trade, fits } = item;
  const free = fits.find((f) => !taken.has(f.id)) ?? null;
  const same = fits.find((f) => f.id === leg)?.same;
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2.5">
      <label className={`flex min-h-8 flex-1 basis-60 items-center gap-2 text-sm ${free || leg ? "cursor-pointer text-slate-100" : "text-slate-500"}`}>
        <input
          type="checkbox"
          className="h-4 w-4 accent-blue-500"
          checked={leg !== undefined}
          disabled={!free && !leg}
          onChange={(e) => onPick(e.target.checked ? free!.id : null)}
        />
        <span>
          {trade.side === "BUY" ? "Bought" : "Sold"} {trade.name}, {trade.open_lots} lot{trade.open_lots === 1 ? "" : "s"}
        </span>
      </label>
      {fits.length === 0 ? (
        <span className="text-xs text-slate-400">The new strategy has no leg like this</span>
      ) : leg && same ? (
        <span className="text-xs text-emerald-300">The same option, already running</span>
      ) : leg ? (
        <label className="text-xs text-slate-300">
          Takes the place of{" "}
          <select aria-label={`${trade.name} takes the place of`} className={FIELD} value={leg} onChange={(e) => onPick(e.target.value)}>
            {fits
              .filter((f) => f.id === leg || !taken.has(f.id))
              .map((f) => (
                <option key={f.id} value={f.id}>
                  {trade.side === "BUY" ? "buy" : "sell"} {f.strike ?? "--"} {trade.contract_id.slice(-2)}
                </option>
              ))}
          </select>
        </label>
      ) : (
        <span className="text-xs text-slate-400">{free ? "Other strike. Tick it to choose which leg it replaces" : "The leg it fits is already taken"}</span>
      )}
    </li>
  );
}

/** Another strategy was chosen while this one has options open. Nothing here places an order. */
export function SwitchWindow({ run, trades, plan, chain, onClose }: {
  run: IntradayRun;
  trades: IntradayTrade[];
  plan: IntradayPlan;
  chain: Chain;
  onClose: () => void;
}) {
  const took = useIntradayStore((s) => s.took);
  const [list] = useState(() => adoptions(run, trades, plan, chain));
  const [chosen, setChosen] = useState<Record<string, string>>(() => firstChoice(list));
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const taken = useMemo(() => new Set(Object.values(chosen)), [chosen]);
  const count = Object.keys(chosen).length;

  const use = async () => {
    setBusy(true);
    setProblem(null);
    try {
      took(await moveIntradayLegs(run.id, { plan_id: plan.id, legs: Object.entries(chosen).map(([trade_id, leg_id]) => ({ trade_id, leg_id })) }));
      onClose();
    } catch (err) {
      setProblem(errorText(err));
      setBusy(false);
    }
  };

  return (
    <Window title={`${run.name} is still running`} onClose={onClose}>
      <div className="space-y-4 overflow-y-auto p-4 text-sm text-slate-200">
        <p>
          The buttons now trade <b>{plan.name}</b>. What should happen with the open options of {run.name}? Nothing is bought or
          sold here.
        </p>
        <section className="rounded-lg border border-slate-700 p-3">
          <h2 className="font-bold text-slate-100">Keep it running on its own</h2>
          <p className="mt-1 text-xs text-slate-300">
            {run.name} stays in the list of running strategies with its own result, levels and Exit button. UP, DOWN and SIDEWAYS
            leave it alone until you tick “Follows the buttons”.
          </p>
          <button type="button" className={`${QUIET_BUTTON} mt-2`} onClick={onClose}>
            Keep it separate
          </button>
        </section>
        <section className="rounded-lg border border-slate-700 p-3">
          <h2 className="font-bold text-slate-100">Use its options in {plan.name}</h2>
          <p className="mt-1 text-xs text-slate-300">
            Ticked options count as legs of {plan.name} that are already running, so the buttons don&apos;t buy or sell them again. What is
            not ticked stays with {run.name}.
          </p>
          <ul className="mt-1 divide-y divide-slate-800">
            {list.map((item) => (
              <Leg
                key={item.trade.id}
                item={item}
                leg={chosen[item.trade.id]}
                taken={taken}
                onPick={(leg) => setChosen(({ [item.trade.id]: _, ...rest }) => (leg ? { ...rest, [item.trade.id]: leg } : rest))}
              />
            ))}
          </ul>
          <button type="button" disabled={busy || count === 0} className={`${BUTTON} mt-2 bg-blue-600 hover:bg-blue-500`} onClick={() => void use()}>
            {busy ? "Saving…" : count === 0 ? "Tick an option to use it" : `Use ${count === 1 ? "this option" : `these ${count} options`} in ${plan.name}`}
          </button>
          <Problem text={problem} />
        </section>
      </div>
    </Window>
  );
}
