"use client";

import React from "react";
import type { OptionSide } from "@/lib/api/types";
import { formatCompactOi, formatSignedCompactOi } from "@/lib/format";
import { useMarketStore } from "@/stores/marketStore";
import { useUiStore } from "@/stores/uiStore";

interface OptionChainRowItemProps {
  strike: number;
  isAtm: boolean;
  atmStrike: number;
  maxOi: number;
  cePosition?: { side: OptionSide; lots: number };
  pePosition?: { side: OptionSide; lots: number };
  onAddLeg: (strike: number, optionType: "CE" | "PE", side: OptionSide) => void;
  onRowContextMenu: (
    e: React.MouseEvent<HTMLTableRowElement>,
    strike: number
  ) => void;
}

export const OptionChainRowItem = React.memo(function OptionChainRowItem({
  strike,
  isAtm,
  atmStrike,
  maxOi,
  cePosition,
  pePosition,
  onAddLeg,
  onRowContextMenu,
}: OptionChainRowItemProps) {
  const row = useMarketStore((s) => s.rowsByStrike[strike]);
  const addons = useUiStore((s) => s.addons);

  if (!row) return null;

  const ceItm = strike < atmStrike;
  const peItm = strike > atmStrike;

  const ceOiPct = Math.min(100, Math.round((row.ce_oi / Math.max(maxOi, 1)) * 100));
  const peOiPct = Math.min(100, Math.round((row.pe_oi / Math.max(maxOi, 1)) * 100));

  const ceBg = isAtm
    ? "bg-teal-950/60"
    : ceItm
      ? "bg-[#151d2e]"
      : "bg-[#0d131f]";
  const peBg = isAtm
    ? "bg-teal-950/60"
    : peItm
      ? "bg-[#151d2e]"
      : "bg-[#0d131f]";

  const hoverSummary = addons.showGreeksTooltip
    ? `${strike} | CE Bid ${row.ce_bid.toFixed(2)} / Ask ${row.ce_ask.toFixed(2)} | OI ${formatCompactOi(row.ce_oi)} (${formatSignedCompactOi(row.ce_oi_change)}) | θ ${row.ce_theta.toFixed(1)} · PE Bid ${row.pe_bid.toFixed(2)} / Ask ${row.pe_ask.toFixed(2)} | OI ${formatCompactOi(row.pe_oi)} (${formatSignedCompactOi(row.pe_oi_change)}) | θ ${row.pe_theta.toFixed(1)} · Right-click for quick actions`
    : "Right-click row for quick actions";

  return (
    <tr
      data-strike={strike}
      title={hoverSummary}
      onContextMenu={(e) => onRowContextMenu(e, strike)}
      className={`group cursor-context-menu border-b border-slate-800/80 text-[11px] tabular-nums transition-colors hover:bg-slate-800/60 ${
        isAtm ? "ring-1 ring-inset ring-teal-500/50" : ""
      }`}
    >
      {/* CALL LTP (Δ) + B/S */}
      <td className={`px-2 py-1.5 ${ceBg}`}>
        <div className="flex items-center justify-between gap-1">
          <div className="flex items-center gap-0.5">
            <button
              type="button"
              aria-label={`Buy ${strike} CE`}
              onClick={() => onAddLeg(strike, "CE", "BUY")}
              className={`rounded border px-1.5 py-0.5 text-[10px] font-bold transition-all ${
                cePosition?.side === "BUY"
                  ? "border-emerald-400 bg-emerald-600 text-white"
                  : "border-emerald-500/40 bg-emerald-600/20 text-emerald-300 opacity-85 hover:bg-emerald-600 hover:text-white group-hover:opacity-100"
              }`}
            >
              B{cePosition?.side === "BUY" ? ` ${cePosition.lots}` : ""}
            </button>
            <button
              type="button"
              aria-label={`Sell ${strike} CE`}
              onClick={() => onAddLeg(strike, "CE", "SELL")}
              className={`rounded border px-1.5 py-0.5 text-[10px] font-bold transition-all ${
                cePosition?.side === "SELL"
                  ? "border-rose-400 bg-rose-600 text-white"
                  : "border-rose-500/40 bg-rose-600/20 text-rose-300 opacity-85 hover:bg-rose-600 hover:text-white group-hover:opacity-100"
              }`}
            >
              S{cePosition?.side === "SELL" ? ` ${cePosition.lots}` : ""}
            </button>
          </div>
          <div className="text-right font-mono">
            <span className="font-semibold text-slate-100">{row.ce_ltp.toFixed(1)}</span>
            {addons.showDelta && (
              <span className="ml-1 text-[10px] text-slate-400">
                ({row.ce_delta.toFixed(2)})
              </span>
            )}
          </div>
        </div>
      </td>

      {/* CALL IV + OI Bar facing Center Strike */}
      <td className={`relative px-2 py-1.5 text-right ${ceBg}`}>
        {addons.showOiBars && (
          <div
            className="pointer-events-none absolute inset-y-1 right-0 rounded-l bg-rose-500/25"
            style={{ width: `${ceOiPct}%` }}
          />
        )}
        <div className="relative z-10 flex items-center justify-end gap-1.5">
          <span className="text-[10px] text-slate-400">
            {formatCompactOi(row.ce_oi)}
          </span>
          {addons.showIv && (
            <span className="w-8 font-mono text-slate-300">{row.ce_iv.toFixed(1)}</span>
          )}
        </div>
      </td>

      {/* CENTER STRIKE */}
      <th
        scope="row"
        className={`border-x border-slate-800 px-2.5 py-1.5 text-center font-mono text-xs font-bold ${
          isAtm
            ? "bg-teal-900/70 text-teal-200"
            : "bg-[#0a101b] text-slate-200"
        }`}
      >
        <div className="flex flex-col items-center leading-tight">
          <span>{strike}</span>
          {isAtm && <span className="text-[9px] font-semibold text-teal-300">(ATM)</span>}
        </div>
      </th>

      {/* PUT IV + OI Bar facing Center Strike */}
      <td className={`relative px-2 py-1.5 text-left ${peBg}`}>
        {addons.showOiBars && (
          <div
            className="pointer-events-none absolute inset-y-1 left-0 rounded-r bg-emerald-500/25"
            style={{ width: `${peOiPct}%` }}
          />
        )}
        <div className="relative z-10 flex items-center justify-start gap-1.5">
          {addons.showIv && (
            <span className="w-8 font-mono text-slate-300">{row.pe_iv.toFixed(1)}</span>
          )}
          <span className="text-[10px] text-slate-400">
            {formatCompactOi(row.pe_oi)}
          </span>
        </div>
      </td>

      {/* PUT LTP (Δ) + B/S */}
      <td className={`px-2 py-1.5 ${peBg}`}>
        <div className="flex items-center justify-between gap-1">
          <div className="text-left font-mono">
            <span className="font-semibold text-slate-100">{row.pe_ltp.toFixed(1)}</span>
            {addons.showDelta && (
              <span className="ml-1 text-[10px] text-slate-400">
                ({row.pe_delta.toFixed(2)})
              </span>
            )}
          </div>
          <div className="flex items-center gap-0.5">
            <button
              type="button"
              aria-label={`Buy ${strike} PE`}
              onClick={() => onAddLeg(strike, "PE", "BUY")}
              className={`rounded border px-1.5 py-0.5 text-[10px] font-bold transition-all ${
                pePosition?.side === "BUY"
                  ? "border-emerald-400 bg-emerald-600 text-white"
                  : "border-emerald-500/40 bg-emerald-600/20 text-emerald-300 opacity-85 hover:bg-emerald-600 hover:text-white group-hover:opacity-100"
              }`}
            >
              B{pePosition?.side === "BUY" ? ` ${pePosition.lots}` : ""}
            </button>
            <button
              type="button"
              aria-label={`Sell ${strike} PE`}
              onClick={() => onAddLeg(strike, "PE", "SELL")}
              className={`rounded border px-1.5 py-0.5 text-[10px] font-bold transition-all ${
                pePosition?.side === "SELL"
                  ? "border-rose-400 bg-rose-600 text-white"
                  : "border-rose-500/40 bg-rose-600/20 text-rose-300 opacity-85 hover:bg-rose-600 hover:text-white group-hover:opacity-100"
              }`}
            >
              S{pePosition?.side === "SELL" ? ` ${pePosition.lots}` : ""}
            </button>
          </div>
        </div>
      </td>
    </tr>
  );
});
