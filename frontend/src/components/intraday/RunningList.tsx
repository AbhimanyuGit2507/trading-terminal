"use client";

import { LogOut } from "lucide-react";
import { useState } from "react";
import { Slippage } from "@/components/ui/Slippage";
import { SyncTag } from "@/components/ui/SyncTag";
import { BUTTON, Problem, errorText, money } from "@/components/ui/panel";
import { changeIntradayRun, exitAllIntraday } from "@/lib/api/client";
import type { DhanSync, IntradayRun, IntradayTrade, RunMode } from "@/lib/api/types";
import { contractSync, worstSync } from "@/lib/dhanSync";
import { formatShortExpiry } from "@/lib/format";
import { isOpenTrade } from "@/lib/intraday";
import { pct, runningText } from "@/lib/intradayRuns";
import { useIntradayStore } from "@/stores/intradayStore";
import { ModeSelect } from "./ModeSelect";

function Row({ run, trades, sync, shownAbove }: { run: IntradayRun; trades: IntradayTrade[]; sync: DhanSync | null; shownAbove: string | undefined }) {
  const { took, put, load } = useIntradayStore();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const real = run.trading_mode === "DHAN_LIVE";
  const label = real ? worstSync(trades.filter((t) => isOpenTrade(t) && t.open_lots > 0).map((t) => contractSync(sync, t.contract_id))) : null;

  const follow = async (follows: boolean) => {
    setProblem(null);
    try {
      took(await changeIntradayRun(run.id, { follows }));
    } catch (err) {
      setProblem(errorText(err));
      void load();
    }
  };
  const change = async (mode: RunMode) => took(await changeIntradayRun(run.id, { mode }));
  const exit = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const done = await exitAllIntraday(run.trading_mode, { run_id: run.id });
      put(...done.trades);
      setProblem(done.problem ?? null);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      void load();
      setBusy(false);
    }
  };

  return (
    <li className="py-2.5" aria-label={`Running: ${run.name}`}>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-52">
          <p className="truncate text-sm font-bold text-slate-100">
            {run.name}
            <span className="ml-2 text-[11px] font-semibold text-slate-400">
              {run.symbol} {formatShortExpiry(run.expiry)}
            </span>
          </p>
          <label className="mt-0.5 flex min-h-7 w-fit cursor-pointer items-center gap-2 text-xs text-slate-300">
            <input type="checkbox" className="h-4 w-4 accent-blue-500" checked={run.follows} onChange={(e) => void follow(e.target.checked)} />
            Follows the buttons
          </label>
        </div>
        <div className="text-xs text-slate-300">
          <span className="block">
            Running: <b className="text-slate-100">{runningText(run)}</b>
          </span>
          <span className="block">
            Slippage <Slippage pct={run.slippage_pct} />
          </span>
        </div>
        <div className="text-right text-xs">
          <b className="block text-base tabular-nums">{run.pnl != null ? money(run.pnl) : <span className="text-slate-400">--</span>}</b>
          {run.pnl_pct != null && <span className="tabular-nums text-slate-400">{pct(run.pnl_pct)} of margin</span>}
        </div>
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-2">
        {run.id !== shownAbove && <ModeSelect name={run.name} mode={run.mode} real={real} asks={run.asks} onChange={change} />}
        {label && <SyncTag {...label} brief />}
        <button type="button" disabled={busy} onClick={() => void exit()} className={`${BUTTON} ml-auto bg-rose-600 px-5 hover:bg-rose-500`} aria-label={`Exit ${run.name}`}>
          <LogOut className="h-3.5 w-3.5" aria-hidden /> {busy ? "Closing…" : "Exit"}
        </button>
      </div>
      <Problem text={problem} />
    </li>
  );
}

/** Every strategy that has something open. The big buttons act on the ticked ones. */
export function RunningList({ runs, trades, sync, shownAbove }: {
  runs: IntradayRun[];
  trades: IntradayTrade[];
  sync: DhanSync | null;
  /** The strategy of the page: its mode is already next to its name. */
  shownAbove: string | undefined;
}) {
  if (runs.length === 0) return null;
  return (
    <section aria-label="Running strategies">
      <h2 className="text-xs font-bold text-slate-100">Running strategies</h2>
      <ul className="divide-y divide-slate-800">
        {runs.map((r) => (
          <Row key={r.id} run={r} trades={trades.filter((t) => t.run_id === r.id)} sync={sync} shownAbove={shownAbove} />
        ))}
      </ul>
    </section>
  );
}
