"use client";

import { useEffect, useState } from "react";
import { CARD, Fact, TH, errorText } from "@/components/ui/panel";
import { Slippage } from "@/components/ui/Slippage";
import { getIntradayPractice } from "@/lib/api/client";
import type { IntradayPractice } from "@/lib/api/types";

const GAP = { narrow: "Small gap", middle: "Medium gap", wide: "Wide gap" };
const MOVE = { with: "price getting better", calm: "calm", against: "price running away" };
const WAYS = [
  { key: "fast", label: "At once" },
  { key: "normal", label: "In steps" },
  { key: "wait", label: "Wait first" },
] as const;

/** What the app has learned about sending orders so far. It only shows it. */
export function PracticeTab() {
  const [data, setData] = useState<IntradayPractice | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    getIntradayPractice().then(setData, (err) => setProblem(errorText(err)));
  }, []);
  const row = (name: string, costs: IntradayPractice["groups"][number] | NonNullable<IntradayPractice["total"]>) => {
    const best = Math.min(...WAYS.map((w) => costs[w.key]));
    return (
      <tr key={name} className="border-t border-slate-800">
        <th scope="row" className="py-2 pr-2 text-left font-semibold text-slate-200">{name}</th>
        {WAYS.map((w) => (
          <td key={w.key} className={`px-2 py-2 text-right ${costs[w.key] === best ? "font-bold" : ""}`}>
            <Slippage pct={costs[w.key]} />
            {costs[w.key] === best && <span className="ml-1 text-[11px] text-slate-400">best</span>}
          </td>
        ))}
        <td className="py-2 pl-2 text-right tabular-nums text-slate-400">{costs.cases.toLocaleString("en-IN")}</td>
      </tr>
    );
  };
  return (
    <section className={CARD} aria-label="Learning">
      <h1 className="text-sm font-bold text-slate-100">What the app is learning about your orders</h1>
      <p className="mt-1 text-xs leading-relaxed text-slate-300">
        While the market is open, the app writes down the buying and selling prices of the options on your buttons. In the evening it
        works out, without any order, what each way of sending an order would have cost. Your orders still go in normal steps. Nothing
        changes by itself.
      </p>
      {problem && <p role="alert" className="mt-3 text-xs text-rose-400">{problem}</p>}
      {!data && !problem && <p className="mt-3 text-xs text-slate-400">Loading…</p>}
      {data && (
        <>
          <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Fact label="Days collected" value={data.days} note={data.days < 10 ? "About 10 are needed to trust it" : undefined} />
            <Fact label="Moments practised" value={(data.total?.cases ?? 0).toLocaleString("en-IN")} />
            <Fact label="Your real orders" value={<Slippage pct={data.real_slippage} />} note={`${data.real_orders} orders, average slippage`} />
            <Fact label="Your paper orders" value={<Slippage pct={data.paper_slippage} />} note={`${data.paper_orders} orders, average slippage`} />
          </div>
          {data.total ? (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full min-w-[30rem] text-xs">
                <caption className="sr-only">Average slippage of each way, in % of the option&apos;s price</caption>
                <thead className="text-[11px] text-slate-400">
                  <tr>
                    <th className={`${TH} pl-0 text-left`}>Slippage, % of the price</th>
                    {WAYS.map((w) => (
                      <th key={w.key} className={`${TH} text-right`}>{w.label}</th>
                    ))}
                    <th className={`${TH} pr-0 text-right`}>Moments</th>
                  </tr>
                </thead>
                <tbody>
                  {row("Altogether", data.total)}
                  {data.groups.map((g) => row(`${GAP[g.gap]}, ${MOVE[g.move]}`, g))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="mt-3 text-xs text-slate-300">
              Nothing yet. The first results come in the evening of the next trading day on which this page was used with live prices.
            </p>
          )}
          <p className="mt-2 text-[11px] text-slate-400">Plus is money lost to slippage, minus is money gained. “Gap” is the distance between the buying and the selling price.</p>
        </>
      )}
    </section>
  );
}
