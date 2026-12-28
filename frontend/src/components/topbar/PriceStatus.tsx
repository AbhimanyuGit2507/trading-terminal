"use client";

import { CircleOff, Clock } from "lucide-react";
import { useEffect, useState } from "react";
import { getIstDateStr } from "@/lib/format";
import { priceNotice, STOPPED_AFTER_MS } from "@/lib/prices";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useUiStore } from "@/stores/uiStore";

const PRICE_PAGES = ["intraday", "builder", "simulator", "option_chain", "charts", "portfolio"];

/** Says when the prices on screen are not live, or when there are none, and what to do about it. */
export function PriceStatus() {
  const navMode = useUiStore((s) => s.navMode);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const replay = useSimulatorStore((s) => s.mode === "simulator");
  const promptBeyondCache = useSimulatorStore((s) => s.promptBeyondCache);
  const feed = useMarketStore((s) => s.dhanStatus?.mode ?? s.feedStatus);
  const hasPrices = useMarketStore((s) => s.strikes.length > 0);
  const answered = useMarketStore((s) => s.selectedChainExpiry !== "");
  const isLoading = useMarketStore((s) => s.isLoadingChain);
  const isStepping = useSimulatorStore((s) => s.isStepping);
  const asOf = useMarketStore((s) => s.asOfIso);
  const symbol = useMarketStore((s) => s.symbol);
  const marketOpen = useMarketStore((s) => s.marketSchedule?.is_market_open_now ?? false);
  const lost = useMarketStore((s) => s.wsStatus === "disconnected");
  // Counted from when this screen last saw a new price, because its clock may differ from the market's.
  const [stopped, setStopped] = useState(false);
  const [streaming, setStreaming] = useState(true);
  useEffect(() => {
    setStopped(false);
    const timer = setTimeout(() => setStopped(true), STOPPED_AFTER_MS);
    return () => clearTimeout(timer);
  }, [asOf, marketOpen]);
  useEffect(() => {
    if (!lost) return setStreaming(true);
    const timer = setTimeout(() => setStreaming(false), 5_000); // a short reconnect is not worth a warning
    return () => clearTimeout(timer);
  }, [lost]);

  // Before the first answer there is nothing to say yet; a server problem has its own message.
  if (!PRICE_PAGES.includes(navMode) || !answered || (!hasPrices && (isLoading || isStepping))) return null;
  const notice = priceNotice({ feed, hasPrices, asOf, replay, symbol, marketOpen, streaming, stopped });
  if (!notice) return null;

  const warn = notice.tone === "warn";
  return (
    <div
      role="status"
      className={`flex flex-wrap items-center gap-x-3 gap-y-1 border-b px-4 py-1.5 text-xs ${
        warn ? "border-amber-500/40 bg-amber-950/50 text-amber-100" : "border-slate-800 bg-slate-900 text-slate-300"
      }`}
    >
      {warn ? <CircleOff className="h-3.5 w-3.5 shrink-0" /> : <Clock className="h-3.5 w-3.5 shrink-0 text-slate-400" />}
      <span className="min-w-0 max-sm:basis-4/5">
        <strong className="font-semibold text-white">{notice.title}</strong> {notice.detail}
      </span>
      {notice.action === "dhan" && (
        <button
          type="button"
          onClick={() => setActiveDrawer("dhan")}
          className="rounded border border-blue-500/50 bg-blue-600/25 px-2 py-0.5 text-[11px] font-semibold text-blue-100 hover:bg-blue-600/40"
        >
          {feed === "DISCONNECTED" ? "Connect Dhan" : "Open Dhan settings"}
        </button>
      )}
      {notice.action === "download" && (
        <button
          type="button"
          onClick={() => promptBeyondCache(asOf ? getIstDateStr(asOf) : undefined)}
          className="rounded border border-blue-500/50 bg-blue-600/25 px-2 py-0.5 text-[11px] font-semibold text-blue-100 hover:bg-blue-600/40"
        >
          Download past prices
        </button>
      )}
    </div>
  );
}
