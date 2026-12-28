"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BarChart2,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  Crosshair,
  KeyRound,
  Minus,
  Plus,
  SlidersHorizontal,
} from "lucide-react";
import type { OptionSide } from "@/lib/api/types";
import { type AtmBasis, basisPrice, nearestStrike } from "@/lib/atm";
import { formatCompactOi, formatShortExpiry, formatSignedCompactOi } from "@/lib/format";
import { isPriced, showPrice, showWith, whyNotLive } from "@/lib/prices";
import { useAtm } from "@/stores/atm";
import { priceDigits } from "@/lib/stocks";
import { useMarketStore } from "@/stores/marketStore";
import { isOpeningReplay, useSimulatorStore } from "@/stores/simulatorStore";
import { getEffectiveLegs, useStrategyStore } from "@/stores/strategyStore";
import { type StrikeWindow, useUiStore } from "@/stores/uiStore";
import { OptionChainRowItem } from "./OptionChainRowItem";

interface ContextMenuState {
  strike: number;
  x: number;
  y: number;
}

function expiryCodeTag(idx: number, isMonthly: boolean, dte: number): string {
  const prefix = idx === 0 ? "CW" : idx === 1 ? "NW" : isMonthly ? "CM" : `W${idx + 1}`;
  return `${prefix}: ${dte} DTE`;
}

/** `canHide`: beside the charts it can make room for them. On its own page there is nothing to make room for. */
export function OptionChainTable({ canHide = true }: { canHide?: boolean }) {
  const strikes = useMarketStore((s) => s.strikes);
  const rowsByStrike = useMarketStore((s) => s.rowsByStrike);
  const { basis: atmBasis, strike: effectiveAtmStrike, atmIv, straddlePremium } = useAtm();
  const spot = useMarketStore((s) => s.spot);
  const futuresPrice = useMarketStore((s) => s.futuresPrice);
  const pcr = useMarketStore((s) => s.pcr);
  const totalCallOi = useMarketStore((s) => s.totalCallOi);
  const totalPutOi = useMarketStore((s) => s.totalPutOi);
  const totalCallOiChange = useMarketStore((s) => s.totalCallOiChange);
  const totalPutOiChange = useMarketStore((s) => s.totalPutOiChange);
  const maxPain = useMarketStore((s) => s.maxPain);
  const maxOi = useMarketStore((s) => s.maxOi);
  const symbol = useMarketStore((s) => s.symbol);
  const digits = priceDigits(symbol);
  const exchange = useMarketStore((s) => s.exchange);
  const expiries = useMarketStore((s) => s.expiries);
  const selectedChainExpiry = useMarketStore((s) => s.selectedChainExpiry);
  const lotSize = useMarketStore((s) => s.lotSize);
  const forwardPrice = useMarketStore((s) => s.forwardPrice);
  const isLoadingChain = useMarketStore((s) => s.isLoadingChain);
  const loadChain = useMarketStore((s) => s.loadChain);

  const simMode = useSimulatorStore((s) => s.mode);
  const isOpening = useSimulatorStore(isOpeningReplay);
  const simDatetimeIso = useSimulatorStore((s) => s.simDatetimeIso);
  const jumpToDateTime = useSimulatorStore((s) => s.jumpToDateTime);

  const legs = useStrategyStore((s) => s.legs);
  const lotMultiplier = useStrategyStore((s) => s.lotMultiplier);
  const feed = useMarketStore((s) => s.dhanStatus?.mode ?? s.feedStatus);
  const addLeg = useStrategyStore((s) => s.addLeg);
  const setWhatIf = useStrategyStore((s) => s.setWhatIf);

  const strikeWindow = useUiStore((s) => s.strikeWindow);
  const setStrikeWindow = useUiStore((s) => s.setStrikeWindow);
  const defaultLots = useUiStore((s) => s.defaultLots);
  const setDefaultLots = useUiStore((s) => s.setDefaultLots);
  const chosenBasis = useUiStore((s) => s.atmBasis);
  const setAtmBasis = useUiStore((s) => s.setAtmBasis);
  const addons = useUiStore((s) => s.addons);
  const toggleAddon = useUiStore((s) => s.toggleAddon);
  const setOptionChainHidden = useUiStore((s) => s.setOptionChainHidden);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const setRightTab = useUiStore((s) => s.setRightTab);

  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const expiryRailRef = useRef<HTMLDivElement>(null);
  const addonsBtnRef = useRef<HTMLButtonElement>(null);
  const addonsMenuRef = useRef<HTMLDivElement>(null);
  const [addonsOpen, setAddonsOpen] = useState(false);
  const [addonsPos, setAddonsPos] = useState<{ left: number; top: number }>({ left: 12, top: 80 });
  const [hoveredStrike, setHoveredStrike] = useState<number | null>(null);
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null);

  useEffect(() => {
    if (!addonsOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (
        addonsMenuRef.current?.contains(target) ||
        addonsBtnRef.current?.contains(target)
      ) {
        return;
      }
      setAddonsOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setAddonsOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [addonsOpen]);

  useEffect(() => {
    if (!contextMenu) return;
    const close = () => setContextMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("click", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [contextMenu]);

  const visibleStrikes = useMemo(() => {
    if (strikes.length === 0) return [];
    if (strikeWindow >= 999) return strikes;
    const found = strikes.indexOf(effectiveAtmStrike);
    const atmIdx = found >= 0 ? found : Math.floor(strikes.length / 2);
    const start = Math.max(0, atmIdx - strikeWindow);
    const end = Math.min(strikes.length, atmIdx + strikeWindow + 1);
    return strikes.slice(start, end);
  }, [strikes, effectiveAtmStrike, strikeWindow]);

  const positionsByStrikeType = useMemo(() => {
    const netMap: Record<string, number> = {};
    for (const leg of getEffectiveLegs(legs, lotMultiplier)) {
      if (
        !leg.enabled ||
        leg.status !== "OPEN" ||
        leg.expiry !== selectedChainExpiry ||
        leg.strike == null
      ) {
        continue;
      }
      const key = `${leg.strike}:${leg.option_type}`;
      netMap[key] = (netMap[key] ?? 0) + (leg.side === "BUY" ? leg.lots : -leg.lots);
    }
    const map: Record<string, { side: OptionSide; lots: number }> = {};
    for (const [key, netLots] of Object.entries(netMap)) {
      if (netLots > 0) {
        map[key] = { side: "BUY", lots: netLots };
      } else if (netLots < 0) {
        map[key] = { side: "SELL", lots: -netLots };
      }
    }
    return map;
  }, [legs, lotMultiplier, selectedChainExpiry]);

  const handleExpirySwitch = async (nextExpiry: string) => {
    if (nextExpiry === selectedChainExpiry) return;
    const asOf = simMode === "simulator" && simDatetimeIso ? simDatetimeIso : undefined;
    if (simMode === "simulator" && asOf) {
      useMarketStore.setState({ selectedChainExpiry: nextExpiry });
      await jumpToDateTime(asOf);
      if (useSimulatorStore.getState().error) {
        useMarketStore.setState({ selectedChainExpiry }); // the old prices are still on screen
      }
      return;
    }
    await loadChain(symbol, nextExpiry, asOf).catch(() => undefined); // the store shows the error
  };

  const handleAddLeg = useCallback(
    (strike: number, optionType: "CE" | "PE", side: OptionSide) => {
      const row = useMarketStore.getState().rowsByStrike[strike];
      if (!row || !selectedChainExpiry) return;
      const isCall = optionType === "CE";
      addLeg({
        leg_id: crypto.randomUUID(),
        contract_id: isCall ? row.ce_contract_id : row.pe_contract_id,
        symbol,
        exchange,
        expiry: selectedChainExpiry,
        strike,
        option_type: optionType,
        side,
        lots: defaultLots,
        lot_size: lotSize,
        entry_price: isCall ? row.ce_ltp : row.pe_ltp,
        entry_iv: (isCall ? row.ce_iv : row.pe_iv) / 100.0,
        forward_at_base: forwardPrice,
        enabled: true,
        status: "OPEN",
      });
    },
    [addLeg, defaultLots, exchange, forwardPrice, lotSize, selectedChainExpiry, symbol]
  );

  const handleRowContextMenu = useCallback(
    (e: React.MouseEvent<HTMLTableRowElement>, strike: number) => {
      e.preventDefault();
      e.stopPropagation();
      const x = Math.min(window.innerWidth - 245, Math.max(12, e.clientX));
      const y = Math.min(window.innerHeight - 290, Math.max(12, e.clientY));
      setContextMenu({ strike, x, y });
    },
    []
  );

  const scrollToAtm = useCallback((behavior: ScrollBehavior = "smooth") => {
    const container = scrollContainerRef.current;
    if (!container) return;
    const atmRow = container.querySelector<HTMLElement>(`[data-strike="${effectiveAtmStrike}"]`);
    if (atmRow) {
      // Only the table moves. scrollIntoView would move the whole page too, which on a phone hides the menu.
      const box = container.getBoundingClientRect();
      const row = atmRow.getBoundingClientRect();
      const top = container.scrollTop + row.top - box.top - (container.clientHeight - row.height) / 2;
      container.scrollTo({ top, behavior });
    }
  }, [effectiveAtmStrike]);

  const lastAutoScrolledKeyRef = useRef("");
  useEffect(() => {
    if (visibleStrikes.length === 0 || effectiveAtmStrike <= 0) return;
    const key = `${symbol}:${selectedChainExpiry}:${atmBasis}`;
    if (lastAutoScrolledKeyRef.current !== key) {
      lastAutoScrolledKeyRef.current = key;
      const timer = window.setTimeout(() => scrollToAtm("auto"), 40);
      return () => window.clearTimeout(timer);
    }
  }, [symbol, selectedChainExpiry, atmBasis, visibleStrikes.length, effectiveAtmStrike, scrollToAtm]);

  const totOiSum = Math.max(1, totalCallOi + totalPutOi);
  const callPct = Math.round((totalCallOi / totOiSum) * 100);
  const putPct = 100 - callPct;

  const ctxRow = contextMenu ? rowsByStrike[contextMenu.strike] : null;

  return (
    <section className="relative flex h-full min-h-0 flex-col overflow-hidden bg-[#111827]">
      {/* Row 1: Add-ons Dropdown + Option Chain (Expiry) + Hide Toggle */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-[#0e1523] px-3 py-1.5">
        <div className="relative">
          <button
            ref={addonsBtnRef}
            type="button"
            onClick={() => {
              if (!addonsOpen && addonsBtnRef.current) {
                const rect = addonsBtnRef.current.getBoundingClientRect();
                setAddonsPos({
                  left: Math.min(window.innerWidth - 252, Math.max(8, rect.left)),
                  top: Math.min(window.innerHeight - 220, rect.bottom + 4),
                });
              }
              setAddonsOpen((o) => !o);
            }}
            className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <SlidersHorizontal className="h-3.5 w-3.5 text-teal-400" />
            <span>Add ons</span>
          </button>
          {addonsOpen && (
            <div
              ref={addonsMenuRef}
              style={{ left: addonsPos.left, top: addonsPos.top }}
              className="pop-enter fixed z-50 w-60 space-y-2 rounded-lg border border-slate-700 bg-[#111827] p-3 text-xs shadow-2xl"
            >
              <div className="font-semibold text-slate-300">Option Chain Columns</div>
              {(
                [
                  { key: "showDelta", label: "Show Delta (Δ)" },
                  { key: "showIv", label: "Show Implied Volatility (IV)" },
                  { key: "showOiBars", label: "Show OI Histogram Bars" },
                  { key: "showGreeksTooltip", label: "Show Bid/Ask & Greeks Hover" },
                ] as const
              ).map((item) => (
                <label key={item.key} className="flex cursor-pointer items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={addons[item.key]}
                    onChange={() => toggleAddon(item.key)}
                    className="h-3.5 w-3.5 rounded border-slate-600 accent-teal-500"
                  />
                  <span>{item.label}</span>
                </label>
              ))}
              <div className="border-t border-slate-800 pt-2">
                <div className="mb-1 text-[11px] uppercase text-slate-400">Strike Window</div>
                <div className="flex gap-1">
                  {([15, 25, 999] as StrikeWindow[]).map((win) => (
                    <button
                      key={win}
                      type="button"
                      onClick={() => setStrikeWindow(win)}
                      className={`flex-1 rounded py-1 text-[11px] font-semibold ${
                        strikeWindow === win
                          ? "bg-teal-600 text-white"
                          : "bg-slate-800 text-slate-300 hover:bg-slate-700"
                      }`}
                    >
                      {win >= 999 ? "All" : `±${win}`}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          )}
        </div>

        <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
          <span className="hidden sm:inline">
            Option Chain{" "}
            {selectedChainExpiry ? `(${formatShortExpiry(selectedChainExpiry)})` : ""}
          </span>
          {isLoadingChain && (
            <span className="animate-pulse text-[11px] text-teal-400">Loading…</span>
          )}
          {canHide && <button
            type="button"
            onClick={() => setOptionChainHidden(true)}
            title="Hide Option Chain to expand charts"
            className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[11px] font-medium text-slate-400 hover:bg-slate-800 hover:text-teal-300"
          >
            <ChevronsLeft className="h-3.5 w-3.5" />
            <span>Hide</span>
          </button>}
        </div>

        <div className="flex items-center gap-1.5">
          {/* Default Lots Stepper */}
          <div className="flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[11px]">
            <span className="text-slate-400">Lots</span>
            <button
              type="button"
              aria-label="Decrease default lots"
              onClick={() => setDefaultLots(defaultLots - 1)}
              className="rounded p-0.5 text-slate-300 hover:bg-slate-800"
            >
              <Minus className="h-3 w-3" />
            </button>
            <span className="min-w-[18px] text-center font-mono font-semibold text-white">
              {defaultLots}
            </span>
            <button
              type="button"
              aria-label="Increase default lots"
              onClick={() => setDefaultLots(defaultLots + 1)}
              className="rounded p-0.5 text-slate-300 hover:bg-slate-800"
            >
              <Plus className="h-3 w-3" />
            </button>
          </div>

          <button
            type="button"
            onClick={() => scrollToAtm()}
            title="Center on ATM strike"
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] font-medium text-teal-300 hover:bg-slate-800"
          >
            <Crosshair className="h-3 w-3" />
            <span>ATM</span>
          </button>
        </div>
      </div>

      {/* Row 2: Horizontal Expiry Pill Carousel (CW: 0 DTE, NW: 8 DTE, CM: 15 DTE) */}
      {expiries.length > 0 && (
        <div className="flex items-center gap-1 border-b border-slate-800 bg-[#0b101b] px-2 py-1.5">
          <button
            type="button"
            aria-label="Scroll expiries left"
            onClick={() => expiryRailRef.current?.scrollBy({ left: -160, behavior: "smooth" })}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
          </button>
          <div
            ref={expiryRailRef}
            className="terminal-scroll flex flex-1 items-center gap-1.5 overflow-x-auto"
          >
            {expiries.map((exp, idx) => {
              const active = exp.expiry_date === selectedChainExpiry;
              return (
                <button
                  key={exp.expiry_date}
                  type="button"
                  onClick={() => void handleExpirySwitch(exp.expiry_date)}
                  className={`flex shrink-0 flex-col items-center rounded-md border px-2.5 py-1 text-[11px] leading-tight transition-colors ${
                    active
                      ? "border-teal-500/60 bg-teal-600/20 text-teal-200"
                      : "border-slate-800 bg-slate-900/70 text-slate-400 hover:border-slate-700 hover:text-slate-200"
                  }`}
                >
                  <span className="font-mono font-bold uppercase">
                    {formatShortExpiry(exp.expiry_date)}
                  </span>
                  <span className="text-[11px] opacity-80">
                    ({expiryCodeTag(idx, exp.is_monthly, exp.dte)})
                  </span>
                </button>
              );
            })}
          </div>
          <button
            type="button"
            aria-label="Scroll expiries right"
            onClick={() => expiryRailRef.current?.scrollBy({ left: 160, behavior: "smooth" })}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
          >
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Row 3 & 4: StockMock Summary Sub-Header (ATM IV | ATM Basis | Straddle Prem | PCR | OI Bar | Max Pain) */}
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1.5 border-b border-slate-800 bg-[#0e1523] px-3 py-2 text-[11px] sm:block sm:space-y-1.5">
        <div className="contents sm:flex sm:flex-wrap sm:items-center sm:justify-between sm:gap-2">
          <div className="font-mono text-slate-300">
            ATM IV: <strong className="text-white">{atmIv > 0 ? atmIv.toFixed(1) : "--"}</strong>
          </div>

          <div className="flex items-center gap-2 text-slate-300" role="radiogroup" aria-label="ATM Basis">
            <span className="text-slate-400">ATM:</span>
            {(
              [
                { key: "spot", label: "Spot" },
                { key: "fut", label: "Fut" },
                { key: "synth", label: "Synth Fut" },
              ] as Array<{ key: AtmBasis; label: string }>
            ).map((opt) => {
              const price = basisPrice(opt.key, { spot, futuresPrice, forwardPrice });
              const priced = isPriced(price);
              return (
              <label
                key={opt.key}
                title={
                  priced
                    ? `${opt.label} ${price.toFixed(digits)}: ATM is ${nearestStrike(price, strikes)}`
                    : opt.key === "fut" && simMode === "simulator"
                      ? "Futures prices are not stored for past days"
                      : `No ${opt.label} price is available right now`
                }
                className={`inline-flex items-center gap-1 ${priced ? "cursor-pointer" : "cursor-not-allowed opacity-50"}`}
              >
                <input
                  disabled={!priced}
                  type="radio"
                  name="atm-basis"
                  checked={atmBasis === opt.key}
                  onChange={() => setAtmBasis(opt.key)}
                  className="accent-teal-500"
                />
                <span className={atmBasis === opt.key ? "font-semibold text-teal-300" : "text-slate-400"}>
                  {opt.label}
                </span>
              </label>
              );
            })}
            {chosenBasis !== atmBasis && strikes.length > 0 && (
              <span className="text-[11px] text-amber-300">
                No {chosenBasis === "fut" ? "Fut" : "Synth Fut"} price, using Spot
              </span>
            )}
          </div>

          <div className="font-mono text-slate-300">
            Straddle Prem:{" "}
            <strong className="text-amber-300">
              {straddlePremium > 0 ? straddlePremium.toFixed(digits) : "--"}
            </strong>
          </div>
        </div>

        <div className="contents sm:flex sm:flex-wrap sm:items-center sm:justify-between sm:gap-2">
          <div className="font-mono text-slate-300">
            PCR: <strong className="text-white">{pcr > 0 ? pcr.toFixed(2) : "--"}</strong>
          </div>

          {/* Call OI vs Put OI Tug-of-War Meter */}
          <div className="order-last flex basis-full items-center gap-2 whitespace-nowrap sm:order-none sm:flex-1 sm:basis-0 sm:px-2">
            <span className="font-mono text-[11px] text-rose-300">
              {formatCompactOi(totalCallOi)}{" "}
              <span className="opacity-75">({formatSignedCompactOi(totalCallOiChange)})</span>
            </span>
            <div className="flex h-1.5 flex-1 overflow-hidden rounded-full bg-slate-800">
              <div className="bg-rose-500" style={{ width: `${callPct}%` }} />
              <div className="bg-emerald-500" style={{ width: `${putPct}%` }} />
            </div>
            <span className="font-mono text-[11px] text-emerald-300">
              {formatCompactOi(totalPutOi)}{" "}
              <span className="opacity-75">({formatSignedCompactOi(totalPutOiChange)})</span>
            </span>
          </div>

          <div className="font-mono text-slate-300">
            Max Pain: <strong className="text-teal-300">{maxPain > 0 ? maxPain : "--"}</strong>
          </div>
        </div>
      </div>

      {/* Main Option Chain Table OR Honest Empty State */}
      {strikes.length === 0 && !isLoadingChain ? (
        <div className="flex flex-col items-center justify-center gap-3 px-6 py-14 text-center">
          <p className="text-sm font-semibold text-slate-200">
            {isOpening ? "Loading past prices…" : `No ${symbol} option prices to show`}
          </p>
          <p className="max-w-md text-xs text-slate-400">
            {isOpening
              ? "The last day with stored prices opens by itself."
              : simMode === "simulator"
              ? "Nothing is stored for this moment and expiry. Pick another day, time or expiry."
              : `${whyNotLive(feed)} Prices appear here as soon as they arrive.`}
          </p>
          {simMode !== "simulator" && feed !== "LIVE_DHAN" && (
            <button
              type="button"
              onClick={() => setActiveDrawer("dhan")}
              className="inline-flex items-center gap-1.5 rounded-md bg-teal-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-teal-500"
            >
              <KeyRound className="h-3.5 w-3.5" />
              <span>{feed === "DISCONNECTED" ? "Connect Dhan" : "Open Dhan settings"}</span>
            </button>
          )}
        </div>
      ) : (
        <div
          ref={scrollContainerRef}
          tabIndex={0}
          role="region"
          aria-label="Indian F&O Option Chain Table"
          className="terminal-scroll min-h-0 flex-1 overflow-auto focus:outline-none"
        >
          <table className="w-full border-separate border-spacing-0 text-xs">
            <thead className="sticky top-0 z-20 bg-[#0d1422] text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              <tr>
                <th scope="col" className="border-b border-slate-800 px-2 py-2 text-right text-emerald-400">
                  Call LTP {addons.showDelta ? "(Δ)" : ""}
                </th>
                <th scope="col" className="border-b border-slate-800 whitespace-nowrap px-2 py-2 text-right">
                  {addons.showIv ? "OI · Call IV" : "Call OI"}
                </th>
                <th
                  scope="col"
                  className="border-x border-b border-slate-800 bg-[#0a101b] px-2.5 py-2 text-center text-slate-200"
                >
                  Strike
                </th>
                <th scope="col" className="border-b border-slate-800 whitespace-nowrap px-2 py-2 text-left">
                  {addons.showIv ? "Put IV · OI" : "Put OI"}
                </th>
                <th scope="col" className="border-b border-slate-800 px-2 py-2 text-left text-rose-400">
                  Put LTP {addons.showDelta ? "(Δ)" : ""}
                </th>
              </tr>
            </thead>
            <tbody onMouseLeave={() => setHoveredStrike(null)}>
              {visibleStrikes.map((strike) => (
                <OptionChainRowItem
                  key={strike}
                  strike={strike}
                  isAtm={strike === effectiveAtmStrike}
                  atmStrike={effectiveAtmStrike}
                  maxOi={maxOi}
                  digits={digits}
                  cePosition={positionsByStrikeType[`${strike}:CE`]}
                  pePosition={positionsByStrikeType[`${strike}:PE`]}
                  onAddLeg={handleAddLeg}
                  onHoverStrike={setHoveredStrike}
                  onRowContextMenu={handleRowContextMenu}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Zero-delay single-strip hovered strike Bid/Ask + Greeks inspector */}
      {strikes.length > 0 && (
        <div className="flex min-h-[26px] items-center justify-between gap-3 border-t border-slate-800 bg-[#0d1422] px-3 py-1 font-mono text-[11px] tabular-nums text-slate-400">
          {hoveredStrike !== null && rowsByStrike[hoveredStrike] && addons.showGreeksTooltip ? (
            (() => {
              const hr = rowsByStrike[hoveredStrike];
              return (
                <>
                  <span>
                    <strong className="text-slate-200">{hoveredStrike}</strong> <strong className="text-emerald-300">CE</strong>{" "}
                    Bid {showPrice(hr.ce_bid, digits)}/{showPrice(hr.ce_ask, digits)} · θ{" "}
                    {showWith(hr.ce_ltp, hr.ce_theta, digits)} · ΔOI{" "}
                    {formatSignedCompactOi(hr.ce_oi_change)}
                  </span>
                  <span>
                    <strong className="text-rose-300">PE</strong>{" "}
                    Bid {showPrice(hr.pe_bid, digits)}/{showPrice(hr.pe_ask, digits)} · θ{" "}
                    {showWith(hr.pe_ltp, hr.pe_theta, digits)} · ΔOI{" "}
                    {formatSignedCompactOi(hr.pe_oi_change)}
                  </span>
                </>
              );
            })()
          ) : (
            <span className="hidden font-sans text-slate-500 lg:inline">
              Hover strike for instant Bid/Ask &amp; Greeks · Right-click for quick actions
            </span>
          )}
        </div>
      )}

      {/* StockMock Strike Right-Click Context Modal/Menu */}
      {contextMenu && ctxRow && (
        <div
          role="menu"
          aria-label={`Quick actions for strike ${contextMenu.strike}`}
          style={{ left: contextMenu.x, top: contextMenu.y }}
          onClick={(e) => e.stopPropagation()}
          className="pop-enter fixed z-50 w-60 rounded-lg border border-slate-700 bg-[#111827] p-1.5 text-xs text-slate-200 shadow-2xl"
        >
          <div className="border-b border-slate-800 px-2.5 py-1.5 font-mono text-[11px] font-bold text-teal-300">
            {symbol} {contextMenu.strike} · {selectedChainExpiry ? formatShortExpiry(selectedChainExpiry) : ""}
          </div>
          <div className="grid grid-cols-2 gap-1 p-1">
            <button
              type="button"
              disabled={!isPriced(ctxRow.ce_ltp)}
              onClick={() => {
                handleAddLeg(contextMenu.strike, "CE", "BUY");
                setContextMenu(null);
              }}
              className="disabled:pointer-events-none disabled:opacity-30 rounded border border-emerald-500/40 bg-emerald-600/20 px-2 py-1 text-left font-semibold text-emerald-300 hover:bg-emerald-600 hover:text-white"
            >
              Buy CE ₹{showPrice(ctxRow.ce_ltp, digits)}
            </button>
            <button
              type="button"
              disabled={!isPriced(ctxRow.ce_ltp)}
              onClick={() => {
                handleAddLeg(contextMenu.strike, "CE", "SELL");
                setContextMenu(null);
              }}
              className="disabled:pointer-events-none disabled:opacity-30 rounded border border-rose-500/40 bg-rose-600/20 px-2 py-1 text-left font-semibold text-rose-300 hover:bg-rose-600 hover:text-white"
            >
              Sell CE ₹{showPrice(ctxRow.ce_ltp, digits)}
            </button>
            <button
              type="button"
              disabled={!isPriced(ctxRow.pe_ltp)}
              onClick={() => {
                handleAddLeg(contextMenu.strike, "PE", "BUY");
                setContextMenu(null);
              }}
              className="disabled:pointer-events-none disabled:opacity-30 rounded border border-emerald-500/40 bg-emerald-600/20 px-2 py-1 text-left font-semibold text-emerald-300 hover:bg-emerald-600 hover:text-white"
            >
              Buy PE ₹{showPrice(ctxRow.pe_ltp, digits)}
            </button>
            <button
              type="button"
              disabled={!isPriced(ctxRow.pe_ltp)}
              onClick={() => {
                handleAddLeg(contextMenu.strike, "PE", "SELL");
                setContextMenu(null);
              }}
              className="disabled:pointer-events-none disabled:opacity-30 rounded border border-rose-500/40 bg-rose-600/20 px-2 py-1 text-left font-semibold text-rose-300 hover:bg-rose-600 hover:text-white"
            >
              Sell PE ₹{showPrice(ctxRow.pe_ltp, digits)}
            </button>
          </div>
          <div className="mt-1 space-y-0.5 border-t border-slate-800 pt-1">
            <button
              type="button"
              disabled={!isPriced(ctxRow.ce_ltp) || !isPriced(ctxRow.pe_ltp)}
              onClick={() => {
                handleAddLeg(contextMenu.strike, "CE", "SELL");
                handleAddLeg(contextMenu.strike, "PE", "SELL");
                setContextMenu(null);
              }}
              className="disabled:pointer-events-none disabled:opacity-40 block w-full rounded px-2.5 py-1.5 text-left hover:bg-slate-800"
            >
              Add Short Straddle @ {contextMenu.strike}
            </button>
            <button
              type="button"
              disabled={!isPriced(ctxRow.ce_ltp) || !isPriced(ctxRow.pe_ltp)}
              onClick={() => {
                handleAddLeg(contextMenu.strike, "CE", "BUY");
                handleAddLeg(contextMenu.strike, "PE", "BUY");
                setContextMenu(null);
              }}
              className="disabled:pointer-events-none disabled:opacity-40 block w-full rounded px-2.5 py-1.5 text-left hover:bg-slate-800"
            >
              Add Long Straddle @ {contextMenu.strike}
            </button>
            <button
              type="button"
              onClick={() => {
                setWhatIf({ targetSpot: contextMenu.strike });
                setContextMenu(null);
              }}
              className="block w-full rounded px-2.5 py-1.5 text-left hover:bg-slate-800"
            >
              Pin Target Spot = {contextMenu.strike}
            </button>
            <button
              type="button"
              onClick={() => {
                setRightTab("oi");
                setContextMenu(null);
              }}
              className="flex w-full items-center gap-1.5 rounded px-2.5 py-1.5 text-left text-teal-300 hover:bg-slate-800"
            >
              <BarChart2 className="h-3.5 w-3.5" />
              <span>View Strike OI Profile</span>
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
