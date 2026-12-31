"use client";

import { useEffect, useState } from "react";
import { CARD, errorText, money, Problem, QUIET_BUTTON } from "@/components/ui/panel";
import { getDhanPositions } from "@/lib/api/client";
import type { BrokerPositionRecord } from "@/lib/api/types";
import { getIstDateStr } from "@/lib/format";
import { exitsText, isOpenTrade, statusText } from "@/lib/intraday";
import { goTo } from "@/lib/navigation";
import { sharesAhead } from "@/lib/stocks";
import { useIntradayStore } from "@/stores/intradayStore";
import { useMarketStore } from "@/stores/marketStore";
import { useUiStore } from "@/stores/uiStore";

const REFRESH_MS = 10_000;

/** What is open at Dhan, wherever it was opened, and which trades close by themselves. */
export function OpenNow() {
  const ready = useMarketStore((s) => Boolean(s.dhanStatus?.trading_ready));
  const { data, load } = useIntradayStore();
  const setOrdersView = useUiStore((s) => s.setOrdersView);
  const [positions, setPositions] = useState<BrokerPositionRecord[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let gone = false;
    const look = () => {
      if (document.hidden) return;
      void load();
      if (!ready) return;
      getDhanPositions("LIVE").then(
        (all) => {
          if (gone) return;
          setPositions(all.filter((p) => p.net_qty !== 0));
          setProblem(null);
        },
        (err) => !gone && setProblem(errorText(err))
      );
    };
    look();
    const timer = setInterval(look, REFRESH_MS);
    return () => {
      gone = true;
      clearInterval(timer);
    };
  }, [ready, load]);

  const trades = (data?.trades ?? []).filter(isOpenTrade);
  const total = (positions ?? []).reduce((sum, p) => sum + p.unrealized_profit, 0);
  return (
    <section className={CARD} aria-label="Open right now">
      <h2 className="text-sm font-bold text-slate-100">Open right now</h2>
      <div className="mt-2 grid gap-4 sm:grid-cols-2">
        <div>
          <h3 className="flex items-baseline justify-between text-xs font-semibold text-slate-400">
            At Dhan, real money
            {positions !== null && positions.length > 0 && <span className="text-sm font-bold">{money(total)}</span>}
          </h3>
          {!ready ? (
            <p className="mt-1 text-xs text-slate-300">Connect Dhan to see your positions here.</p>
          ) : positions === null ? (
            <p className="mt-1 text-xs text-slate-300">{problem ? "Not known right now." : "Loading…"}</p>
          ) : positions.length === 0 ? (
            <p className="mt-1 text-xs text-slate-300">Nothing is open.</p>
          ) : (
            <ul className="mt-1 divide-y divide-slate-800">
              {positions.map((p) => (
                <li key={`${p.security_id}-${p.product_type}`} className="flex justify-between gap-3 py-1.5 text-xs">
                  <span className="min-w-0 text-slate-200">
                    {p.net_qty > 0 ? "Bought" : "Sold"} {Math.abs(p.net_qty)} {p.trading_symbol}
                    {sharesAhead(p.contract_id, getIstDateStr()) && (
                      <span className="block text-[11px] text-amber-200">{sharesAhead(p.contract_id, getIstDateStr())}</span>
                    )}
                  </span>
                  <span className="font-bold tabular-nums">{money(p.unrealized_profit)}</span>
                </li>
              ))}
            </ul>
          )}
          <Problem text={ready ? problem : null} />
          {ready && (
            <button type="button" className={`${QUIET_BUTTON} mt-2`} onClick={() => {
                setOrdersView({ tab: "dhan" });
                void goTo("orders");
              }}>
              Orders and positions
            </button>
          )}
        </div>
        <div>
          <h3 className="text-xs font-semibold text-slate-400">From the Intraday page</h3>
          {data === null ? (
            <p className="mt-1 text-xs text-slate-300">Loading…</p>
          ) : trades.length === 0 ? (
            <p className="mt-1 text-xs text-slate-300">Nothing is open.</p>
          ) : (
            <ul className="mt-1 divide-y divide-slate-800">
              {trades.map((t) => (
                <li key={t.id} className="flex justify-between gap-3 py-1.5 text-xs">
                  <span className="min-w-0 text-slate-200">
                    {t.trading_mode === "DHAN_LIVE" ? "Real" : "Paper"}: {t.side === "BUY" ? "bought" : "sold"} {t.name}
                    <span className="block text-[11px] text-slate-400">
                      {statusText(t)}
                      {exitsText(t) && `. ${exitsText(t)}`}
                    </span>
                  </span>
                  <span className="font-bold tabular-nums">{t.pnl != null ? money(t.pnl) : "--"}</span>
                </li>
              ))}
            </ul>
          )}
          <button type="button" className={`${QUIET_BUTTON} mt-2`} onClick={() => void goTo("intraday")}>
            Open Intraday
          </button>
        </div>
      </div>
    </section>
  );
}
