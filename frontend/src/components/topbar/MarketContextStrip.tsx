"use client";

import { useEffect, useRef, useState } from "react";
import { PlusCircle } from "lucide-react";
import type { OptionSide } from "@/lib/api/types";
import { formatPrice, formatShortExpiry } from "@/lib/format";
import { priceDigits } from "@/lib/stocks";
import { useMarketStore } from "@/stores/marketStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { useUiStore } from "@/stores/uiStore";

export function MarketContextStrip() {
  const [futPopoverOpen, setFutPopoverOpen] = useState(false);
  const futPopoverRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!futPopoverOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (!futPopoverRef.current?.contains(e.target as Node | null)) {
        setFutPopoverOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setFutPopoverOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [futPopoverOpen]);

  const symbol = useMarketStore((s) => s.symbol);
  const exchange = useMarketStore((s) => s.exchange);
  const selectedChainExpiry = useMarketStore((s) => s.selectedChainExpiry);
  const futuresContractId = useMarketStore((s) => s.futuresContractId);
  const dayOpen = useMarketStore((s) => s.dayOpen);
  const spot = useMarketStore((s) => s.spot);
  const spotChange = useMarketStore((s) => s.spotChange);
  const spotChangePct = useMarketStore((s) => s.spotChangePct);
  const futuresPrice = useMarketStore((s) => s.futuresPrice);
  const forwardPrice = useMarketStore((s) => s.forwardPrice);
  const indiaVix = useMarketStore((s) => s.indiaVix);
  const lotSize = useMarketStore((s) => s.lotSize);

  const digits = priceDigits(symbol);

  const addLeg = useStrategyStore((s) => s.addLeg);
  const defaultLots = useUiStore((s) => s.defaultLots);
  const navMode = useUiStore((s) => s.navMode);

  // These show positions or charts: a future added there would only appear in the Builder.
  const canAdd = !["intraday", "portfolio", "charts"].includes(navMode);
  if (["home", "strategies", "orders", "stocks", "backtest", "automation", "journal", "accounts"].includes(navMode)) return null;

  // Futures expire monthly, so this is often later than the options on screen.
  const futuresExpiry = futuresContractId.split(":")[2] ?? "";

  const handleAddFuture = (side: OptionSide) => {
    if (!futuresExpiry || futuresPrice <= 0) return;
    addLeg({
      leg_id: crypto.randomUUID(),
      contract_id: futuresContractId,
      symbol,
      exchange,
      expiry: futuresExpiry,
      strike: null,
      option_type: "FUT",
      side,
      lots: defaultLots,
      lot_size: lotSize,
      entry_price: futuresPrice,
      entry_iv: 0,
      forward_at_base: futuresPrice,
      enabled: true,
      status: "OPEN",
    });
    setFutPopoverOpen(false);
  };

  const chgColor =
    spotChange > 0
      ? "text-emerald-400"
      : spotChange < 0
        ? "text-rose-400"
        : "text-slate-400";

  return (
    <div className="border-b border-slate-800 bg-[#0b101b] px-4 py-1.5 text-xs tabular-nums">
      <div className="mx-auto flex max-w-[1720px] flex-row-reverse items-center justify-between gap-3 sm:flex-row sm:flex-wrap">
        {/* Left: + Add Futures Quick Action (Exact StockMock Strip) */}
        <div ref={futPopoverRef} className={`relative shrink-0 items-center gap-3 sm:flex ${canAdd ? "flex" : "hidden"}`}>
          {canAdd && <button
            type="button"
            disabled={!futuresContractId || futuresPrice <= 0}
            title={futuresPrice > 0 ? undefined : "No futures price is available right now"}
            onClick={() => setFutPopoverOpen((o) => !o)}
            className="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-400 hover:text-emerald-300 disabled:opacity-40"
          >
            <PlusCircle className="h-3.5 w-3.5" />
            <span>Add Futures</span>
          </button>}

          {futPopoverOpen && (
            <div className="pop-enter absolute right-0 top-full sm:left-0 sm:right-auto z-40 mt-1 flex items-center gap-2 whitespace-nowrap rounded-lg border border-slate-700 bg-[#111827] px-3 py-2 shadow-2xl">
              <span className="font-mono text-[11px] text-slate-300">
                {symbol} FUT ({futuresExpiry ? formatShortExpiry(futuresExpiry) : "--"}) @{" "}
                <strong className="text-white">{formatPrice(futuresPrice, digits)}</strong>
              </span>
              <button
                type="button"
                onClick={() => handleAddFuture("BUY")}
                className="rounded border border-emerald-500/40 bg-emerald-600/25 px-2 py-0.5 text-[11px] font-bold text-emerald-300 hover:bg-emerald-600 hover:text-white"
              >
                Buy {defaultLots}L
              </button>
              <button
                type="button"
                onClick={() => handleAddFuture("SELL")}
                className="rounded border border-rose-500/40 bg-rose-600/25 px-2 py-0.5 text-[11px] font-bold text-rose-300 hover:bg-rose-600 hover:text-white"
              >
                Sell {defaultLots}L
              </button>
            </div>
          )}

          <span className="hidden text-[11px] text-slate-500 sm:inline">
            Lot Size: <strong className="font-mono text-slate-300">{lotSize}</strong> · VIX:{" "}
            <strong className="font-mono text-amber-400">
              {indiaVix > 0 ? indiaVix.toFixed(2) : "--"}
            </strong>
          </span>
        </div>

        {/* Right: Day Open | Spot | Fut | Synth Fut (Exact StockMock Strip) */}
        <div className="flex min-w-0 items-center gap-4 overflow-x-auto whitespace-nowrap font-mono text-xs [scrollbar-width:none] sm:flex-wrap sm:overflow-visible">
          <div>
            <span className="font-sans text-slate-400">Day Open: </span>
            <strong className="text-slate-100">{dayOpen > 0 ? formatPrice(dayOpen, digits) : "--"}</strong>
          </div>

          <div className="order-first sm:order-none">
            <span className="font-sans text-slate-400">Spot: </span>
            <strong className="text-white">
              {spot > 0 ? formatPrice(spot, digits) : "--"}
            </strong>
            {spot > 0 && dayOpen > 0 && (
              <span className={`ml-1 text-[11px] ${chgColor}`}>
                ({spotChange >= 0 ? "+" : ""}
                {spotChange.toFixed(digits)}pt, {spotChangePct >= 0 ? "+" : ""}
                {spotChangePct.toFixed(2)}%)
              </span>
            )}
          </div>

          <div>
            <span className="font-sans text-slate-400">Fut: </span>
            <strong className="text-sky-300">
              {futuresPrice > 0 ? formatPrice(futuresPrice, digits) : "--"}
            </strong>
          </div>

          <div>
            <span className="font-sans text-slate-400">Synth Fut: </span>
            <strong className="text-teal-300">
              {forwardPrice > 0 ? formatPrice(forwardPrice, digits) : "--"}
            </strong>
            {selectedChainExpiry && (
              <span className="ml-1 font-sans text-[11px] text-slate-400">
                ({formatShortExpiry(selectedChainExpiry)})
              </span>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

