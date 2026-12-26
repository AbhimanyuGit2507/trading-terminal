"use client";

import { useState } from "react";
import { BUTTON, CARD, errorText, FIELD, money, Problem, TH, VerdictBox } from "@/components/ui/panel";
import { compareSettings } from "@/lib/api/client";
import type { BacktestRunRequest, CompareResponse, VaryField } from "@/lib/api/types";
import { formatInr } from "@/lib/format";
import { compareVerdict, VARY_FIELDS, valuesToTry, varyFieldsFor } from "@/lib/strategies";

const spec = (field: VaryField) => VARY_FIELDS.find((f) => f.field === field);

export function CompareSettings({ request }: { request: BacktestRunRequest }) {
  const fields = varyFieldsFor(request);
  const [first, setFirst] = useState<VaryField>(request.breakout ? "range_until" : "stop_loss_pct");
  const [second, setSecond] = useState<VaryField | "">("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CompareResponse | null>(null);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      const chosen = [first, ...(second && second !== first ? [second] : [])];
      setResult(
        await compareSettings({ base: request, vary: chosen.map((field) => ({ field, values: valuesToTry(field, request) })) })
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className={`${CARD} space-y-3`}>
      <div>
        <h2 className="text-sm font-bold text-slate-100">Was it luck?</h2>
        <p className="mt-0.5 text-xs text-slate-400">
          Runs the same strategy with nearby settings. A real edge keeps working when a number changes a little, and on
          dates that were not used to choose it.
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-2">
        <label className="text-[11px] text-slate-300">
          <span className="mb-1 block">Change</span>
          <select value={first} onChange={(e) => setFirst(e.target.value as VaryField)} className={FIELD}>
            {fields.map((f) => (
              <option key={f.field} value={f.field}>{f.label}</option>
            ))}
          </select>
        </label>
        <label className="text-[11px] text-slate-300">
          <span className="mb-1 block">and also</span>
          <select value={second} onChange={(e) => setSecond(e.target.value as VaryField | "")} className={FIELD}>
            <option value="">Nothing else</option>
            {fields.filter((f) => f.field !== first).map((f) => (
              <option key={f.field} value={f.field}>{f.label}</option>
            ))}
          </select>
        </label>
        <button type="button" disabled={busy} onClick={() => void run()} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          {busy ? "Comparing…" : "Compare"}
        </button>
      </div>
      <Problem text={error} />
      {result && (
        <>
          <VerdictBox verdict={compareVerdict(result)} />
          <div className="overflow-x-auto">
            <table className="w-full whitespace-nowrap text-xs">
              <thead className="text-left text-[11px] text-slate-400">
                <tr>
                  {result.fields.map((f) => (
                    <th key={f} className={TH}>{spec(f)?.label ?? f}</th>
                  ))}
                  <th className={`${TH} text-right`}>Earlier dates</th>
                  <th className={`${TH} text-right`}>From {result.later_from ?? "later"}</th>
                  <th className={`${TH} text-right`}>Max drawdown, later</th>
                  <th className={`${TH} text-right`}>Trades</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70 text-slate-300">
                {result.variants.map((v, i) => (
                  <tr key={v.values.join("|")} className={v.is_yours ? "bg-blue-950/50" : undefined}>
                    {v.values.map((value, j) => (
                      <td key={result.fields[j]} className="px-2 py-1">
                        {spec(result.fields[j])?.show(value) ?? String(value)}
                        {j === v.values.length - 1 && v.is_yours && <span className="ml-2 text-[11px] text-blue-300">yours</span>}
                        {j === v.values.length - 1 && i === result.best_earlier && <span className="ml-2 text-[11px] text-slate-400">best earlier</span>}
                      </td>
                    ))}
                    <td className="px-2 py-1 text-right">{money(v.earlier.net_pnl)}</td>
                    <td className="px-2 py-1 text-right">{money(v.later.net_pnl)}</td>
                    <td className="px-2 py-1 text-right">{formatInr(-v.later.max_drawdown)}</td>
                    <td className="px-2 py-1 text-right">{v.earlier.trades + v.later.trades}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
