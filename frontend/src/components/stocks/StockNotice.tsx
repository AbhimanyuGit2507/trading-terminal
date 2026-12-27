"use client";

import { useEffect } from "react";
import { getIstDateStr } from "@/lib/format";
import { isIndex, stockWarning } from "@/lib/stocks";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { bannedToday, useStocksStore } from "@/stores/stocksStore";
import { useUiStore } from "@/stores/uiStore";

/** The two things that surprise people with stock contracts: NSE's ban list, and real shares at expiry. */
export function StockNotice() {
  const symbol = useMarketStore((s) => s.symbol);
  const expiry = useMarketStore((s) => s.selectedChainExpiry);
  const asOf = useMarketStore((s) => s.asOfIso);
  const replay = useSimulatorStore((s) => s.mode === "simulator");
  const page = useUiStore((s) => s.navMode);
  const data = useStocksStore((s) => s.data);
  const load = useStocksStore((s) => s.load);
  const stock = !isIndex(symbol);
  useEffect(() => {
    if (stock) void load();
  }, [stock, load]);

  if (!["intraday", "builder", "simulator", "option_chain"].includes(page)) return null;
  const warning = stockWarning({
    symbol,
    expiry,
    today: replay && asOf ? getIstDateStr(asOf) : getIstDateStr(),
    banned: !replay && bannedToday(data, symbol), // the list is about today, not about a day in the past
  });
  if (!warning) return null;
  return (
    <p
      role="status"
      className={`border-b px-4 py-1.5 text-xs ${
        warning.tone === "bad" ? "border-rose-500/40 bg-rose-950/50 text-rose-100" : "border-amber-500/30 bg-amber-950/40 text-amber-100"
      }`}
    >
      {warning.text}
    </p>
  );
}
