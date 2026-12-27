import type { OptionChainRow } from "@/lib/api/types";
import { isPriced } from "@/lib/prices";

/** Which price decides the strike at the money: the index, its future, or the synthetic future. */
export type AtmBasis = "spot" | "fut" | "synth";

export interface AtmPrices {
  spot: number;
  futuresPrice: number;
  forwardPrice: number;
}

/** The listed strike nearest this price, or 0 while the price is not known. */
export function nearestStrike(price: number, strikes: readonly number[]): number {
  if (!isPriced(price) || strikes.length === 0) return 0;
  return strikes.reduce((best, k) => (Math.abs(k - price) < Math.abs(best - price) ? k : best));
}

export function basisPrice(basis: AtmBasis, p: AtmPrices): number {
  return { spot: p.spot, fut: p.futuresPrice, synth: p.forwardPrice }[basis];
}

/** The chosen basis and its strike. Without that price it says "spot", so no strike has a wrong name. */
export function atmFor(
  chosen: AtmBasis,
  prices: AtmPrices,
  strikes: readonly number[]
): { basis: AtmBasis; strike: number } {
  const basis = isPriced(basisPrice(chosen, prices)) ? chosen : "spot";
  return { basis, strike: nearestStrike(basisPrice(basis, prices), strikes) };
}

/** Average volatility and combined price at the money, from the sides that have a price. */
export function atTheMoney(row: OptionChainRow | undefined): { atmIv: number; straddlePremium: number } {
  if (!row) return { atmIv: 0, straddlePremium: 0 };
  const ivs = [row.ce_iv, row.pe_iv].filter(isPriced);
  const both = isPriced(row.ce_ltp) && isPriced(row.pe_ltp);
  return {
    atmIv: ivs.length ? Math.round((ivs.reduce((a, b) => a + b, 0) / ivs.length) * 100) / 100 : 0,
    straddlePremium: both ? Math.round((row.ce_ltp + row.pe_ltp) * 100) / 100 : 0,
  };
}
