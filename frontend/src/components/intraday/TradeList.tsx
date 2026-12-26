"use client";

import { useState } from "react";
import { BUTTON, CARD, FIELD, Problem, errorText, money } from "@/components/ui/panel";
import { copiesText } from "@/lib/accounts";
import { changeIntradayTrade, closeIntradayTrade } from "@/lib/api/client";
import type { IntradayTrade } from "@/lib/api/types";
import { EXIT_RANGE, isOpenTrade, istClock, statusText } from "@/lib/intraday";
import { showPrice } from "@/lib/prices";
import { useIntradayStore } from "@/stores/intradayStore";

function OpenTrade({ trade }: { trade: IntradayTrade }) {
  const put = useIntradayStore((s) => s.put);
  const load = useIntradayStore((s) => s.load);
  const [time, setTime] = useState(() => istClock(trade.exit_at));
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const real = trade.trading_mode === "DHAN_LIVE";
  const savedTime = istClock(trade.exit_at);
  const copies = copiesText(trade.accounts);

  const run = async (work: () => Promise<IntradayTrade>) => {
    setBusy(true);
    setProblem(null);
    try {
      put(await work());
    } catch (err) {
      setProblem(errorText(err));
      void load();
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
            {trade.open_lots || trade.lots} lot{(trade.open_lots || trade.lots) === 1 ? "" : "s"} at{" "}
            {showPrice(trade.entry_price)}, now {showPrice(trade.last_price)}. {statusText(trade)}.
          </div>
        </div>
        <div className="text-right text-lg font-bold tabular-nums">
          {trade.pnl != null ? money(trade.pnl) : <span className="text-slate-400">--</span>}
        </div>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <label className="flex min-h-9 cursor-pointer items-center gap-2 text-xs font-semibold text-slate-200">
          <input
            type="checkbox"
            className="h-4 w-4 accent-blue-500"
            checked={trade.auto_exit}
            disabled={busy}
            onChange={(e) => void run(() => changeIntradayTrade(trade.id, { auto_exit: e.target.checked, exit_time: time }))}
          />
          Close by itself at
        </label>
        <input
          type="time"
          aria-label={`Exit time of ${trade.name}`}
          className={FIELD}
          {...EXIT_RANGE}
          value={time}
          disabled={busy}
          onChange={(e) => setTime(e.target.value)}
        />
        {trade.auto_exit && time && time !== savedTime && (
          <button
            type="button"
            className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}
            disabled={busy}
            onClick={() => void run(() => changeIntradayTrade(trade.id, { auto_exit: true, exit_time: time }))}
          >
            Save time
          </button>
        )}
        <button
          type="button"
          className={`${BUTTON} ml-auto bg-rose-600 hover:bg-rose-500`}
          disabled={busy}
          onClick={() => void run(() => closeIntradayTrade(trade.id))}
        >
          {busy ? "Working…" : "Close now"}
        </button>
      </div>
      {trade.message && <p className="mt-2 text-xs text-amber-300">{trade.message}</p>}
      {copies && <p className="mt-1 text-[11px] text-slate-400">Other accounts: {copies}</p>}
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
