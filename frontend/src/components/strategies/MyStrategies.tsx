"use client";

import { FlaskConical, Pause, Play, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { EquityChart } from "@/components/backtest/BacktestResult";
import { BUTTON, CARD, errorText, Fact, money, Problem, QUIET_BUTTON, TH, VerdictBox } from "@/components/ui/panel";
import { checkStrategyRule, deleteStrategyRule, listStrategyRules, testTogether, updateStrategyRule } from "@/lib/api/client";
import type { PaperCheck, StrategyRule, TogetherResponse } from "@/lib/api/types";
import { PAPER_DAYS_NEEDED } from "@/lib/automation";
import { formatInr, formatIstShort } from "@/lib/format";
import { goTo } from "@/lib/navigation";
import { inUse } from "@/lib/rest";
import { describeStrategy, togetherVerdict } from "@/lib/strategies";
import { useLabStore } from "@/stores/labStore";

const REFRESH_MS = 20_000;

/** Saved strategies: paper trade them on live prices, and see how they do side by side. */
export function MyStrategies() {
  const [rules, setRules] = useState<StrategyRule[] | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setRules(await listStrategyRules());
      setError(null);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);
  useEffect(() => {
    void load();
    const timer = setInterval(() => inUse() && void load(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [load]);

  const act = async (action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const chosen = (rules ?? []).filter((r) => picked.includes(r.id));

  return (
    <section className={`${CARD} space-y-3`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 flex-1 basis-64">
          <h2 className="text-sm font-bold text-slate-100">My strategies</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Paper trading uses live Dhan prices and pretend money, so it needs a valid Dhan token each trading day. It never
            sends an order.
          </p>
        </div>
        <button type="button" onClick={() => void goTo("backtest")} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          <FlaskConical className="h-3.5 w-3.5" />
          Test a new one
        </button>
      </div>
      <Problem text={error} />
      {rules === null && !error && <p className="text-xs text-slate-400">Loading…</p>}
      {rules?.length === 0 && (
        <p className="text-xs text-slate-300">Nothing saved yet. Test a strategy on past prices, then press Start paper trading under its result.</p>
      )}
      {rules?.map((r) => (
        <StrategyCard
          key={r.id}
          rule={r}
          busy={busy}
          picked={picked.includes(r.id)}
          onPick={(rules.length > 1 && (() => setPicked((p) => (p.includes(r.id) ? p.filter((id) => id !== r.id) : [...p, r.id])))) || null}
          onToggle={() => void act(() => updateStrategyRule(r.id, { paper: !r.paper }))}
          onDelete={() => {
            if (window.confirm(`Delete "${r.name}" with all its paper trades and notes?`)) void act(() => deleteStrategyRule(r.id));
          }}
        />
      ))}
      {chosen.length > 0 && <Together key={picked.join()} chosen={chosen} />}
    </section>
  );
}

function StrategyCard({
  rule,
  busy,
  picked,
  onPick,
  onToggle,
  onDelete,
}: {
  rule: StrategyRule;
  busy: boolean;
  picked: boolean;
  onPick: (() => void) | null;
  onToggle: () => void;
  onDelete: () => void;
}) {
  const [check, setCheck] = useState<PaperCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runCheck = async () => {
    setChecking(true);
    setError(null);
    try {
      setCheck(await checkStrategyRule(rule.id));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setChecking(false);
    }
  };

  return (
    <article className="rounded-lg border border-slate-800 bg-slate-900/40 p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 basis-64">
          <h3 className="break-words text-xs font-bold text-slate-100">{rule.name}</h3>
          <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">
            {rule.request.symbol}. {describeStrategy(rule.request).join(" ")}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" disabled={busy} onClick={onToggle} className={rule.paper ? QUIET_BUTTON : `${BUTTON} bg-blue-600 hover:bg-blue-500`}>
            {rule.paper ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            {rule.paper ? "Stop" : "Paper trade"}
          </button>
          <button
            type="button"
            onClick={() => {
              useLabStore.getState().open(rule.name, rule.request);
              void goTo("backtest");
            }}
            className={QUIET_BUTTON}
          >
            Open in Backtest
          </button>
          <button type="button" disabled={busy} onClick={onDelete} aria-label={`Delete ${rule.name}`} className={QUIET_BUTTON}>
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {(rule.paper || rule.trades.length > 0 || rule.open_legs.length > 0) && (
        <div className="mt-2 grid gap-2 sm:grid-cols-3">
          <Fact label="Now" value={rule.today} note={rule.open_pnl == null ? undefined : `Prices from ${formatIstShort(rule.marked_at)}`} />
          <Fact label="Open trade" value={rule.open_pnl == null ? "None" : money(rule.open_pnl)} note={rule.open_legs.join(", ") || undefined} />
          <Fact
            label={`Paper result, ${rule.trades.length === 100 ? "100+" : rule.trades.length} trades`}
            value={money(rule.net_pnl)}
            note={rule.trading_days < PAPER_DAYS_NEEDED ? `Day ${rule.trading_days} of ${PAPER_DAYS_NEEDED}: too early to judge` : `After ${rule.trading_days} trading days`}
          />
        </div>
      )}
      {!rule.paper && rule.open_legs.length > 0 && (
        <p className="mt-1 text-[11px] text-slate-400">Stopped strategies open nothing new. The open trade still runs to its exit.</p>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-2 text-[11px]">
        {onPick && (
          <label className="inline-flex cursor-pointer items-center gap-1.5 text-slate-300">
            <input type="checkbox" checked={picked} onChange={onPick} className="accent-blue-500" />
            Test together
          </label>
        )}
        {rule.trades.length > 0 && (
          <button type="button" disabled={checking} onClick={() => void runCheck()} className="text-blue-300 hover:underline disabled:opacity-50">
            {checking ? "Checking…" : "Does paper match the test?"}
          </button>
        )}
      </div>
      <Problem text={error} />
      {check && <CheckView check={check} />}

      {rule.trades.length > 0 && (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs font-semibold text-slate-200">Paper trades</summary>
          <div className="mt-1 max-h-64 overflow-auto">
            <table className="w-full whitespace-nowrap text-xs">
              <thead className="text-left text-[11px] text-slate-400">
                <tr>
                  <th className={TH}>Opened</th>
                  <th className={TH}>Closed</th>
                  <th className={TH}>Closed by</th>
                  <th className={`${TH} text-right`}>After charges</th>
                  <th className={TH}>What was traded</th>
                </tr>
              </thead>
              <tbody className="text-slate-300">
                {rule.trades.map((t) => (
                  <tr key={`${t.opened_at}-${t.closed_at}`}>
                    <td className="px-2 py-1">{formatIstShort(t.opened_at)}</td>
                    <td className="px-2 py-1">{formatIstShort(t.closed_at)}</td>
                    <td className="px-2 py-1">{t.record.exit_reason}</td>
                    <td className="px-2 py-1 text-right">{money(t.record.net_pnl)}</td>
                    <td className="px-2 py-1">{t.record.legs_summary}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
      {rule.log.length > 0 && (
        <details className="mt-2" open={rule.log[0].kind === "PROBLEM"}>
          <summary className="cursor-pointer text-xs font-semibold text-slate-200">What it did</summary>
          <ul className="mt-1 max-h-48 space-y-1 overflow-auto text-[11px] text-slate-300">
            {rule.log.map((l) => (
              <li key={`${l.at}-${l.message}`} className={l.kind === "PROBLEM" ? "text-amber-300" : ""}>
                <span className="text-slate-400">{formatIstShort(l.at)}</span> {l.message}
              </li>
            ))}
          </ul>
        </details>
      )}
    </article>
  );
}

function CheckView({ check }: { check: PaperCheck }) {
  const missing = check.days_without_prices > 0 && ` ${check.days_without_prices} paper day(s) have no stored prices yet, so they are left out.`;
  if (check.days.length === 0) {
    return <p className="mt-1 text-[11px] text-slate-300">Nothing to compare yet.{missing}</p>;
  }
  return (
    <div className="mt-1 text-[11px] text-slate-300">
      <p>
        On the same {check.days.length} day(s), paper made {money(check.paper_total)} and the test says {money(check.tested_total)}. Small gaps are
        normal: paper looks at prices every 20 seconds, while the test knows each minute&apos;s highest and lowest price.{missing}
      </p>
      <details className="mt-1">
        <summary className="cursor-pointer text-slate-200">Day by day</summary>
        <table className="mt-1 whitespace-nowrap">
          <tbody>
            {check.days.map((d) => (
              <tr key={d.day}>
                <td className="pr-4">{d.day}</td>
                <td className="pr-4 text-right">Paper {money(d.paper)}</td>
                <td className="text-right">Test {money(d.tested)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  );
}

function Together({ chosen }: { chosen: StrategyRule[] }) {
  const [result, setResult] = useState<TogetherResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setResult(
        await testTogether({
          strategies: chosen.map((r) => ({ name: r.name, request: r.request })),
          from_date: chosen.map((r) => r.request.from_date).sort()[0],
          to_date: chosen.map((r) => r.request.to_date).sort().reverse()[0],
        })
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3 rounded-lg border border-blue-500/40 bg-blue-950/20 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-200">
          {chosen.length === 1 ? "Tick at least one more strategy to test them together." : `Test ${chosen.length} strategies together on past prices`}
        </p>
        <button type="button" disabled={busy || chosen.length < 2 || chosen.length > 8} onClick={() => void run()} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          {busy ? "Testing…" : "Test together"}
        </button>
      </div>
      {chosen.length > 8 && <p className="text-[11px] text-amber-300">Choose at most eight.</p>}
      <Problem text={error} />
      {result && (
        <>
          <VerdictBox verdict={togetherVerdict(result)} />
          <div className="overflow-x-auto">
            <table className="w-full whitespace-nowrap text-xs">
              <thead className="text-left text-[11px] text-slate-400">
                <tr>
                  <th className={TH}>Strategy</th>
                  <th className={`${TH} text-right`}>Trades</th>
                  <th className={`${TH} text-right`}>Result</th>
                  <th className={`${TH} text-right`}>Max drawdown</th>
                </tr>
              </thead>
              <tbody className="text-slate-300">
                {result.members.map((m, i) => (
                  <tr key={i}>
                    <td className="px-2 py-1">{m.name}</td>
                    <td className="px-2 py-1 text-right">{m.stats.trades}</td>
                    <td className="px-2 py-1 text-right">{money(m.stats.net_pnl)}</td>
                    <td className="px-2 py-1 text-right">{formatInr(-m.stats.max_drawdown)}</td>
                  </tr>
                ))}
                <tr className="border-t border-slate-700 font-semibold">
                  <td className="px-2 py-1">Together</td>
                  <td className="px-2 py-1 text-right">{result.combined.trades} days</td>
                  <td className="px-2 py-1 text-right">{money(result.combined.net_pnl)}</td>
                  <td className="px-2 py-1 text-right">{formatInr(-result.combined.max_drawdown)}</td>
                </tr>
              </tbody>
            </table>
          </div>
          {result.equity_curve.length > 0 && <EquityChart points={result.equity_curve} />}
        </>
      )}
    </div>
  );
}
