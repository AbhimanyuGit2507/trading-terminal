"use client";

import { ArrowDown, ArrowLeftRight, ArrowUp, LogOut, Settings2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { BUTTON, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { accountSizes, copyingAccounts } from "@/lib/accounts";
import { exitAllIntraday, pressIntraday, setIntradayMode, wasRefused } from "@/lib/api/client";
import type { IntradayPress, IntradayRunKey, IntradayState, ReadyPlan } from "@/lib/api/types";
import { formatInr } from "@/lib/format";
import { clockText, isOpenTrade, ruleTime } from "@/lib/intraday";
import type { Chain, Direction } from "@/lib/intradayPlan";
import { currentRun, openRuns } from "@/lib/intradayRuns";
import { useAccountsStore } from "@/stores/accountsStore";
import { useIntradayStore } from "@/stores/intradayStore";
import { useRiskStore } from "@/stores/riskStore";
import { useDhanSync } from "@/stores/syncStore";
import { useUiStore } from "@/stores/uiStore";
import { ConfigureWindow } from "./ConfigureWindow";
import { MarkerSlider } from "./MarkerSlider";
import { ModeSelect } from "./ModeSelect";
import { OverallLimits } from "./OverallLimits";
import { RunningList } from "./RunningList";
import { SwitchWindow } from "./SwitchWindow";
import { useReady } from "./useReady";

const DIRECTIONS = ["UP", "DOWN", "SIDEWAYS"] as const;
const LOOK = {
  UP: { icon: ArrowUp, style: "bg-emerald-700 hover:bg-emerald-600" },
  DOWN: { icon: ArrowDown, style: "bg-rose-700 hover:bg-rose-600" },
  SIDEWAYS: { icon: ArrowLeftRight, style: "bg-blue-700 hover:bg-blue-600" },
};
const BIG =
  "flex min-h-20 w-full flex-col items-center justify-center gap-1 rounded-xl px-2 text-base font-extrabold tracking-wide disabled:opacity-40 sm:text-lg";

function ReadyLine({ name, plan, problem }: { name: Direction; plan: ReadyPlan | undefined; problem: string | null }) {
  const text = plan?.text ?? problem ?? "Working it out…";
  const wait = plan?.decision === "WAIT" || plan?.decision === "FAST";
  return (
    <div className="flex flex-wrap gap-x-3 py-1.5">
      <dt className="w-20 shrink-0 font-bold text-slate-300">{name}</dt>
      <dd className="min-w-0 flex-1 basis-56 text-slate-200">
        <span className={!plan ? "text-slate-400" : !plan.possible ? "text-slate-400" : wait ? "text-amber-200" : ""}>{text}</span>
        {plan?.notes?.map((n) => (
          <span key={n} className="block text-amber-300">
            {n}
          </span>
        ))}
        {plan?.margin != null && (
          <span className={`block text-[11px] ${plan.enough === false ? "font-semibold text-rose-300" : "text-slate-400"}`}>
            Margin about {formatInr(plan.margin, 0)}
            {plan.enough === false && ", more than you have free"}
            {plan.enough === true && ", you have enough"}
          </span>
        )}
      </dd>
    </div>
  );
}

/** The strategy, its slider, and UP, DOWN, SIDEWAYS and EXIT ALL. */
export function BigButtons({ data, chain, symbol, spot, expiry, live, blocked }: {
  data: IntradayState;
  symbol: string;
  spot: number;
  chain: Chain;
  expiry: string;
  live: boolean;
  /** Why nothing new can be opened now. EXIT ALL works in any case. */
  blocked: string | null;
}) {
  const { load, put, choose, took } = useIntradayStore();
  const mode = useRiskStore((s) => s.executionMode);
  const accounts = useAccountsStore((s) => s.accounts);
  const atmBasis = useUiStore((s) => s.atmBasis);
  const [boosted, setBoosted] = useState(false);
  const [matching, setMatching] = useState(true);
  const [armed, setArmed] = useState<Direction | "EXIT" | null>(null); // shown for a second tap
  const [busy, setBusy] = useState<Direction | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [configuring, setConfiguring] = useState(false);
  const [switched, setSwitched] = useState<string | null>(null); // the strategy that was left running
  // Sent again after a lost answer, the same press must stay the same trade.
  const unanswered = useRef<{ order: string; id: string } | null>(null);

  const { buttons, rules } = data;
  const plan = buttons.plans.find((p) => p.id === buttons.active) ?? null;
  const real = mode === "DHAN_LIVE";
  const tradingMode = mode === "PAPER_LIVE" || mode === "DHAN_LIVE" ? mode : null;
  const linked = { UP: plan?.legs.filter((l) => l.up).length ?? 0, DOWN: plan?.legs.filter((l) => l.down).length ?? 0 };
  const canBoost = linked.UP === 1 || linked.DOWN === 1;
  const boost = boosted && canBoost;
  const canMatch = plan?.legs.some((l) => l.side === "SELL") ?? false;
  const copyTo = copyingAccounts(accounts, mode);
  const where: IntradayRunKey | null =
    tradingMode && expiry ? { trading_mode: tradingMode, symbol, expiry, atm_basis: atmBasis, account_ids: copyTo.map((a) => a.id) } : null;
  const run = currentRun(data.runs, { symbol, expiry, mode });
  const runs = openRuns(data.runs, mode);
  const runModeNow = run?.mode ?? buttons.mode;
  const sync = useDhanSync(real && runs.length > 0);

  const open = data.trades.filter((t) => isOpenTrade(t) && t.trading_mode === mode);
  const version = [buttons.active, JSON.stringify(plan?.legs), ...data.runs.map((r) => `${r.id}${r.follows}`), ...open.map((t) => `${t.id}${t.open_lots}`)].join();
  const { ready, problem: notReady } = useReady(plan && where ? { ...where, boost, match_premium: matching } : null, live, version);
  const wanted = ready ? DIRECTIONS.flatMap((d) => ready.plans[d]?.legs.map((l) => l.contract_id) ?? []).join("|") : "";
  useEffect(() => choose(wanted ? wanted.split("|") : []), [choose, wanted]);
  // A question that was not answered is no longer about what the person has in mind.
  useEffect(() => {
    if (!armed) return;
    const timer = setTimeout(() => setArmed(null), 15_000);
    return () => clearTimeout(timer);
  }, [armed]);
  useEffect(() => setArmed(null), [mode, symbol, expiry, buttons.active, boost, matching]);
  // While an order works its way, the list shows each step.
  useEffect(() => {
    if (!busy && !leaving) return;
    const timer = setInterval(() => void load(), 1000);
    return () => clearInterval(timer);
  }, [busy, leaving, load]);

  const waitingEntry = data.levels.some((l) => ["WAITING", "ASKING"].includes(l.status) && l.kind === "ENTRY" && l.trading_mode === mode);
  const closesAt = real && !rules.real ? null : ruleTime(rules, "CLOSE_AT", expiry);

  const press = async (button: Direction) => {
    if (busy || blocked || !where) return;
    setProblem(null);
    if (real && !buttons.one_tap && armed !== button) return setArmed(button);
    setArmed(null);
    setBusy(button);
    const what: Omit<IntradayPress, "id"> = { ...where, button, boost: boost && button !== "SIDEWAYS", match_premium: matching };
    const order = JSON.stringify([what, buttons.active]);
    if (unanswered.current?.order !== order) unanswered.current = { order, id: crypto.randomUUID() };
    try {
      const done = await pressIntraday({ ...what, id: unanswered.current.id });
      unanswered.current = null;
      put(...done.trades);
      setProblem(done.problem ?? null);
    } catch (err) {
      if (wasRefused(err)) unanswered.current = null;
      setProblem(errorText(err));
    } finally {
      void load(); // whatever the answer was, the list says what is really open
      setBusy(null);
    }
  };
  // Also works while a button is still trading: what has not filled is then withdrawn.
  const exitAll = async () => {
    if (leaving || !tradingMode) return;
    setProblem(null);
    if (real && !buttons.one_tap && armed !== "EXIT") return setArmed("EXIT");
    setArmed(null);
    setLeaving(true);
    try {
      const done = await exitAllIntraday(tradingMode);
      put(...done.trades);
      setProblem(done.problem ?? null);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      void load();
      setLeaving(false);
    }
  };

  const check = (label: string, on: boolean, set: (on: boolean) => void, disabled: boolean, title: string) => (
    <label title={title} className={`flex min-h-10 items-center gap-2 text-sm font-semibold ${disabled ? "text-slate-500" : "cursor-pointer text-slate-100"}`}>
      <input type="checkbox" className="h-4 w-4 accent-blue-500" checked={on && !disabled} disabled={disabled} onChange={(e) => set(e.target.checked)} />
      {label}
    </label>
  );
  const old = switched ? data.runs.find((r) => r.id === switched && r.open) : undefined;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 border-t border-slate-800 pt-3">
        <p className="min-w-0 flex-1 basis-40 truncate text-sm text-slate-300">
          Strategy: <b className="text-slate-100">{plan?.name ?? "none chosen"}</b>
        </p>
        {plan && where && (
          <ModeSelect
            name={plan.name}
            mode={runModeNow}
            real={real}
            asks={run?.asks ?? false}
            onChange={async (m) => took(await setIntradayMode(where, m))}
          />
        )}
        <button type="button" className={`${plan ? QUIET_BUTTON : `${BUTTON} bg-blue-600 hover:bg-blue-500`} min-h-9`} onClick={() => setConfiguring(true)}>
          <Settings2 className="h-4 w-4" /> Configure
        </button>
      </div>

      <RunningList runs={runs} trades={data.trades} sync={sync} shownAbove={plan ? run?.id : undefined} />

      {plan && where && (
        <MarkerSlider
          key={`${run?.id ?? buttons.active}|${symbol}|${mode}`}
          where={where}
          run={run}
          mode={runModeNow}
          asks={run?.asks ?? false}
          spot={spot}
          levels={data.levels}
          boost={boost}
          matchPremium={matching}
          canEnter={{ UP: linked.UP > 0, DOWN: linked.DOWN > 0 }}
        />
      )}

      <div>
        <div className="grid grid-cols-3 gap-2" role="group" aria-label="Trade">
          {DIRECTIONS.map((name) => {
            const { icon: Icon, style } = LOOK[name];
            return (
              <button
                key={name}
                type="button"
                disabled={busy !== null || leaving || blocked !== null || !plan}
                onClick={() => void press(name)}
                className={`${BIG} text-white ${style} ${armed === name ? "ring-2 ring-white" : ""}`}
              >
                <Icon className="h-6 w-6" aria-hidden />
                {busy === name ? "Working…" : armed === name ? "Tap again" : name}
              </button>
            );
          })}
        </div>
        <button
          type="button"
          disabled={leaving || (open.length === 0 && !waitingEntry && !busy)}
          onClick={() => void exitAll()}
          className={`${BIG} mt-4 !min-h-12 !flex-row bg-slate-100 text-slate-900 hover:bg-white ${armed === "EXIT" ? "ring-2 ring-rose-500" : ""}`}
        >
          <LogOut className="h-5 w-5" aria-hidden />
          {leaving ? "Closing…" : armed === "EXIT" ? "Tap again" : "EXIT ALL"}
        </button>
      </div>

      {armed && (
        <p role="alert" className="rounded-lg border border-rose-500/50 bg-rose-950/40 p-2.5 text-xs text-slate-100">
          <b>Real money.</b>{" "}
          {armed === "EXIT"
            ? "Tap EXIT ALL again to close every real trade from this page. Nothing will open at a level after that."
            : `${ready?.plans[armed]?.text ?? armed}. Tap ${armed} again to send it.`}
        </p>
      )}
      {problem && (
        <p role="alert" className="rounded-lg border border-rose-500/60 bg-rose-950/50 p-3 text-sm font-semibold text-rose-200">
          {problem}
        </p>
      )}

      <div>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-1">
          {check("Boost", boosted, setBoosted, !canBoost, canBoost ? "Adds the opposite option at the money. Together they move like a future." : "Needs a strategy with exactly one leg on UP or on DOWN")}
          {check(
            "Match premium",
            matching,
            setMatching,
            !canMatch,
            canMatch ? "When one side runs and you add the other, its sold option is the first strike that costs more than the running one" : "Only for strategies that sell an option"
          )}
        </div>
        {boost && (
          <p className="text-xs text-amber-300">
            Boost: UP and DOWN also trade the opposite option at the money. Together they move like a future, and the loss has no limit.
          </p>
        )}
      </div>

      {blocked && <p className="text-xs text-amber-300">{blocked}</p>}
      {!plan ? (
        <p className="text-xs text-slate-300">Press Configure and choose the strategy that these buttons should trade.</p>
      ) : (
        <dl aria-label="What the buttons do now" className="divide-y divide-slate-800 border-t border-slate-800 text-xs">
          {DIRECTIONS.map((name) => (
            <ReadyLine key={name} name={name} plan={ready?.plans[name]} problem={notReady} />
          ))}
        </dl>
      )}
      {plan && (
        <p className="text-[11px] text-slate-400">
          {buttons.product_type === "MARGIN" ? "NRML" : "MIS"}. Orders start in the middle of the gap and go to the other side in steps. Bought
          options go first, then the sold ones. {closesAt ? `Closes by itself at ${clockText(closesAt)}.` : !real && "Does not close by itself."}
          {copyTo.length > 0 && ` Also placed for ${accountSizes(copyTo)}, and closed with it.`}
        </p>
      )}
      {plan && real && !closesAt && (
        <p className="text-xs text-amber-300">
          Real trades do not close at a set time now.{!rules.real && " To change that, open Rules and switch on “Use these rules for real money too”."}
        </p>
      )}
      {tradingMode && <OverallLimits levels={data.levels} symbol={symbol} spot={spot} mode={tradingMode} />}
      {configuring && (
        <ConfigureWindow
          buttons={buttons}
          chain={chain}
          onClose={() => setConfiguring(false)}
          onChanged={() => {
            if (run?.open) setSwitched(run.id);
            void load();
          }}
        />
      )}
      {old && plan && old.plan_id !== plan.id && <SwitchWindow run={old} trades={data.trades} plan={plan} chain={chain} onClose={() => setSwitched(null)} />}
    </div>
  );
}
