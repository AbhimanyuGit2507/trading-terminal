import { getEffectiveLegs, isRealMoney } from "@/lib/orders/book";
import type { LegQuote, StrategyLeg, StrategyResponse } from "@/lib/api/types";
import { isPriced } from "@/lib/prices";

export interface LegPortfolioMetrics {
  leg: StrategyLeg;
  signedQty: number;
  /** 0 when nobody has a price for it now. */
  ltp: number;
  hasPrice: boolean;
  ivPct: number;
  priceChangePct: number;
  unrealizedPnl: number;
  delta: number;
  theta: number;
  gamma: number;
  vega: number;
}

export interface StrategyPortfolioMetrics {
  strategy: StrategyResponse;
  openLegs: LegPortfolioMetrics[];
  closedCount: number;
  unrealizedPnl: number;
  realizedPnl: number;
  totalPnl: number;
  netDelta: number;
  netTheta: number;
  netGamma: number;
  netVega: number;
  /** Open legs that have a price now. The others are not in the totals. */
  pricedCount: number;
  isActive: boolean;
}

export interface PortfolioSummary {
  totalStrategies: number;
  activeStrategies: number;
  includedStrategies: number;
  openLegCount: number;
  /** Open legs without a price now. They are not in the profit or loss. */
  unpricedCount: number;
  unrealizedPnl: number;
  realizedPnl: number;
  totalPnl: number;
  netDelta: number;
  netTheta: number;
  netGamma: number;
  netVega: number;
}

export function evaluateStrategyPortfolio(
  strategy: StrategyResponse,
  quotesByContract: Record<string, LegQuote>
): StrategyPortfolioMetrics {
  let unrealizedPnl = 0;
  let netDelta = 0;
  let netTheta = 0;
  let netGamma = 0;
  let netVega = 0;
  let pricedCount = 0;

  const openLegs: LegPortfolioMetrics[] = [];
  const metaMultRaw = Number(
    (strategy.metadata as Record<string, unknown> | undefined)?.lot_multiplier ?? 1
  );
  const metaMult = Number.isFinite(metaMultRaw) && metaMultRaw >= 1 ? Math.floor(metaMultRaw) : 1;

  for (const leg of getEffectiveLegs(strategy.legs, metaMult)) {
    if ((!leg.enabled && !leg.placed_mode) || leg.status !== "OPEN") continue;
    const signedQty = leg.lots * leg.lot_size * (leg.side === "BUY" ? 1 : -1);
    const quote = quotesByContract[leg.contract_id];
    const ltp = quote?.ltp ?? 0;
    const hasPrice = isPriced(ltp);
    if (hasPrice) pricedCount += 1;

    const legMtm = hasPrice ? (ltp - leg.entry_price) * signedQty : 0;
    const priceChangePct =
      hasPrice && leg.entry_price > 0 ? ((ltp - leg.entry_price) / leg.entry_price) * 100 : 0;

    const delta =
      (leg.option_type === "FUT" ? 1 : (quote?.delta ?? 0)) * signedQty;
    const theta =
      (leg.option_type === "FUT" ? 0 : (quote?.theta ?? 0)) * signedQty;
    const gamma =
      (leg.option_type === "FUT" ? 0 : (quote?.gamma ?? 0)) * signedQty;
    const vega =
      (leg.option_type === "FUT" ? 0 : (quote?.vega ?? 0)) * signedQty;

    const ivPct =
      leg.option_type === "FUT"
        ? 0
        : quote?.iv != null && quote.iv > 0
          ? quote.iv > 1.5
            ? quote.iv
            : quote.iv * 100
          : 0;

    unrealizedPnl += legMtm;
    netDelta += delta;
    netTheta += theta;
    netGamma += gamma;
    netVega += vega;

    openLegs.push({
      leg,
      signedQty,
      ltp,
      hasPrice,
      ivPct,
      priceChangePct,
      unrealizedPnl: legMtm,
      delta,
      theta,
      gamma,
      vega,
    });
  }

  const realizedPnl = Number(strategy.realized_pnl ?? 0);
  const totalPnl = unrealizedPnl + realizedPnl;

  return {
    strategy,
    openLegs,
    closedCount: strategy.closed_legs.length,
    unrealizedPnl,
    realizedPnl,
    totalPnl,
    netDelta,
    netTheta,
    netGamma,
    netVega,
    pricedCount,
    isActive: openLegs.length > 0,
  };
}

export type MoneyKind = "REAL" | "PAPER" | "PRACTICE";

/** Real money if anything in it was ever at Dhan, practice if it was traded on past days, else paper. */
export function moneyKind(strategy: StrategyResponse): MoneyKind {
  const legs = [...(strategy.legs ?? []), ...(strategy.closed_legs ?? [])];
  if (legs.some((l) => isRealMoney(l.placed_mode))) return "REAL";
  return strategy.mode === "simulator" ? "PRACTICE" : "PAPER";
}

export function summarizePortfolio(
  rows: StrategyPortfolioMetrics[],
  includedIds: Set<string> | null
): PortfolioSummary {
  let activeStrategies = 0;
  let includedStrategies = 0;
  let openLegCount = 0;
  let unpricedCount = 0;
  let unrealizedPnl = 0;
  let realizedPnl = 0;
  let netDelta = 0;
  let netTheta = 0;
  let netGamma = 0;
  let netVega = 0;

  for (const row of rows) {
    if (row.isActive) activeStrategies += 1;
    if (includedIds && !includedIds.has(row.strategy.id)) continue;
    includedStrategies += 1;
    openLegCount += row.openLegs.length;
    unpricedCount += row.openLegs.length - row.pricedCount;
    unrealizedPnl += row.unrealizedPnl;
    realizedPnl += row.realizedPnl;
    netDelta += row.netDelta;
    netTheta += row.netTheta;
    netGamma += row.netGamma;
    netVega += row.netVega;
  }

  return {
    totalStrategies: rows.length,
    activeStrategies,
    includedStrategies,
    openLegCount,
    unpricedCount,
    unrealizedPnl,
    realizedPnl,
    totalPnl: unrealizedPnl + realizedPnl,
    netDelta,
    netTheta,
    netGamma,
    netVega,
  };
}

