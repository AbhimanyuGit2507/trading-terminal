"use client";

import { AlertNote, LegLevel } from "@/components/portfolio/GuardControls";
import { Slippage } from "@/components/ui/Slippage";
import { SyncTag } from "@/components/ui/SyncTag";
import type { DhanSync, StrategyGuard, StrategySlippage } from "@/lib/api/types";
import { contractSync } from "@/lib/dhanSync";
import { formatSignedInr, pnlColor } from "@/lib/format";
import { SLIPPAGE_HELP } from "@/lib/guards";
import { isRealMoney } from "@/lib/orders/book";
import type { LegPortfolioMetrics } from "@/lib/portfolio/portfolioCalc";
import { NO_PRICE, showWith } from "@/lib/prices";

export function contractLabel(optionType: "CE" | "PE" | "FUT", strike: number | null | undefined, expiry: string): string {
  const day = expiry.slice(5);
  return optionType === "FUT" || strike == null ? `${day} FUT` : `${strike} ${optionType} (${day})`;
}

const TH = "py-1.5 pr-3 text-right";

/** The open options of one strategy, with their own stop losses and targets. */
export function OpenLegs({ legs, guard, slippage, sync }: {
  legs: LegPortfolioMetrics[];
  guard?: StrategyGuard;
  slippage?: StrategySlippage;
  sync: DhanSync | null;
}) {
  const anyReal = legs.some((l) => isRealMoney(l.leg.placed_mode));
  return (
    <div className="overflow-x-auto">
      <table className="w-full whitespace-nowrap text-left text-[11px] tabular-nums">
        <thead>
          <tr className="border-b border-slate-800 text-[11px] uppercase tracking-wider text-slate-400">
            <th className="py-1.5 pr-3">Side</th>
            <th className="py-1.5 pr-3">Lots (Qty)</th>
            <th className="py-1.5 pr-3">Contract</th>
            {anyReal && <th className="py-1.5 pr-3">Dhan</th>}
            <th className={TH}>Entry</th>
            <th className={TH}>LTP</th>
            <th className={TH}>MTM P&amp;L</th>
            <th className={TH}>SL</th>
            <th className={TH}>Target</th>
            <th className={TH} title={SLIPPAGE_HELP}>
              Slippage %
            </th>
            <th className={TH}>Chg %</th>
            <th className={TH}>IV %</th>
            <th className={TH}>Δ</th>
            <th className="py-1.5 text-right">θ/day</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-800/50">
          {legs.map((lm) => {
            const { leg } = lm;
            const own = guard?.legs.find((l) => l.leg_id === leg.leg_id);
            const label = isRealMoney(leg.placed_mode) ? contractSync(sync, leg.contract_id) : null;
            const alerts = guard?.alerts.filter((a) => a.leg_id === leg.leg_id) ?? [];
            return (
              <tr key={leg.leg_id} className="hover:bg-slate-900/40">
                <td className="py-1.5 pr-3">
                  <span
                    className={`inline-block rounded px-1.5 py-0.5 text-[11px] font-bold ${
                      leg.side === "BUY" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"
                    }`}
                  >
                    {leg.side}
                  </span>
                </td>
                <td className="py-1.5 pr-3 text-slate-300">
                  {leg.lots}L ({Math.abs(lm.signedQty)})
                </td>
                <td className="py-1.5 pr-3 font-medium text-slate-100">
                  {contractLabel(leg.option_type, leg.strike, leg.expiry)}
                  {!leg.placed_mode && <span className="ml-1.5 text-slate-400">not placed</span>}
                  {guard && alerts.map((a) => (
                    <span key={a.level} className="mt-1 block">
                      <AlertNote guard={guard} alert={a} />
                    </span>
                  ))}
                </td>
                {anyReal && <td className="min-w-36 max-w-64 whitespace-normal py-1.5 pr-3">{label && <SyncTag {...label} />}</td>}
                <td className="py-1.5 pr-3 text-right text-slate-300">₹{leg.entry_price.toFixed(2)}</td>
                <td className="py-1.5 pr-3 text-right font-medium text-white">
                  <span title={lm.hasPrice ? undefined : "No price is available right now"}>{lm.hasPrice ? `₹${lm.ltp.toFixed(2)}` : NO_PRICE}</span>
                </td>
                <td className={`py-1.5 pr-3 text-right font-semibold ${pnlColor(lm.unrealizedPnl)}`}>
                  {lm.hasPrice ? formatSignedInr(lm.unrealizedPnl, 0) : NO_PRICE}
                </td>
                {(["stop", "target"] as const).map((kind) => (
                  <td key={kind} className="py-1.5 pr-3 text-right">
                    {guard && own ? (
                      <LegLevel guard={guard} leg={own} kind={kind} builder={kind === "stop" ? leg.stop_loss_price : leg.target_price} />
                    ) : (
                      <span title="Levels are for open paper and real trades" className="text-slate-500">
                        --
                      </span>
                    )}
                  </td>
                ))}
                <td className="py-1.5 pr-3 text-right">
                  <Slippage pct={slippage?.legs.find((l) => l.contract_id === leg.contract_id)?.slippage_pct} />
                </td>
                <td className={`py-1.5 pr-3 text-right ${pnlColor(lm.priceChangePct)}`}>
                  {lm.hasPrice ? `${lm.priceChangePct >= 0 ? "+" : ""}${lm.priceChangePct.toFixed(1)}%` : NO_PRICE}
                </td>
                <td className="py-1.5 pr-3 text-right text-slate-400">
                  {leg.option_type === "FUT" ? "—" : lm.ivPct > 0 ? `${lm.ivPct.toFixed(1)}%` : NO_PRICE}
                </td>
                <td className="py-1.5 pr-3 text-right text-slate-300">{showWith(lm.ltp, lm.delta, 1)}</td>
                <td className={`py-1.5 text-right ${pnlColor(lm.theta)}`}>
                  {lm.hasPrice && lm.theta >= 0 ? "+" : ""}
                  {showWith(lm.ltp, lm.theta, 0)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
