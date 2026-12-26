"use client";

import { useEffect, useRef, useState } from "react";
import { formatSignedInr } from "@/lib/format";
import { isDhanMode, isRealMoney, legLabel } from "@/lib/orders/book";
import { isPriced } from "@/lib/prices";
import { useMarketStore } from "@/stores/marketStore";
import { getEffectiveLegs, useStrategyStore } from "@/stores/strategyStore";
import { useUiStore } from "@/stores/uiStore";

export function PartialExitDialog() {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const partialExitLegId = useUiStore((s) => s.partialExitLegId);
  const openPartialExitModal = useUiStore((s) => s.openPartialExitModal);

  const legs = useStrategyStore((s) => s.legs);
  const lotMultiplier = useStrategyStore((s) => s.lotMultiplier);
  const partialExitLeg = useStrategyStore((s) => s.partialExitLeg);
  const isExecuting = useStrategyStore((s) => s.isExecuting);
  const activeLegQuotes = useMarketStore((s) => s.activeLegQuotes);

  const leg =
    getEffectiveLegs(legs, lotMultiplier).find((l) => l.leg_id === partialExitLegId) ?? null;
  const effectiveOpenLots = leg?.lots ?? 0;
  const liveLtp = leg ? (activeLegQuotes[leg.contract_id]?.ltp ?? 0) : 0;

  const [lotsToExit, setLotsToExit] = useState(1);
  const [exitPrice, setExitPrice] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (partialExitLegId && leg) {
      setLotsToExit(leg.lots);
      setExitPrice("");
      setProblem(null);
      if (!dialog.open) {
        dialog.showModal();
      }
    } else if (!partialExitLegId && dialog.open) {
      dialog.close();
    }
    // Initialize form fields only when dialog opens for a specific leg, not on every WS tick
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [partialExitLegId]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog || "closedBy" in HTMLDialogElement.prototype) return;

    const isOutside = (e: PointerEvent) => {
      const r = dialog.getBoundingClientRect();
      return (
        e.clientX < r.left ||
        e.clientX > r.right ||
        e.clientY < r.top ||
        e.clientY > r.bottom
      );
    };

    let pressedOutside = false;
    const onDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const onUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e)) dialog.close();
    };
    dialog.addEventListener("pointerdown", onDown);
    dialog.addEventListener("pointerup", onUp);
    return () => {
      dialog.removeEventListener("pointerdown", onDown);
      dialog.removeEventListener("pointerup", onUp);
    };
  }, []);

  const handleClose = () => {
    const dialog = dialogRef.current;
    if (dialog) {
      dialog.returnValue = "";
      if (dialog.open) dialog.close();
    }
    openPartialExitModal(null);
  };

  const atMarket = exitPrice.trim() === "";
  const parsedPx = atMarket ? liveLtp : Number(exitPrice);
  const priceValid = atMarket || (Number.isFinite(parsedPx) && parsedPx >= 0.05);
  const estPnl =
    leg && priceValid && isPriced(parsedPx)
      ? (leg.side === "BUY" ? parsedPx - leg.entry_price : leg.entry_price - parsedPx) *
        lotsToExit *
        leg.lot_size
      : 0;

  const handleConfirm = async () => {
    if (!leg || !priceValid || lotsToExit < 1) return;
    const res = await partialExitLeg(leg.leg_id, lotsToExit, atMarket ? undefined : parsedPx);
    if (res.ok || res.pending) handleClose();
    else setProblem(res.message);
  };

  return (
    <dialog
      ref={dialogRef}
      closedby="any"
      aria-labelledby="partial-exit-title"
      onClose={() => {
        if (dialogRef.current) dialogRef.current.returnValue = "";
        openPartialExitModal(null);
      }}
      className="m-auto w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 text-slate-900 shadow-2xl dark:border-slate-700 dark:bg-[#111827] dark:text-slate-100"
    >
      {leg && (
        <div className="space-y-4">
          <div className="flex items-start justify-between">
            <div>
              <h1 id="partial-exit-title" className="text-base font-semibold text-slate-900 dark:text-white">
                Exit {legLabel(leg)}
              </h1>
              <p className="mt-0.5 font-mono text-xs text-slate-500 dark:text-slate-400">
                {leg.side} {leg.strike ?? "FUT"} {leg.option_type} ({leg.expiry}) ·{" "}
                {effectiveOpenLots} lot(s) open
              </p>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3 text-xs">
            <div>
              <label htmlFor="exit-lots-input" className="block text-slate-600 dark:text-slate-400">
                Lots to Exit (max {effectiveOpenLots})
              </label>
              <input
                id="exit-lots-input"
                type="number"
                autoFocus
                min={1}
                max={effectiveOpenLots}
                value={lotsToExit}
                onChange={(e) =>
                  setLotsToExit(
                    Math.max(1, Math.min(effectiveOpenLots, Number(e.target.value) || 1))
                  )
                }
                className="mt-1 w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-sm text-slate-900 focus:border-blue-500 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-white"
              />
            </div>

            <div>
              <label htmlFor="exit-price-input" className="block text-slate-600 dark:text-slate-400">
                Limit price (₹)
              </label>
              <input
                id="exit-price-input"
                type="number"
                step="0.05"
                min="0.05"
                placeholder={isPriced(liveLtp) ? `Now: ${liveLtp.toFixed(2)}` : "No price now"}
                value={exitPrice}
                onChange={(e) => setExitPrice(e.target.value)}
                className="mt-1 w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-sm text-slate-900 focus:border-blue-500 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-white"
              />
            </div>
          </div>

          <p className="text-[11px] text-slate-400">
            {isPriced(liveLtp)
              ? "Leave the price empty to exit at the current price."
              : "There is no current price for this option on screen. Without one, the exit works only if the server has a price."}{" "}
            If you type one,{" "}
            {isDhanMode(leg.placed_mode)
              ? "Dhan exits only at that price or better, so it may stay open."
              : "the paper exit is booked at exactly that price."}
          </p>
          {isRealMoney(leg.placed_mode) && (
            <p className="rounded-md border border-rose-500/50 bg-rose-950/50 px-3 py-2 text-xs font-semibold text-rose-200">
              Real money: this sends an exit order to Dhan.
            </p>
          )}
          {problem && (
            <p className="rounded-md border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
              {problem}
            </p>
          )}

          <div className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs tabular-nums dark:border-slate-800 dark:bg-slate-900/80">
            <span className="text-slate-600 dark:text-slate-400">
              Expected P&amp;L ({lotsToExit * leg.lot_size} qty):
            </span>
            <span
              className={`font-mono font-bold ${
                estPnl >= 0
                  ? "text-[#16A34A] dark:text-emerald-400"
                  : "text-[#DC2626] dark:text-rose-400"
              }`}
            >
              {formatSignedInr(estPnl, 2)}
            </span>
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={handleClose}
              className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={isExecuting || !priceValid || lotsToExit < 1}
              onClick={() => void handleConfirm()}
              className="rounded-md bg-amber-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-400 disabled:opacity-50"
            >
              {isExecuting ? "Executing…" : "Confirm Exit"}
            </button>
          </div>
        </div>
      )}
    </dialog>
  );
}
