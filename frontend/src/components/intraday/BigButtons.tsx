"use client";

import { ArrowDown, ArrowLeftRight, ArrowUp, LogOut, Settings2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { BUTTON, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { accountSizes, copyingAccounts } from "@/lib/accounts";
import { exitAllIntraday, openIntradaySet, wasRefused } from "@/lib/api/client";
import type { IntradayState } from "@/lib/api/types";
import { formatInr } from "@/lib/format";
import { clockText, isOpenTrade, ruleTime } from "@/lib/intraday";
import type { LevelButton } from "@/lib/intradayLevels";
import { type Chain, type ChosenLeg, type Direction, chooseLegs, legsOf, legsText, netPremium } from "@/lib/intradayPlan";
import { useAccountsStore } from "@/stores/accountsStore";
import { useIntradayStore } from "@/stores/intradayStore";
import { useRiskStore } from "@/stores/riskStore";
import { useUiStore } from "@/stores/uiStore";
import { ConfigureWindow } from "./ConfigureWindow";
import { LevelsList } from "./LevelsList";
import { LevelsWindow } from "./LevelsWindow";

const DIRECTIONS = ["UP", "DOWN", "SIDEWAYS"] as const;
const LOOK = {
  UP: { icon: ArrowUp, style: "bg-emerald-700 hover:bg-emerald-600" },
  DOWN: { icon: ArrowDown, style: "bg-rose-700 hover:bg-rose-600" },
  SIDEWAYS: { icon: ArrowLeftRight, style: "bg-blue-700 hover:bg-blue-600" },
};
const BIG =
  "flex min-h-24 flex-col items-center justify-center gap-1 rounded-xl px-2 text-base font-extrabold tracking-wide disabled:opacity-40 sm:text-lg";

const choicesText = (c: { legs: ChosenLeg[]; problem: string | null } | undefined) => (c && !c.problem ? legsText(c.legs) : null);

/** UP, DOWN, SIDEWAYS and EXIT ALL. */
export function BigButtons({ data, chain, symbol, spot, lotSize, expiry, blocked }: {
  data: IntradayState;
  symbol: string;
  spot: number;
  chain: Chain;
  lotSize: number;
  expiry: string;
  /** Why nothing new can be opened now. EXIT ALL works in any case. */
  blocked: string | null;
}) {
  const { load, put, choose } = useIntradayStore();
  const mode = useRiskStore((s) => s.executionMode);
  const accounts = useAccountsStore((s) => s.accounts);
  const [boosted, setBoosted] = useState(false);
  const [matching, setMatching] = useState(false);
  const [armed, setArmed] = useState<string | null>(null); // the exact order shown for a second tap
  const [busy, setBusy] = useState<Direction | "EXIT" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [configuring, setConfiguring] = useState(false);
  const [setting, setSetting] = useState<LevelButton | null>(null);
  const atmBasis = useUiStore((s) => s.atmBasis);
  // Sent again after a lost answer, the same press must stay the same trade.
  const unanswered = useRef<{ order: string; id: string } | null>(null);

  const { buttons, rules } = data;
  const plan = buttons.plans.find((p) => p.id === buttons.active) ?? null;
  const real = mode === "DHAN_LIVE";
  const boost = boosted ? buttons.boost : 1;
  const canMatch = plan?.legs.some((l) => l.premium) ?? false;
  const matchPremium = matching && canMatch;
  const choices = useMemo(
    () => (plan ? DIRECTIONS.map((press) => ({ press, ...chooseLegs(legsOf(plan, press), chain, { boost, matchPremium }) })) : []),
    [plan, chain, boost, matchPremium]
  );
  const wanted = choices.flatMap((c) => c.legs.map((l) => l.contractId)).join("|");
  useEffect(() => choose(wanted ? wanted.split("|") : []), [choose, wanted]);
  // A question that was not answered is no longer about what the person has in mind.
  useEffect(() => {
    if (!armed) return;
    const timer = setTimeout(() => setArmed(null), 15_000);
    return () => clearTimeout(timer);
  }, [armed]);

  const copyTo = copyingAccounts(accounts, mode);
  const open = data.trades.filter((t) => isOpenTrade(t) && t.trading_mode === mode);
  const waitingEntry = data.levels.some((l) => l.status === "WAITING" && l.kind === "ENTRY" && l.trades && l.trading_mode === mode);
  const closesAt = real && !rules.real ? null : ruleTime(rules, "CLOSE_AT", expiry);
  const orderOf = (c: (typeof choices)[number]) =>
    JSON.stringify([c.press, mode, buttons.product_type, copyTo.map((a) => a.id), c.legs.map((l) => [l.contractId, l.side, l.lots])]);
  const asked = choices.find((c) => armed !== null && orderOf(c) === armed);

  const press = async (c: (typeof choices)[number]) => {
    if (busy || blocked || c.problem || (mode !== "PAPER_LIVE" && mode !== "DHAN_LIVE")) return;
    const order = orderOf(c);
    setProblem(null);
    if (real && !buttons.one_tap && armed !== order) return setArmed(order);
    setBusy(c.press);
    if (unanswered.current?.order !== order) unanswered.current = { order, id: crypto.randomUUID() };
    try {
      const done = await openIntradaySet({
        id: unanswered.current.id,
        name: c.press,
        trading_mode: mode,
        product_type: buttons.product_type,
        account_ids: copyTo.map((a) => a.id),
        legs: c.legs.map((l) => ({ id: l.id, contract_id: l.contractId, side: l.side, lots: l.lots })),
      });
      unanswered.current = null;
      put(...done.trades);
      setProblem(done.problem ?? null);
    } catch (err) {
      if (wasRefused(err)) unanswered.current = null;
      setProblem(errorText(err));
    } finally {
      void load(); // whatever the answer was, the list says what is really open
      setArmed(null);
      setBusy(null);
    }
  };
  const exitAll = async () => {
    if (busy || (mode !== "PAPER_LIVE" && mode !== "DHAN_LIVE")) return;
    setProblem(null);
    if (real && !buttons.one_tap && armed !== "EXIT") return setArmed("EXIT");
    setBusy("EXIT");
    try {
      const done = await exitAllIntraday(mode);
      put(...done.trades);
      setProblem(done.problem ?? null);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      void load();
      setArmed(null);
      setBusy(null);
    }
  };

  const check = (label: string, on: boolean, set: (on: boolean) => void, disabled: boolean, title: string) => (
    <label title={title} className={`flex min-h-10 items-center gap-2 text-sm font-semibold ${disabled ? "text-slate-500" : "cursor-pointer text-slate-100"}`}>
      <input type="checkbox" className="h-4 w-4 accent-blue-500" checked={on && !disabled} disabled={disabled} onChange={(e) => set(e.target.checked)} />
      {label}
    </label>
  );

  return (
    <div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="group" aria-label="Trade">
        {DIRECTIONS.map((press_) => {
          const c = choices.find((x) => x.press === press_);
          const { icon: Icon, style } = LOOK[press_];
          const asking = asked?.press === press_;
          return (
            <button
              key={press_}
              type="button"
              disabled={busy !== null || blocked !== null || !c || c.problem !== null}
              title={c?.problem ?? undefined}
              onClick={() => c && void press(c)}
              className={`${BIG} text-white ${style} ${asking ? "ring-2 ring-white" : ""}`}
            >
              <Icon className="h-6 w-6" aria-hidden />
              {busy === press_ ? "Sending…" : asking ? "Tap again" : press_}
            </button>
          );
        })}
        <button
          type="button"
          disabled={busy !== null || (open.length === 0 && !waitingEntry)}
          onClick={() => void exitAll()}
          className={`${BIG} bg-slate-100 text-slate-900 hover:bg-white ${armed === "EXIT" ? "ring-2 ring-rose-500" : ""}`}
        >
          <LogOut className="h-6 w-6" aria-hidden />
          {busy === "EXIT" ? "Closing…" : armed === "EXIT" ? "Tap again" : "EXIT ALL"}
        </button>
      </div>

      {(asked || armed === "EXIT") && (
        <p role="alert" className="mt-2 rounded-lg border border-rose-500/50 bg-rose-950/40 p-2.5 text-xs text-slate-100">
          <b>Real money.</b>{" "}
          {asked ? `${legsText(asked.legs)}. Tap ${asked.press} again to send it.` : "Tap EXIT ALL again to close every real trade from this page. Nothing will open at a level after that."}
        </p>
      )}
      {problem && (
        <p role="alert" className="mt-2 rounded-lg border border-rose-500/60 bg-rose-950/50 p-3 text-sm font-semibold text-rose-200">
          {problem}
        </p>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-x-5 gap-y-1">
        {check(`Boost power ×${buttons.boost}`, boosted, setBoosted, !plan, `Trades ${buttons.boost} times the lots`)}
        {check(
          "Match premium",
          matching,
          setMatching,
          !canMatch,
          canMatch ? "Takes the strikes that cost what you entered in Configure" : "Enter a premium for a leg in Configure first"
        )}
        <button type="button" className={`${plan ? QUIET_BUTTON : `${BUTTON} bg-blue-600 hover:bg-blue-500`} ml-auto min-h-10`} onClick={() => setConfiguring(true)}>
          <Settings2 className="h-4 w-4" /> Configure
        </button>
      </div>

      {blocked && <p className="mt-2 text-xs text-amber-300">{blocked}</p>}
      {!plan ? (
        <p className="mt-2 text-xs text-slate-300">Press Configure and choose the strategy that these buttons should trade.</p>
      ) : (
        <dl aria-label="What the buttons do now" className="mt-2 divide-y divide-slate-800 border-t border-slate-800 text-xs">
          {choices.map((c) => {
            const net = c.legs.every((l) => l.price > 0) ? netPremium(c.legs, lotSize) : null;
            return (
              <div key={c.press} className="flex flex-wrap items-baseline gap-x-3 py-1.5">
                <dt className="w-20 shrink-0 font-bold text-slate-300">{c.press}</dt>
                <dd className="min-w-0 flex-1 text-slate-200">
                  {c.problem ? <span className="text-amber-300">{c.problem}</span> : legsText(c.legs)}
                </dd>
                {!c.problem && net !== null && (
                  <dd className="text-right tabular-nums text-slate-400">
                    {net >= 0 ? "brings in" : "costs"} about {formatInr(Math.abs(net), 0)}
                  </dd>
                )}
              </div>
            );
          })}
        </dl>
      )}
      {plan && (
        <p className="mt-1 text-[11px] text-slate-400">
          {plan.name}, {buttons.product_type === "MARGIN" ? "NRML" : "MIS"}. Bought options go first, then the sold ones.{" "}
          {closesAt ? `Closes by itself at ${clockText(closesAt)}.` : !real && "Does not close by itself."}
          {copyTo.length > 0 && ` Also placed for ${accountSizes(copyTo)}, and closed with it.`}
        </p>
      )}
      {plan && real && !closesAt && (
        <p className="mt-1 text-xs text-amber-300">
          Real trades do not close by themselves now.{!rules.real && " To change that, open Rules and switch on “Use these rules for real money too”."}
        </p>
      )}
      <LevelsList levels={data.levels} symbol={symbol} spot={spot} mode={mode} boost={buttons.boost} onSet={setSetting} />
      {setting && (mode === "PAPER_LIVE" || mode === "DHAN_LIVE") && (
        <LevelsWindow
          button={setting}
          symbol={symbol}
          spot={spot}
          mode={mode}
          levels={data.levels}
          about={choicesText(choices.find((c) => c.press === setting))}
          setup={{ expiry, boost: boosted, match_premium: matchPremium, atm_basis: atmBasis, account_ids: copyTo.map((a) => a.id) }}
          onClose={() => setSetting(null)}
        />
      )}
      {configuring && <ConfigureWindow buttons={buttons} chain={chain} onClose={() => setConfiguring(false)} />}
    </div>
  );
}
