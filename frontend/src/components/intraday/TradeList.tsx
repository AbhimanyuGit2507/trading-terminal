"use client";

import { useState } from "react";
import { BUTTON, CARD, FIELD, Problem, QUIET_BUTTON, errorText, money } from "@/components/ui/panel";
import { Slippage } from "@/components/ui/Slippage";
import { SyncTag } from "@/components/ui/SyncTag";
import { copiesText, hasCopyProblem } from "@/lib/accounts";
import { changeIntradayTrade, changeIntradayWorking, closeIntradayTrade, exitAllIntraday, keepIntradayTrade } from "@/lib/api/client";
import type { IntradayRun, IntradayTrade, IntradayTradeUpdate } from "@/lib/api/types";
import { contractSync } from "@/lib/dhanSync";
import { getIstDateStr } from "@/lib/format";
import { type TradeSet, exitRange, exitsText, inSets, isOpenTrade, istClock, resultAt, statusText, totalPnl } from "@/lib/intraday";
import { showPrice } from "@/lib/prices";
import { useIntradayStore } from "@/stores/intradayStore";
import { useDhanSync } from "@/stores/syncStore";
import { PriceExits } from "./PriceExits";

type Run = (work: () => Promise<IntradayTrade>) => Promise<boolean>;

function ExitsForm({ trade, busy, run, onDone }: { trade: IntradayTrade; busy: boolean; run: Run; onDone: () => void }) {
  const [before] = useState(trade);
  const [auto, setAuto] = useState(trade.auto_exit);
  const [time, setTime] = useState(() => istClock(trade.exit_at));
  const [stop, setStop] = useState(trade.stop_price ?? null);
  const [target, setTarget] = useState(trade.target_price ?? null);
  const [trail, setTrail] = useState(trade.trail_by ?? null);
  const [follows, setFollows] = useState(trade.follows_rules ?? false);
  const expiresToday = trade.contract_id.includes(getIstDateStr(new Date().toISOString()));

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    // Only what was changed here: a trailing stop may have moved while this was open.
    const req: IntradayTradeUpdate = {};
    if (auto !== before.auto_exit) req.auto_exit = auto;
    if (auto && time !== istClock(before.exit_at)) req.exit_time = time;
    if (stop !== (before.stop_price ?? null)) req.stop_price = stop;
    if (target !== (before.target_price ?? null)) req.target_price = target;
    if (trail !== (before.trail_by ?? null)) req.trail_by = trail;
    if (follows !== (before.follows_rules ?? false)) req.follows_rules = follows;
    if (Object.keys(req).length === 0 || (await run(() => changeIntradayTrade(trade.id, req)))) onDone();
  };

  return (
    <form
      onSubmit={(e) => void save(e)}
      aria-label={`Exits of ${trade.name}`}
      className="mt-2 rounded-lg border border-slate-700 bg-slate-900 p-3"
    >
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex min-h-9 cursor-pointer items-center gap-2 text-xs font-semibold text-slate-200">
          <input
            type="checkbox"
            className="h-4 w-4 accent-blue-500"
            checked={auto}
            disabled={busy}
            onChange={(e) => setAuto(e.target.checked)}
          />
          Close by itself at
        </label>
        <input
          type="time"
          aria-label={`Exit time of ${trade.name}`}
          className={FIELD}
          {...exitRange(expiresToday)}
          required={auto}
          value={time}
          disabled={busy || !auto}
          onChange={(e) => setTime(e.target.value)}
        />
      </div>
      <PriceExits
        stop={stop}
        target={target}
        trail={trail}
        onStop={setStop}
        onTarget={setTarget}
        onTrail={setTrail}
        disabled={busy}
      />
      <label className="mt-3 flex min-h-9 cursor-pointer items-center gap-2 text-xs font-semibold text-slate-200">
        <input type="checkbox" className="h-4 w-4 accent-blue-500" checked={follows} disabled={busy} onChange={(e) => setFollows(e.target.checked)} />
        Also close by my loss and profit rules
      </label>
      <div className="mt-3 flex gap-2">
        <button type="submit" disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          {busy ? "Saving…" : "Save exits"}
        </button>
        <button type="button" onClick={onDone} className={QUIET_BUTTON}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** An order that is still changing its price, with the two things one can do about it. */
function Working({ trade }: { trade: IntradayTrade }) {
  const { took, load } = useIntradayStore();
  const [asked, setAsked] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const work = trade.working!;
  const act = async (what: "FILL" | "CANCEL") => {
    setAsked(true);
    setProblem(null);
    try {
      took(await changeIntradayWorking(trade.id, what));
    } catch (err) {
      setProblem(errorText(err));
      setAsked(false);
      void load();
    }
  };
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-sky-500/40 bg-sky-950/40 px-2.5 py-2 text-xs text-sky-100">
      <span className="min-w-0 flex-1 basis-44">
        {asked ? "Doing it…" : work.waiting ? "Waiting a few seconds: the gap is wide" : `Working: ₹${work.price.toFixed(2)}, step ${work.step} of ${work.steps}`}
      </span>
      <button type="button" disabled={asked} className={QUIET_BUTTON} onClick={() => void act("FILL")} title="Take the market price at once">
        Fill now
      </button>
      <button type="button" disabled={asked} className={QUIET_BUTTON} onClick={() => void act("CANCEL")}>
        Cancel
      </button>
      <Problem text={problem} />
    </div>
  );
}

function OpenTrade({ trade }: { trade: IntradayTrade }) {
  const put = useIntradayStore((s) => s.put);
  const { load, took } = useIntradayStore();
  const sync = useDhanSync(trade.trading_mode === "DHAN_LIVE");
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const real = trade.trading_mode === "DHAN_LIVE";
  const label = real && trade.status !== "FAILED" ? (trade.status === "OPENING" ? { status: "SENDING" as const, detail: "" } : contractSync(sync, trade.contract_id)) : null;
  const copies = copiesText(trade.accounts);
  const exits = exitsText(trade);
  const lots = trade.open_lots || trade.lots;
  const half = trade.status === "OPEN" ? Math.floor(trade.open_lots / 2) : 0;
  const entry = trade.entry_price ?? null;
  // Offered once the trade is ahead and its stop would still give some of the money back.
  const canProtect =
    trade.status === "OPEN" &&
    entry !== null &&
    (trade.pnl ?? 0) > 0 &&
    trade.last_price != null &&
    resultAt(trade.side, entry, trade.last_price, 1) > 0.05 &&
    (trade.stop_price == null || resultAt(trade.side, entry, trade.stop_price, 1) < 0);

  const run: Run = async (work) => {
    setBusy(true);
    setProblem(null);
    try {
      put(await work());
      return true;
    } catch (err) {
      setProblem(errorText(err));
      void load();
      return false;
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="py-3">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-sm font-bold text-slate-100">
            {trade.side === "BUY" ? "Bought" : "Sold"} {trade.name}
            <span
              className={`rounded px-1.5 py-0.5 text-[11px] font-semibold ${real ? "bg-rose-600 text-white" : "bg-blue-600 text-white"}`}
            >
              {real ? "Real" : "Paper"}
            </span>
            {label && <SyncTag {...label} />}
          </div>
          <div className="mt-0.5 text-xs text-slate-300">
            {lots} lot{lots === 1 ? "" : "s"} at {showPrice(trade.entry_price)}, now {showPrice(trade.last_price)}.{" "}
            {statusText(trade)}.
          </div>
          {exits && <div className="mt-0.5 text-xs text-slate-300">{exits}.</div>}
        </div>
        <div className="text-right">
          <span className="block text-lg font-bold tabular-nums">{trade.pnl != null ? money(trade.pnl) : <span className="text-slate-400">--</span>}</span>
          <span className="block text-[11px] text-slate-400">
            Slippage <Slippage pct={trade.slippage_pct} />
          </span>
        </div>
      </div>
      {trade.alert && (
        <div role="status" className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/50 bg-amber-950/40 px-2.5 py-2 text-xs text-amber-100">
          <span className="min-w-0 flex-1 basis-44 font-semibold">{trade.alert.text}</span>
          {trade.alert.state === "ASKING" && (
            <button type="button" className={QUIET_BUTTON} disabled={busy} onClick={() => void keepIntradayTrade(trade.id).then(took, (err) => setProblem(errorText(err)))}>
              Keep it
            </button>
          )}
        </div>
      )}
      {trade.working && <Working trade={trade} />}
      {editing ? (
        <ExitsForm trade={trade} busy={busy} run={run} onDone={() => setEditing(false)} />
      ) : (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          {trade.status !== "COPIES" && (
            <button type="button" className={QUIET_BUTTON} disabled={busy} onClick={() => setEditing(true)}>
              Change exits
            </button>
          )}
          {canProtect && (
            <button
              type="button"
              className={QUIET_BUTTON}
              disabled={busy}
              title="The trade then closes about where it began if the price turns"
              onClick={() => void run(() => changeIntradayTrade(trade.id, { stop_price: entry }))}
            >
              Stop to my price
            </button>
          )}
          {half > 0 && (
            <button
              type="button"
              className={QUIET_BUTTON}
              disabled={busy}
              onClick={() => void run(() => closeIntradayTrade(trade.id, { lots: half, out_of: trade.open_lots }))}
            >
              Close {half} of {trade.open_lots}
            </button>
          )}
          <button
            type="button"
            className={`${BUTTON} ml-auto bg-rose-600 hover:bg-rose-500`}
            disabled={busy}
            onClick={() => void run(() => closeIntradayTrade(trade.id))}
          >
            {busy ? "Working…" : trade.status === "WAITING" ? "Cancel order" : "Close now"}
          </button>
        </div>
      )}
      {trade.message && <p className="mt-2 text-xs text-amber-300">{trade.message}</p>}
      {copies && (
        <p className={`mt-1 text-[11px] ${hasCopyProblem(trade.accounts) ? "text-amber-300" : "text-slate-400"}`}>
          Other accounts: {copies}
        </p>
      )}
      <Problem text={problem} />
    </li>
  );
}

/** The options of one strategy, closed leg by leg here. Its own Exit button is in the list of running strategies. */
function OpenSet({ set }: { set: TradeSet }) {
  const { put, load } = useIntradayStore();
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const first = set.trades[0]!;
  const real = first.trading_mode === "DHAN_LIVE";
  const close = async () => {
    if (real && !asking) return setAsking(true);
    setBusy(true);
    setProblem(null);
    try {
      const done = await exitAllIntraday(first.trading_mode, { set_id: set.id });
      put(...done.trades);
      setProblem(done.problem ?? null);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      void load();
      setAsking(false);
      setBusy(false);
    }
  };
  return (
    <li className="py-3" aria-label={`${set.name}, opened at ${istClock(first.opened_at)}`}>
      <div className="flex items-center justify-between gap-2">
        <div>
          <span className="text-sm font-bold text-slate-100">{set.name}</span>
          <span className={`ml-2 rounded px-1.5 py-0.5 text-[11px] font-semibold text-white ${real ? "bg-rose-600" : "bg-blue-600"}`}>{real ? "Real" : "Paper"}</span>
          <span className="ml-2 text-[11px] text-slate-400">since {istClock(first.opened_at)}</span>
        </div>
        <span className="text-lg font-bold tabular-nums">{set.pnl != null ? money(set.pnl) : <span className="text-slate-400">--</span>}</span>
      </div>
      {!set.run && set.trades.some(isOpenTrade) && set.trades.length > 1 && (
        <button type="button" disabled={busy} onClick={() => void close()} className={`${BUTTON} mt-2 w-full bg-rose-600 hover:bg-rose-500`}>
          {busy ? "Closing…" : asking ? `Yes, close the real ${set.name}` : `Close all of ${set.name}`}
        </button>
      )}
      <Problem text={problem} />
      <ul className="mt-1 divide-y divide-slate-800/60 border-l-2 border-slate-700 pl-3">
        {set.trades.map((t) =>
          isOpenTrade(t) ? (
            <OpenTrade key={t.id} trade={t} />
          ) : (
            <li key={t.id} className="flex justify-between gap-3 py-2 text-xs text-slate-300">
              <span>
                {t.side === "BUY" ? "Bought" : "Sold"} {t.name} · {statusText(t)}
                {t.slippage_pct != null && (
                  <>
                    , slippage <Slippage pct={t.slippage_pct} />
                  </>
                )}
                {t.message ? `: ${t.message}` : ""}
              </span>
              {t.pnl != null && <span className="font-bold tabular-nums">{money(t.pnl)}</span>}
            </li>
          )
        )}
      </ul>
    </li>
  );
}

function DoneTrade({ trade: t }: { trade: IntradayTrade }) {
  return (
    <li className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-2 text-xs">
      <span className="text-slate-200">
        {t.set_name ? "" : t.trading_mode === "DHAN_LIVE" ? "Real: " : "Paper: "}
        {t.side === "BUY" ? "Bought" : "Sold"} {t.name}
        <span className="text-slate-400">
          {" "}
          · {statusText(t)}
          {t.message ? `: ${t.message}` : ""}
          {t.slippage_pct != null && (
            <>
              , slippage <Slippage pct={t.slippage_pct} />
            </>
          )}
          {t.exit_price != null && `, ${showPrice(t.entry_price)} to ${showPrice(t.exit_price)}`}
        </span>
        {copiesText(t.accounts) && (
          <span className={`block text-[11px] ${hasCopyProblem(t.accounts) ? "text-amber-300" : "text-slate-400"}`}>
            Other accounts: {copiesText(t.accounts)}
          </span>
        )}
      </span>
      <span className="font-bold tabular-nums">
        {t.pnl != null ? money(t.pnl) : t.status === "CLOSED" ? <span className="text-slate-400">See Dhan</span> : null}
      </span>
    </li>
  );
}

function DoneSet({ set }: { set: TradeSet }) {
  const opened = set.trades.filter((t) => t.status !== "FAILED");
  const why = opened.length > 0 ? null : set.trades.find((t) => t.message)?.message;
  const pnl = totalPnl(opened);
  return (
    <li className="py-2 text-xs">
      <details>
        <summary className="cursor-pointer text-slate-200">
          <span className="inline-flex w-[calc(100%-1.25rem)] flex-wrap items-baseline justify-between gap-x-4 align-top">
            <span className="min-w-0">
              <b>{set.name}</b>, {set.trades[0]!.trading_mode === "DHAN_LIVE" ? "real" : "paper"}
              <span className="text-slate-400">
                {" "}
                · {opened.length === 0 ? `Not opened${why ? `: ${why}` : ""}` : `${opened.length} option${opened.length === 1 ? "" : "s"}, opened at ${istClock(set.trades[0]!.opened_at)}`}
              </span>
              {set.trades.some((t) => hasCopyProblem(t.accounts)) && <span className="block text-amber-300">Another account had a problem. Open this to see it.</span>}
            </span>
            {opened.length > 0 && <span className="font-bold tabular-nums">{pnl !== null ? money(pnl) : <span className="text-slate-400">See Dhan</span>}</span>}
          </span>
        </summary>
        <ul className="ml-4 mt-1 divide-y divide-slate-800/60">
          {set.trades.map((t) => (
            <DoneTrade key={t.id} trade={t} />
          ))}
        </ul>
      </details>
    </li>
  );
}

export function TradeList({ trades, runs, mode }: { trades: IntradayTrade[]; runs: IntradayRun[]; mode: string }) {
  const sets = inSets(trades, runs);
  const open = sets.filter((s) => s.trades.some(isOpenTrade));
  const done = sets.filter((s) => !s.trades.some(isOpenTrade));
  const today = totalPnl(trades.filter((t) => t.trading_mode === mode));
  return (
    <section className={CARD} aria-label="My trades from this page">
      <div className="flex items-baseline justify-between">
        <h2 className="text-sm font-bold text-slate-100">Open now</h2>
        {today !== null && (
          <span className="text-xs text-slate-400">
            Today, {mode === "DHAN_LIVE" ? "real" : "paper"}: <b className="tabular-nums">{money(today)}</b>
          </span>
        )}
      </div>
      {open.length === 0 ? (
        <p className="mt-1 text-xs text-slate-400">Nothing is open from this page. Trades from the Builder stay in the Builder.</p>
      ) : (
        <ul className="divide-y divide-slate-800">
          {open.map((s) => (s.name ? <OpenSet key={s.id} set={s} /> : <OpenTrade key={s.id} trade={s.trades[0]!} />))}
        </ul>
      )}
      {done.length > 0 && (
        <>
          <h2 className="mt-3 border-t border-slate-800 pt-3 text-sm font-bold text-slate-100">Finished today</h2>
          <ul className="divide-y divide-slate-800">
            {done.map((set) => (set.name ? <DoneSet key={set.id} set={set} /> : <DoneTrade key={set.id} trade={set.trades[0]!} />))}
          </ul>
        </>
      )}
      <p className="mt-2 text-[11px] text-slate-400">Results are before charges.</p>
    </section>
  );
}
