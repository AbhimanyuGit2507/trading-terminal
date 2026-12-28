"use client";

import { Receipt } from "lucide-react";
import { formatInr, formatPnl } from "@/lib/format";
import type { MarginBreakdown } from "@/lib/api/types";
import type { PayoffEvaluation } from "@/lib/quant";
import type { PnlUnit } from "@/stores/uiStore";

export interface MetricsRibbonProps {
  evaluation: PayoffEvaluation;
  margin: MarginBreakdown | null;
  isLoadingMargin: boolean;
  includeCharges: boolean;
  onToggleCharges: () => void;
  realizedPnl: number;
  pnlUnit: PnlUnit;
  primaryLotSize: number;
  hasOpenLegs: boolean;
  /** Profit or loss at current prices, the same figure the leg table shows. */
  livePnl: number;
  /** True while the chart is set to another price, time or IV. */
  isWhatIf: boolean;
  /** Legs without a price now; they are not in livePnl. */
  unpriced: number;
}

function formatLakhs(inr: number): string {
  if (inr <= 0) return "₹0";
  if (inr >= 100_000) return `₹${(inr / 100_000).toFixed(2)}L`;
  return formatInr(inr, 0);
}

function formatRoiSuffix(val: number | null, totalMargin: number | null | undefined): string {
  if (val === null || !totalMargin || totalMargin <= 0) return "";
  const pct = (val / totalMargin) * 100;
  return ` (${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%)`;
}

export function MetricsRibbon({
  evaluation,
  margin,
  isLoadingMargin,
  includeCharges,
  onToggleCharges,
  realizedPnl,
  pnlUnit,
  primaryLotSize,
  hasOpenLegs,
  livePnl,
  isWhatIf,
  unpriced,
}: MetricsRibbonProps) {
  const totalMargin = margin?.total_margin ?? 0;
  const charges = includeCharges ? evaluation.estimated_charges : 0;
  const totalCurrentPnl = livePnl - charges;

  const maxProfitStr = !hasOpenLegs
    ? "—"
    : evaluation.max_profit_unlimited
    ? "Unlimited"
    : evaluation.max_profit !== null
    ? `${formatPnl(evaluation.max_profit, pnlUnit, primaryLotSize, { signed: true })}${formatRoiSuffix(evaluation.max_profit, totalMargin)}`
    : "—";

  const maxLossStr = !hasOpenLegs
    ? "—"
    : evaluation.max_loss_unlimited
    ? "Unlimited"
    : evaluation.max_loss !== null
    ? `${formatPnl(evaluation.max_loss, pnlUnit, primaryLotSize, { signed: false })}${formatRoiSuffix(evaluation.max_loss, totalMargin)}`
    : "—";

  const rrStr =
    hasOpenLegs && evaluation.risk_reward !== null
      ? `1 : ${evaluation.risk_reward.toFixed(2)}`
      : "NA";

  const breakevensStr =
    hasOpenLegs && evaluation.breakevens.length > 0
      ? evaluation.breakevens.map((b) => Math.round(b).toLocaleString("en-IN")).join(", ")
      : "—";

  const pnlColor =
    totalCurrentPnl > 0
      ? "text-emerald-400"
      : totalCurrentPnl < 0
      ? "text-rose-400"
      : "text-slate-200";

  return (
    <div className="shrink-0 border-b border-slate-800 bg-[#0e1523] px-2.5 py-1">
      <div className="grid grid-cols-3 gap-x-3 gap-y-0.5 lg:grid-cols-[1fr_1.1fr_1.25fr_1.45fr_1.1fr_1.1fr]">
        <div className="leading-tight">
          <div className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
            Est. Margin
          </div>
          <div className="font-mono text-xs font-semibold text-slate-100">
            {isLoadingMargin ? (
              <span className="text-[11px] text-slate-400">Calc…</span>
            ) : (
              formatLakhs(totalMargin)
            )}
          </div>
        </div>

        <div className="leading-tight">
          <div className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
            P&amp;L (MTM)
          </div>
          <div className={`font-mono text-xs font-semibold ${pnlColor}`}>
            {hasOpenLegs || realizedPnl !== 0
              ? `${formatPnl(totalCurrentPnl, pnlUnit, primaryLotSize, {
                  signed: true,
                })}${formatRoiSuffix(totalCurrentPnl, totalMargin)}`
              : "₹0"}
            {unpriced > 0 && (
              <span className="ml-1 font-sans text-[11px] font-normal text-amber-300">
                without {unpriced} {unpriced === 1 ? "leg that has" : "legs that have"} no price
              </span>
            )}
            {isWhatIf && hasOpenLegs && (
              <span className="ml-1 text-[11px] font-normal text-blue-300">
                What-if:{" "}
                {formatPnl(evaluation.current_mtm_pnl, pnlUnit, primaryLotSize, { signed: true })}
              </span>
            )}
          </div>
        </div>

        <div className="leading-tight">
          <div className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
            Max Profit
          </div>
          <div className="font-mono text-xs font-semibold text-emerald-400">
            {maxProfitStr}
          </div>
        </div>

        <div className="leading-tight">
          <div className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
            Max Loss
          </div>
          <div className="font-mono text-xs font-semibold text-rose-400">
            {maxLossStr}
          </div>
        </div>

        <div className="leading-tight">
          <div className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
            POP &amp; R:R
          </div>
          <div className="font-mono text-xs font-semibold text-slate-100">
            {hasOpenLegs ? `${evaluation.pop.toFixed(1)}%` : "—"}
            <span className="ml-1 text-[11px] font-normal text-slate-400">
              ({rrStr})
            </span>
          </div>
        </div>

        <div className="leading-tight">
          <div className="text-[11px] font-medium uppercase tracking-wide text-slate-400">
            Breakevens
          </div>
          <div
            className="truncate font-mono text-[11px] font-semibold text-slate-200"
            title={breakevensStr}
          >
            {breakevensStr}
          </div>
        </div>
      </div>

      {/* Bottom strip: Net Greeks + Brokerage toggle */}
      <div className="mt-1 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/70 pt-0.5 text-[11px] text-slate-400">
        <div className="flex flex-wrap items-center gap-3 font-mono">
          <span>
            Δ{" "}
            <strong className="text-slate-200">
              {evaluation.net_greeks.delta.toFixed(1)}
            </strong>
          </span>
          <span>
            Θ/day{" "}
            <strong
              className={
                evaluation.net_greeks.theta >= 0
                  ? "text-emerald-400"
                  : "text-rose-400"
              }
            >
              {evaluation.net_greeks.theta >= 0 ? "+" : ""}
              {evaluation.net_greeks.theta.toFixed(0)}
            </strong>
          </span>
          <span>
            Γ{" "}
            <strong className="text-slate-200">
              {evaluation.net_greeks.gamma.toFixed(3)}
            </strong>
          </span>
          <span>
            ν{" "}
            <strong className="text-slate-200">
              {evaluation.net_greeks.vega.toFixed(0)}
            </strong>
          </span>
          {evaluation.sd_1_low > 0 && evaluation.sd_1_high > 0 && (
            <span className="hidden text-slate-400 xl:inline">
              1σ:{" "}
              <span className="text-slate-200">
                {Math.round(evaluation.sd_1_low)} –{" "}
                {Math.round(evaluation.sd_1_high)}
              </span>
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={onToggleCharges}
          className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-medium transition-colors ${
            includeCharges
              ? "border-blue-500/50 bg-blue-600/20 text-blue-300"
              : "border-slate-700 bg-slate-900 text-slate-400 hover:border-slate-600 hover:text-slate-200"
          }`}
          title="Include NSE/BSE brokerage + STT + exchange transaction charges + GST in P&L"
        >
          <Receipt className="h-3 w-3" />
          Charges {includeCharges ? `(-${formatInr(evaluation.estimated_charges, 0)})` : "OFF"}
        </button>
      </div>
    </div>
  );
}
