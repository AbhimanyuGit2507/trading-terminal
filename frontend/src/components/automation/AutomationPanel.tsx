"use client";

import { AlertTriangle, CheckCircle2, Download, Pause, Play, RefreshCw, Trash2, XCircle } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { EdgeChart, ProfitChart } from "@/components/automation/charts";
import {
  deletePaperRule,
  downloadNseHistory,
  getNseHistoryStatus,
  getSellCheck,
  listPaperRules,
  runCondorTest,
  setPaperRuleActive,
  startPaperRule,
} from "@/lib/api/client";
import type { CondorRule, CondorTestResponse, EodHistoryStatus, PaperRule, SellCheck } from "@/lib/api/types";
import { DEFAULT_RULE, describeRule, PAPER_DAYS_NEEDED, sellVerdict, testVerdict, type Verdict } from "@/lib/automation";
import { formatInr, formatIstDateTime, formatIstShort, formatShortExpiry, formatSignedInr } from "@/lib/format";

const CARD = "rounded-xl border border-slate-800 bg-[#111827] p-3 sm:p-4";
const BUTTON =
  "inline-flex items-center justify-center gap-1.5 rounded-lg px-3 py-2 text-xs font-bold text-white disabled:opacity-50";
const TH = "px-2 py-2 font-semibold";
const REFRESH_MS = 60_000;

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Try again.";
}

function money(value: number) {
  return <span className={value >= 0 ? "text-emerald-400" : "text-rose-400"}>{formatSignedInr(value, 0)}</span>;
}

const VERDICT_STYLE = {
  good: { box: "border-emerald-500/40 bg-emerald-950/40", icon: <CheckCircle2 className="h-5 w-5 text-emerald-400" /> },
  caution: { box: "border-amber-500/40 bg-amber-950/40", icon: <AlertTriangle className="h-5 w-5 text-amber-400" /> },
  bad: { box: "border-rose-500/40 bg-rose-950/40", icon: <XCircle className="h-5 w-5 text-rose-400" /> },
};

function VerdictBox({ verdict }: { verdict: Verdict }) {
  const style = VERDICT_STYLE[verdict.tone];
  return (
    <div className={`flex gap-2.5 rounded-lg border p-3 ${style.box}`}>
      <span className="shrink-0">{style.icon}</span>
      <div>
        <div className="text-sm font-bold text-slate-100">{verdict.title}</div>
        <p className="mt-0.5 text-xs leading-relaxed text-slate-300">{verdict.detail}</p>
      </div>
    </div>
  );
}

function Fact({ label, value, note }: { label: string; value: ReactNode; note?: string }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2">
      <div className="text-[11px] text-slate-400">{label}</div>
      <div className="mt-0.5 text-sm font-bold text-slate-100">{value}</div>
      {note && <div className="text-[11px] text-slate-400">{note}</div>}
    </div>
  );
}

function Problem({ text }: { text: string | null }) {
  return text ? (
    <p role="alert" className="mt-2 text-xs text-rose-400">
      {text}
    </p>
  ) : null;
}

export function AutomationPanel() {
  const [history, setHistory] = useState<EodHistoryStatus | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);

  const loadHistory = useCallback(async () => {
    try {
      setHistory(await getNseHistoryStatus());
      setHistoryError(null);
    } catch (err) {
      setHistoryError(errorText(err));
    }
  }, []);
  const running = history?.running ?? false;
  useEffect(() => {
    void loadHistory();
    const timer = setInterval(() => void loadHistory(), running ? 2_000 : REFRESH_MS);
    return () => clearInterval(timer);
  }, [loadHistory, running]);

  const download = async () => {
    try {
      setHistory(await downloadNseHistory());
      setHistoryError(null);
    } catch (err) {
      setHistoryError(errorText(err));
    }
  };

  const [rule, setRule] = useState<CondorRule>(DEFAULT_RULE);
  const ready = (history?.days ?? 0) > 0;

  return (
    <div className="mx-auto max-w-6xl space-y-3">
      <div className={`${CARD} flex flex-wrap items-center justify-between gap-3`}>
        <div className="min-w-0 flex-1 basis-72">
          <h2 className="text-sm font-bold text-slate-100">Automation</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Test and practise only. Nothing on this page can place a real order.
          </p>
          <p className="mt-1 text-xs text-slate-300">
            {history === null
              ? historyError ? "" : "Checking stored prices…"
              : history.running
                ? `Downloading NSE prices: ${history.done_days} of ${history.total_days} days. You can leave this page.`
                : ready
                  ? `${history.days} trading days of NSE closing prices, ${history.first_day} to ${history.last_day}. New days are added each evening.`
                  : "No NSE closing prices are stored yet. The download is free and takes about 15 minutes."}
          </p>
          {!running && history?.message && <p className="text-[11px] text-slate-400">{history.message}</p>}
          <Problem text={historyError} />
        </div>
        <button
          type="button"
          onClick={() => void download()}
          disabled={running || history === null}
          className={`${BUTTON} ${ready ? "border border-slate-700 bg-slate-900 hover:border-blue-500/50" : "bg-blue-600 hover:bg-blue-500"}`}
        >
          <Download className="h-3.5 w-3.5" />
          {running ? "Downloading…" : ready ? "Check for missing days" : "Download prices since 2021"}
        </button>
      </div>

      {ready && (
        <>
          <SellCheckCard key={history?.last_day} />
          <TestCard rule={rule} setRule={setRule} />
          <PaperCard rule={rule} />
        </>
      )}
    </div>
  );
}

function SellCheckCard() {
  const [check, setCheck] = useState<SellCheck | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    const load = () =>
      getSellCheck().then(
        (res) => {
          if (gone) return;
          setCheck(res);
          setError(null);
        },
        (err) => !gone && setError(errorText(err))
      );
    void load();
    const timer = setInterval(load, REFRESH_MS);
    return () => {
      gone = true;
      clearInterval(timer);
    };
  }, []);

  return (
    <section className={CARD}>
      <h3 className="text-sm font-bold text-slate-100">Is it worth selling options now?</h3>
      {!check && !error && <p className="mt-2 text-xs text-slate-400">Checking…</p>}
      <Problem text={error} />
      {check && (
        <div className="mt-2 grid gap-3 lg:grid-cols-2">
          <div className="space-y-2">
            <VerdictBox verdict={sellVerdict(check)} />
            <div className="grid grid-cols-2 gap-2">
              <Fact label="NIFTY" value={check.spot.toLocaleString("en-IN")} note={check.vix ? `India VIX ${check.vix}` : undefined} />
              <Fact
                label={`Expected move by ${formatShortExpiry(check.expiry)}`}
                value={`±${Math.round(check.expected_move)} points`}
                note={`${check.trading_days_left.toFixed(1)} trading days left`}
              />
              <Fact label="Gap now" value={`${check.edge > 0 ? "+" : ""}${check.edge.toFixed(1)} points`} />
              <Fact
                label="Compared with the past"
                value={check.edge_percentile == null ? "--" : `Higher than ${Math.round(check.edge_percentile)}% of days`}
              />
            </div>
            <p className="text-[11px] text-slate-400">
              {check.source === "live" ? "Live Dhan prices" : "NSE closing prices"}, {formatIstDateTime(check.as_of)}
            </p>
          </div>
          <div>
            <p className="text-[11px] text-slate-400">
              Monthly average gap. Above zero, options cost more than NIFTY had really been moving.
            </p>
            <EdgeChart history={check.history} />
          </div>
        </div>
      )}
    </section>
  );
}

interface Choice {
  label: string;
  key: keyof CondorRule;
  options: Array<[string, number | null]>;
}
const CHOICES: Choice[] = [
  { label: "Enter before expiry", key: "days_before_expiry", options: [["1 trading day", 1], ["2 trading days", 2], ["3 trading days", 3], ["4 trading days", 4]] },
  { label: "Distance of sold strikes", key: "strike_distance", options: [["1× expected move", 1], ["1.25×", 1.25], ["1.5×", 1.5], ["1.75×", 1.75], ["2×", 2]] },
  { label: "Hedge distance", key: "wing_points", options: [["100 points", 100], ["200 points", 200], ["300 points", 300]] },
  { label: "Sell only when", key: "min_iv_edge", options: [["Always", null], ["Gap is above 0", 0], ["Gap is above 2", 2], ["Gap is above 4", 4]] },
  { label: "Stop loss", key: "stop_loss_x", options: [["None", null], ["1× premium", 1], ["2× premium", 2], ["3× premium", 3]] },
  { label: "Take profit", key: "target_pct", options: [["Hold to expiry", null], ["50% of premium", 50], ["75% of premium", 75]] },
];

function TestCard({ rule, setRule }: { rule: CondorRule; setRule: (r: CondorRule) => void }) {
  const [test, setTest] = useState<CondorTestResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const change = (patch: Partial<CondorRule>) => {
    setRule({ ...rule, ...patch });
    setTest(null); // the old result belongs to the old rule
  };
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setTest(await runCondorTest(rule));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className={CARD}>
      <h3 className="text-sm font-bold text-slate-100">Test the weekly condor on past NIFTY prices</h3>
      <p className="mt-0.5 text-xs text-slate-400">
        Sells a call and a put far from NIFTY and buys both further out, so the largest loss is known at entry.
      </p>
      <fieldset disabled={busy} className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
        {CHOICES.map((c) => (
          <label key={c.key} className="text-[11px] text-slate-400">
            {c.label}
            <select
              value={String(rule[c.key])}
              onChange={(e) => change({ [c.key]: e.target.value === "null" ? null : Number(e.target.value) })}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-slate-100"
            >
              {c.options.map(([label, value]) => (
                <option key={label} value={String(value)}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        ))}
      </fieldset>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 flex-1 basis-64 text-xs text-slate-300">{describeRule(rule)}</p>
        <button type="button" onClick={() => void run()} disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          <Play className="h-3.5 w-3.5" />
          {busy ? "Testing…" : "Run test"}
        </button>
      </div>
      <Problem text={error} />
      {test && <TestResult test={test} />}
    </section>
  );
}

function TestResult({ test }: { test: CondorTestResponse }) {
  const { overall } = test;
  const skipped = Object.entries(test.skipped);
  return (
    <div className="mt-3 space-y-3 border-t border-slate-800 pt-3">
      <VerdictBox verdict={testVerdict(test)} />
      {overall.trades > 0 && (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Fact label="Profit after costs" value={money(overall.net_pnl)} note={`${overall.wins} of ${overall.trades} trades won`} />
            <Fact label="Last 12 months" value={money(test.last_year.net_pnl)} note={`${test.last_year.wins} of ${test.last_year.trades} trades won`} />
            <Fact label="Worst fall" value={formatInr(-overall.max_drawdown)} note={`Worst trade ${formatInr(overall.worst_trade)}`} />
            <Fact label="Average win / loss" value={`${formatInr(overall.avg_win)} / ${formatInr(overall.avg_loss)}`} />
            <Fact label="Without the gap filter" value={money(test.without_filter.net_pnl)} note={`Worst fall ${formatInr(-test.without_filter.max_drawdown)}`} />
            <Fact label="If you get worse prices" value={money(test.worse_fills.net_pnl)} note="3× the assumed slippage" />
          </div>
          <div>
            <p className="text-[11px] text-slate-400">Running profit after costs. The last 12 months are shaded.</p>
            <ProfitChart test={test} />
          </div>
          <div>
            <p className="pb-1 text-[11px] text-slate-400">Year by year</p>
            <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
              {test.years.map((y) => (
                <Fact key={y.year} label={String(y.year)} value={money(y.net_pnl)} note={`${y.trades} trades`} />
              ))}
            </div>
          </div>
        </>
      )}
      <details>
        <summary className="cursor-pointer text-xs font-semibold text-slate-200">{test.variants.length} similar settings</summary>
        <p className="mt-1 text-[11px] text-slate-400">
          If a rule really works, its neighbours should work too. Don&apos;t pick the best row: that is usually luck.
        </p>
        <div className="mt-1 max-h-72 overflow-auto">
          <table className="w-full whitespace-nowrap text-xs">
            <thead className="sticky top-0 bg-[#0e1523] text-left text-slate-400">
              <tr>
                <th className={TH}>Days before</th>
                <th className={TH}>Distance</th>
                <th className={TH}>Hedge</th>
                <th className={TH}>Gap filter</th>
                <th className={`${TH} text-right`}>Trades</th>
                <th className={`${TH} text-right`}>Earlier years</th>
                <th className={`${TH} text-right`}>Last 12 months</th>
                <th className={`${TH} text-right`}>Worst fall</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 text-slate-300">
              {test.variants.map((v) => (
                <tr key={`${v.days_before_expiry}-${v.strike_distance}-${v.wing_points}-${v.filtered}`}>
                  <td className="px-2 py-1">{v.days_before_expiry}</td>
                  <td className="px-2 py-1">{v.strike_distance}×</td>
                  <td className="px-2 py-1">{v.wing_points}</td>
                  <td className="px-2 py-1">{v.filtered ? "On" : "Off"}</td>
                  <td className="px-2 py-1 text-right">{v.trades}</td>
                  <td className="px-2 py-1 text-right">{money(v.earlier_pnl)}</td>
                  <td className="px-2 py-1 text-right">{money(v.last_year_pnl)}</td>
                  <td className="px-2 py-1 text-right">{formatInr(-v.max_drawdown)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
      <details>
        <summary className="cursor-pointer text-xs font-semibold text-slate-200">All {overall.trades} trades</summary>
        <div className="mt-1 max-h-72 overflow-auto">
          <table className="w-full whitespace-nowrap text-xs">
            <thead className="sticky top-0 bg-[#0e1523] text-left text-slate-400">
              <tr>
                <th className={TH}>Entry</th>
                <th className={TH}>Exit</th>
                <th className={TH}>Sold strikes</th>
                <th className={`${TH} text-right`}>Premium</th>
                <th className={`${TH} text-right`}>NIFTY</th>
                <th className={`${TH} text-right`}>Costs</th>
                <th className={`${TH} text-right`}>Result</th>
                <th className={TH}>Closed by</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 text-slate-300">
              {[...test.trades].reverse().map((t) => (
                <tr key={t.expiry}>
                  <td className="px-2 py-1">{t.entry_date}</td>
                  <td className="px-2 py-1">{t.exit_date}</td>
                  <td className="px-2 py-1">
                    {t.legs.filter((l) => l.side === "SELL").map((l) => `${l.strike} ${l.option_type}`).join(", ")}
                  </td>
                  <td className="px-2 py-1 text-right">{t.credit.toFixed(2)}</td>
                  <td className="px-2 py-1 text-right">{Math.round(t.spot_entry)} → {Math.round(t.spot_exit)}</td>
                  <td className="px-2 py-1 text-right">{formatInr(t.charges)}</td>
                  <td className="px-2 py-1 text-right">{money(t.net_pnl)}</td>
                  <td className="px-2 py-1">{t.exit_reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
      <p className="text-[11px] leading-relaxed text-slate-400">
        Uses NSE closing prices, today&apos;s lot size ({test.lot_size}) and today&apos;s charges for every year. Stops are
        checked once a day at the close, so a fast fall during the day can cost more than shown.
        {skipped.length > 0 && ` Weeks not traded: ${skipped.map(([why, n]) => `${n} (${why.toLowerCase()})`).join(", ")}.`}
      </p>
    </div>
  );
}

function PaperCard({ rule }: { rule: CondorRule }) {
  const [rules, setRules] = useState<PaperRule[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setRules(await listPaperRules());
      setError(null);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);
  useEffect(() => {
    void load();
    const timer = setInterval(() => void load(), REFRESH_MS);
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
  const alreadyRunning = rules?.some((r) => r.active && describeRule(r.rule) === describeRule(rule));

  return (
    <section className={CARD}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 flex-1 basis-64">
          <h3 className="text-sm font-bold text-slate-100">Paper trading</h3>
          <p className="mt-0.5 text-xs text-slate-400">
            Follows the rule by itself on live Dhan prices with pretend money. It decides between 3:20 and 3:29 pm and needs a
            valid Dhan token at that time.
          </p>
        </div>
        <button
          type="button"
          disabled={busy || rules === null || alreadyRunning}
          onClick={() => void act(() => startPaperRule("Weekly condor", rule))}
          className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}
        >
          <Play className="h-3.5 w-3.5" />
          {alreadyRunning ? "This rule is running" : "Start with the rule above"}
        </button>
      </div>
      <Problem text={error} />
      <div className="mt-3 space-y-3">
        {rules?.length === 0 && <p className="text-xs text-slate-400">Nothing is running yet.</p>}
        {rules?.map((r) => (
          <PaperRuleView
            key={r.id}
            rule={r}
            busy={busy}
            onToggle={() => void act(() => setPaperRuleActive(r.id, !r.active))}
            onDelete={() => {
              if (window.confirm("Delete this paper rule with all its trades and notes?")) void act(() => deletePaperRule(r.id));
            }}
          />
        ))}
      </div>
    </section>
  );
}

function PaperRuleView({ rule, busy, onToggle, onDelete }: { rule: PaperRule; busy: boolean; onToggle: () => void; onDelete: () => void }) {
  const open = rule.trades.filter((t) => t.status === "OPEN");
  const closed = rule.trades.filter((t) => t.status === "CLOSED");
  return (
    <article className="rounded-lg border border-slate-800 bg-slate-900/40 p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 basis-64">
          <div className="text-xs font-bold text-slate-100">
            {rule.name} · {rule.active ? "Running" : "Paused"} · Day {rule.trading_days}
            {rule.trading_days < PAPER_DAYS_NEEDED && ` of ${PAPER_DAYS_NEEDED}`}
          </div>
          <p className="mt-0.5 text-[11px] text-slate-400">{describeRule(rule.rule)}</p>
        </div>
        <div className="flex gap-2">
          <button type="button" disabled={busy} onClick={onToggle} className={`${BUTTON} border border-slate-700 bg-slate-900`}>
            {rule.active ? <Pause className="h-3.5 w-3.5" /> : <RefreshCw className="h-3.5 w-3.5" />}
            {rule.active ? "Pause" : "Resume"}
          </button>
          <button type="button" disabled={busy} onClick={onDelete} aria-label="Delete paper rule" className={`${BUTTON} border border-slate-700 bg-slate-900`}>
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
      {!rule.active && open.length > 0 && (
        <p className="mt-1 text-[11px] text-slate-400">Paused rules open nothing new. The open trade still runs to its exit.</p>
      )}

      {open.map((t) => (
        <div key={t.id} className="mt-2 rounded border border-slate-800 bg-[#111827] p-2 text-xs text-slate-300">
          <div className="flex flex-wrap justify-between gap-1 font-semibold">
            <span>Open: {formatShortExpiry(t.expiry)} expiry, {t.quantity} qty, {t.credit.toFixed(2)} points premium</span>
            <span>{t.open_pnl == null ? "Not priced yet" : money(t.open_pnl)}</span>
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            {t.legs.map((l) => `${l.side === "SELL" ? "Sold" : "Bought"} ${l.strike} ${l.option_type} at ${l.entry_price}`).join(" · ")}
            {t.marked_at && ` · Prices from ${formatIstShort(t.marked_at)}`}
          </div>
        </div>
      ))}

      {closed.length > 0 && (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full whitespace-nowrap text-xs">
            <thead className="text-left text-slate-400">
              <tr>
                <th className={TH}>Expiry</th>
                <th className={TH}>Closed by</th>
                <th className={`${TH} text-right`}>Paper result</th>
                <th className={`${TH} text-right`}>Test result</th>
              </tr>
            </thead>
            <tbody className="text-slate-300">
              {closed.map((t) => (
                <tr key={t.id}>
                  <td className="px-2 py-1">{t.expiry}</td>
                  <td className="px-2 py-1">{t.exit_reason}</td>
                  <td className="px-2 py-1 text-right">{money(t.net_pnl ?? 0)}</td>
                  <td className="px-2 py-1 text-right">{t.tested_pnl == null ? "No trade" : money(t.tested_pnl)}</td>
                </tr>
              ))}
              <tr className="border-t border-slate-800 font-semibold">
                <td className="px-2 py-1" colSpan={2}>Total</td>
                <td className="px-2 py-1 text-right">{money(rule.net_pnl)}</td>
                <td />
              </tr>
            </tbody>
          </table>
        </div>
      )}

      {rule.log.length > 0 ? (
        <details className="mt-2" open={closed.length === 0}>
          <summary className="cursor-pointer text-xs font-semibold text-slate-200">What it did</summary>
          <ul className="mt-1 max-h-48 space-y-1 overflow-auto text-[11px] text-slate-300">
            {rule.log.map((l) => (
              <li key={`${l.at}-${l.message}`} className={l.kind === "PROBLEM" ? "text-amber-300" : ""}>
                <span className="text-slate-400">{formatIstShort(l.at)}</span> {l.message}
              </li>
            ))}
          </ul>
        </details>
      ) : (
        <p className="mt-2 text-[11px] text-slate-400">
          Waiting for the next entry day, {rule.rule.days_before_expiry} trading day{rule.rule.days_before_expiry === 1 ? "" : "s"} before an expiry.
        </p>
      )}
    </article>
  );
}
