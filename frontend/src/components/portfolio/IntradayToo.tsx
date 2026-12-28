"use client";

import { useEffect } from "react";
import { money, QUIET_BUTTON } from "@/components/ui/panel";
import { isOpenTrade } from "@/lib/intraday";
import { goTo } from "@/lib/navigation";
import { useIntradayStore } from "@/stores/intradayStore";

/** This page lists saved strategies only, so it says when trades of the Intraday page are open. */
export function IntradayToo() {
  const { data, load } = useIntradayStore();
  useEffect(() => {
    void load();
    const timer = setInterval(() => !document.hidden && void load(), 10_000);
    return () => clearInterval(timer);
  }, [load]);

  const open = (data?.trades ?? []).filter(isOpenTrade);
  if (open.length === 0) return null;
  const kinds = [
    { label: "real", trades: open.filter((t) => t.trading_mode === "DHAN_LIVE") },
    { label: "paper", trades: open.filter((t) => t.trading_mode !== "DHAN_LIVE") },
  ].filter((k) => k.trades.length > 0);
  return (
    <section
      aria-label="Open on the Intraday page"
      className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-[#0e1523] px-4 py-2.5 text-xs text-slate-200"
    >
      <p>
        Also open, from the Intraday page:{" "}
        {kinds.map(({ label, trades }, i) => (
          <span key={label}>
            {i > 0 && ", "}
            {trades.length} {label} trade{trades.length === 1 ? "" : "s"}{" "}
            {trades.every((t) => t.pnl != null) ? money(trades.reduce((sum, t) => sum + (t.pnl ?? 0), 0)) : "(no price now)"}
          </span>
        ))}
        . Not part of the totals above.
      </p>
      <button type="button" className={QUIET_BUTTON} onClick={() => void goTo("intraday")}>
        Open Intraday
      </button>
    </section>
  );
}
