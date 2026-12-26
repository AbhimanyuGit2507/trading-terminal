"use client";

import { useState } from "react";
import { BUTTON, CARD, FIELD, Problem, QUIET_BUTTON, errorText, money } from "@/components/ui/panel";
import { copiesText, hasCopyProblem } from "@/lib/accounts";
import { changeIntradayTrade, closeIntradayTrade } from "@/lib/api/client";
import type { IntradayTrade, IntradayTradeUpdate } from "@/lib/api/types";
import { getIstDateStr } from "@/lib/format";
import { exitRange, exitsText, isOpenTrade, istClock, resultAt, statusText } from "@/lib/intraday";
import { showPrice } from "@/lib/prices";
import { useIntradayStore } from "@/stores/intradayStore";
import { PriceExits } from "./PriceExits";

type Run = (work: () => Promise<IntradayTrade>) => Promise<boolean>;

const levelOf = (level: { price: number } | { pct: number } | null) => (level && "price" in level ? level.price : null);

function ExitsForm({ trade, busy, run, onDone }: { trade: IntradayTrade; busy: boolean; run: Run; onDone: () => void }) {
  const [before] = useState(trade);
  const [auto, setAuto] = useState(trade.auto_exit);
  const [time, setTime] = useState(() => istClock(trade.exit_at));
  const [stop, setStop] = useState(trade.stop_price ?? null);
  const [target, setTarget] = useState(trade.target_price ?? null);
  const [trail, setTrail] = useState(trade.trail_by ?? null);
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
        onStop={(level) => setStop(levelOf(level))}
        onTarget={(level) => setTarget(levelOf(level))}
        onTrail={setTrail}
        offerPct={false}
        disabled={busy}
      />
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

function OpenTrade({ trade }: { trade: IntradayTrade }) {
  const put = useIntradayStore((s) => s.put);
  const load = useIntradayStore((s) => s.load);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const real = trade.trading_mode === "DHAN_LIVE";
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
          </div>
          <div className="mt-0.5 text-xs text-slate-300">
            {lots} lot{lots === 1 ? "" : "s"} at {showPrice(trade.entry_price)}, now {showPrice(trade.last_price)}.{" "}
            {statusText(trade)}.
          </div>
          {exits && <div className="mt-0.5 text-xs text-slate-300">{exits}.</div>}
        </div>
        <div className="text-right text-lg font-bold tabular-nums">
          {trade.pnl != null ? money(trade.pnl) : <span className="text-slate-400">--</span>}
        </div>
      </div>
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

export function TradeList({ trades }: { trades: IntradayTrade[] }) {
  const open = trades.filter(isOpenTrade);
  const done = trades.filter((t) => !isOpenTrade(t));
  return (
    <section className={CARD} aria-label="My intraday trades">
      <h2 className="text-sm font-bold text-slate-100">Open now</h2>
      {open.length === 0 ? (
        <p className="mt-1 text-xs text-slate-400">Nothing is open from this page. Trades from the Builder stay in the Builder.</p>
      ) : (
        <ul className="divide-y divide-slate-800">
          {open.map((t) => (
            <OpenTrade key={t.id} trade={t} />
          ))}
        </ul>
      )}
      {done.length > 0 && (
        <>
          <h2 className="mt-3 border-t border-slate-800 pt-3 text-sm font-bold text-slate-100">Finished today</h2>
          <ul className="divide-y divide-slate-800">
            {done.map((t) => (
              <li key={t.id} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-2 text-xs">
                <span className="text-slate-200">
                  {t.trading_mode === "DHAN_LIVE" ? "Real" : "Paper"}: {t.side === "BUY" ? "bought" : "sold"} {t.name}
                  <span className="text-slate-400">
                    {" "}
                    · {statusText(t)}
                    {t.message ? `: ${t.message}` : ""}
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
            ))}
          </ul>
        </>
      )}
      <p className="mt-2 text-[11px] text-slate-400">Results are before charges.</p>
    </section>
  );
}
