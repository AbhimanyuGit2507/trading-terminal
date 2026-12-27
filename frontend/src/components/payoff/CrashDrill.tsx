"use client";

import { useEffect, useRef, useState } from "react";
import { BASE, CATEGORY, Chart, GRID, INK, NEGATIVE, POSITIVE } from "@/components/automation/charts";
import { BUTTON, errorText, Fact, money, Problem, TH } from "@/components/ui/panel";
import { runCrashDrill } from "@/lib/api/client";
import type { CrashDrillResult, MarketSymbol, StrategyLeg } from "@/lib/api/types";
import { formatInr, formatShortExpiry } from "@/lib/format";
import { quoteIvToDecimal } from "@/lib/quant";
import { isIndex } from "@/lib/stocks";
import { useMarketStore } from "@/stores/marketStore";

type Day = CrashDrillResult["worst"][number];

function DayTable({ title, days }: { title: string; days: Day[] }) {
  return (
    <div>
      <h4 className="mb-1 text-xs font-bold text-slate-200">{title}</h4>
      <div className="overflow-x-auto rounded-lg border border-slate-800">
        <table className="w-full text-left text-xs tabular-nums">
          <thead className="bg-slate-900 text-[11px] text-slate-400">
            <tr>
              <th className={TH}>Like this day</th>
              <th className={`${TH} text-right`}>NIFTY</th>
              <th className={`${TH} text-right`}>VIX</th>
              <th className={`${TH} text-right`}>You</th>
            </tr>
          </thead>
          <tbody>
            {days.map((d) => (
              <tr key={d.day} className="border-t border-slate-800">
                <td className="whitespace-nowrap px-2 py-1.5">{formatShortExpiry(d.day)} {d.day.slice(0, 4)}</td>
                <td className="px-2 py-1.5 text-right">
                  {d.index_move_pct > 0 ? "+" : ""}
                  {d.index_move_pct.toFixed(1)}%
                </td>
                <td className="whitespace-nowrap px-2 py-1.5 text-right text-slate-300">
                  {d.vix_from.toFixed(0)} to {d.vix_to.toFixed(0)}
                </td>
                <td className="px-2 py-1.5 text-right font-semibold">{money(d.pnl)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** The open position's result if the next trading day repeated any real day since 2021. */
export function CrashDrill({
  legs,
  spot,
  asOf,
  symbol,
}: {
  legs: StrategyLeg[];
  spot: number;
  asOf: string;
  symbol: MarketSymbol;
}) {
  const [result, setResult] = useState<CrashDrillResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = useRef(0);
  const shape = JSON.stringify(legs.map((l) => [l.contract_id, l.side, l.lots]));

  const start = async () => {
    const id = ++run.current;
    setBusy(true);
    setError(null);
    try {
      const quotes = useMarketStore.getState().activeLegQuotes;
      const now = legs.map((l) => ({
        ...l,
        entry_iv: quoteIvToDecimal(quotes[l.contract_id]?.iv ?? 0, l.entry_iv),
      }));
      const res = await runCrashDrill(spot, asOf, now);
      if (run.current === id) setResult(res);
    } catch (err) {
      if (run.current === id) setError(errorText(err));
    } finally {
      if (run.current === id) setBusy(false);
    }
  };
  const startRef = useRef(start);
  startRef.current = start;
  useEffect(() => {
    setResult(null);
    if (shape !== "[]") void startRef.current();
  }, [shape]);

  if (legs.length === 0) {
    return (
      <div className="p-8 text-center text-xs text-slate-400">
        Add a position to see what it would have made or lost on every real market day since 2021.
      </div>
    );
  }
  return (
    <div className="terminal-scroll min-h-0 flex-1 space-y-3 overflow-auto p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-bold text-slate-100">If the next trading day repeats a real one</h3>
          {result && (
            <p className="text-xs text-slate-400">
              {result.days.toLocaleString("en-IN")} real days, {result.first_day} to {result.last_day}
              {symbol !== "NIFTY" &&
                (isIndex(symbol)
                  ? ". NIFTY's moves are used for this index too"
                  : `. These are NIFTY's moves. ${symbol} alone can move much further, above all on its own results or news`)}
            </p>
          )}
        </div>
        <button
          type="button"
          disabled={busy || spot <= 0}
          onClick={() => void start()}
          className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}
        >
          {busy ? "Running…" : "Run again"}
        </button>
      </div>
      <Problem text={error} />
      {result && (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Fact label="Worst day" value={money(result.worst[0].pnl)} note={result.worst[0].day} />
            <Fact label="1 day in 100" value={money(result.rare_bad_day)} note="as bad or worse" />
            <Fact label="1 day in 20" value={money(result.typical_bad_day)} note="as bad or worse" />
            <Fact
              label={`Past your ${formatInr(result.loss_limit)} limit`}
              value={`${result.days_over_limit} days`}
              note={`of ${result.days.toLocaleString("en-IN")}`}
            />
          </div>
          <div>
            <h4 className="text-xs font-bold text-slate-200">How many days ended at each result</h4>
            <Chart
              label="Number of past days by result for this position"
              option={{
                ...BASE,
                xAxis: {
                  ...CATEGORY,
                  data: result.buckets.map((b) => `${Math.round((b.from_pnl + b.to_pnl) / 2000)}k`),
                },
                yAxis: {
                  type: "value",
                  axisLabel: { color: INK, fontSize: 10 },
                  splitLine: { lineStyle: { color: GRID } },
                },
                series: [
                  {
                    name: "Days",
                    type: "bar",
                    barCategoryGap: "12%",
                    data: result.buckets.map((b) => ({
                      value: b.days,
                      itemStyle: {
                        color: b.from_pnl + b.to_pnl >= 0 ? POSITIVE : NEGATIVE,
                        borderRadius: [3, 3, 0, 0],
                      },
                    })),
                  },
                ],
              }}
            />
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <DayTable title="Worst for this position" days={result.worst} />
            <DayTable title="The biggest market moves" days={result.crashes} />
          </div>
          <p className="text-[11px] leading-relaxed text-slate-400">
            An estimate from closing prices. Checked against real option prices on the 20 biggest days, it missed a
            straddle by about 8%. Hedged spreads lost 13% more than shown on average, and far more on 4 June 2024, so for
            those also look at the maximum loss. During the day a position can go lower than at the close.
          </p>
        </>
      )}
    </div>
  );
}
