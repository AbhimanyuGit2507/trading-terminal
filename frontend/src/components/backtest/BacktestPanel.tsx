"use client";

import { useEffect, useState } from "react";
import { BacktestResult } from "@/components/backtest/BacktestResult";
import { CompareSettings } from "@/components/backtest/CompareSettings";
import { StrategyForm } from "@/components/backtest/StrategyForm";
import { BUTTON, CARD, errorText, FIELD, Problem, QUIET_BUTTON } from "@/components/ui/panel";
import { getAvailableSimulatorDates, runBacktest, saveStrategyRule } from "@/lib/api/client";
import { formatDay } from "@/lib/format";
import type { BacktestRunRequest } from "@/lib/api/types";
import { goTo } from "@/lib/navigation";
import { useLabStore } from "@/stores/labStore";
import { useUiStore } from "@/stores/uiStore";

export function BacktestPanel() {
  const request = useLabStore((s) => s.request);
  const result = useLabStore((s) => s.result);
  const tested = useLabStore((s) => s.tested);
  const setResult = useLabStore((s) => s.setResult);
  const openIngestPrompt = useUiStore((s) => s.openIngestPrompt);
  const activeDrawer = useUiStore((s) => s.activeDrawer);
  const { symbol } = request;

  const [stored, setStored] = useState("checking…");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (activeDrawer !== null) return;
    let gone = false;
    getAvailableSimulatorDates(symbol)
      .then((res) => {
        if (gone) return;
        setStored(res.min_date && res.max_date ? `${res.dates.length} days, ${formatDay(res.min_date)} to ${formatDay(res.max_date)}` : "none yet");
        const lab = useLabStore.getState();
        if (!lab.datesChosen && res.min_date && res.max_date) lab.setDates(res.min_date, res.max_date, false);
      })
      .catch(() => {
        if (!gone) setStored("could not be checked");
      });
    return () => {
      gone = true;
    };
  }, [symbol, activeDrawer]);

  const test = async () => {
    const { from_date, to_date } = request;
    setRunning(true);
    setError(null);
    // Asked again here: the page may still be waiting for the first answer, or have it for another index.
    const dates = await getAvailableSimulatorDates(symbol).then((res) => res.dates, () => null);
    // Run on the stored days in the range; only ask to download when there are none at all.
    if (dates && !dates.some((d) => d >= from_date && d <= to_date)) {
      setRunning(false);
      openIngestPrompt({
        symbol,
        fromDate: from_date,
        toDate: to_date,
        reason: `No prices are stored for ${symbol} between ${formatDay(from_date)} and ${formatDay(to_date)}. Download them from Dhan to run this test.`,
      });
      return;
    }
    try {
      setResult(await runBacktest(request), request);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setRunning(false);
    }
  };

  const changed = tested !== null && tested !== request;
  return (
    <div className="mx-auto max-w-[1720px] space-y-3">
      <StrategyForm stored={stored} running={running} error={error} onTest={() => void test()} />
      {result && tested && (
        <>
          {changed && (
            <p className="rounded-lg border border-amber-500/40 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
              You changed the rules after this test. Everything below is still about the rules you tested.
            </p>
          )}
          <BacktestResult result={result} />
          <CompareSettings key={JSON.stringify(tested)} request={tested} />
          <SaveStrategy key={`save-${JSON.stringify(tested)}`} request={tested} />
        </>
      )}
    </div>
  );
}

function SaveStrategy({ request }: { request: BacktestRunRequest }) {
  const labName = useLabStore((s) => s.name);
  const [name, setName] = useState(labName || "My strategy");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<"saved" | "paper" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const save = async (paper: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await saveStrategyRule(name.trim(), request, paper);
      setSaved(paper ? "paper" : "saved");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className={CARD}>
      <h2 className="text-sm font-bold text-slate-100">Try it on live prices</h2>
      <p className="mt-0.5 text-xs text-slate-400">
        Paper trading follows these exact rules by itself during market hours, with pretend money. It never sends an order to Dhan.
      </p>
      {saved ? (
        <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-slate-200">
          <span>{saved === "paper" ? "Paper trading is on. It starts with the next entry time." : "Saved."}</span>
          <button type="button" onClick={() => void goTo("automation")} className={QUIET_BUTTON}>
            See my strategies
          </button>
        </div>
      ) : (
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <label className="min-w-0 flex-1 basis-48 text-[11px] text-slate-300">
            <span className="mb-1 block">Name</span>
            <input value={name} maxLength={120} onChange={(e) => setName(e.target.value)} className={`${FIELD} w-full`} />
          </label>
          <button type="button" disabled={busy || !name.trim()} onClick={() => void save(true)} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
            Start paper trading
          </button>
          <button type="button" disabled={busy || !name.trim()} onClick={() => void save(false)} className={QUIET_BUTTON}>
            Only save
          </button>
        </div>
      )}
      <Problem text={error} />
    </section>
  );
}
