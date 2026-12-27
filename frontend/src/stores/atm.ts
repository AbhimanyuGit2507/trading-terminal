import { atmFor, atTheMoney } from "@/lib/atm";
import { useMarketStore } from "@/stores/marketStore";
import { useUiStore } from "@/stores/uiStore";

function currentAtm(chosen = useUiStore.getState().atmBasis, market = useMarketStore.getState()) {
  return atmFor(chosen, market, market.strikes);
}

/** The strike at the money as chosen in the option chain, for code outside the screen. */
export const chosenAtmStrike = (): number => currentAtm().strike;

/** The strike at the money as chosen in the option chain, with its volatility and straddle price. */
export function useAtm() {
  const chosen = useUiStore((s) => s.atmBasis);
  const strike = useMarketStore((s) => currentAtm(chosen, s).strike);
  const basis = useMarketStore((s) => currentAtm(chosen, s).basis);
  const row = useMarketStore((s) => s.rowsByStrike[strike]);
  return { basis, strike, ...atTheMoney(row) };
}
