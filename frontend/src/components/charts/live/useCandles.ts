import { useEffect, useState } from "react";
import { type Candles, getCandles } from "@/lib/api/candles";
import { askSince, mergeCandles } from "@/lib/liveChart";
import { inUse } from "@/lib/rest";
import { useMarketStore } from "@/stores/marketStore";

const OPEN_MS = 1000;
const CLOSED_MS = 15_000;
const KEPT_SYMBOLS = 6;

/** So that coming back to a symbol shows its candles at once. */
const kept = new Map<string, Candles>();

function keep(symbol: string, candles: Candles): void {
  kept.delete(symbol);
  kept.set(symbol, candles);
  if (kept.size > KEPT_SYMBOLS) kept.delete(kept.keys().next().value!);
}

/** All three series of a symbol, kept up to date by one question a second while the market is open. */
export function useCandles(symbol: string): { candles: Candles | null; problem: string | null } {
  const [state, setState] = useState<{ symbol: string; candles: Candles | null; problem: string | null } | null>(null);

  useEffect(() => {
    let stopped = false;
    let busy = false;
    let round = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const ask = async () => {
      clearTimeout(timer);
      if (stopped || busy) return;
      if (document.hidden) return; // carries on when the page is seen again
      let wait = 2000;
      if (inUse()) {
        busy = true;
        const have = kept.get(symbol) ?? null;
        const since = askSince(have, round, Date.now() / 1000);
        try {
          const got = mergeCandles(have, await getCandles(symbol, since), since === undefined);
          round += 1;
          keep(symbol, got);
          if (!stopped) {
            setState((s) => (s?.symbol === symbol && s.candles === got && !s.problem ? s : { symbol, candles: got, problem: null }));
          }
          wait = useMarketStore.getState().marketSchedule?.is_market_open_now === false ? CLOSED_MS : OPEN_MS;
        } catch (err) {
          const problem = err instanceof Error ? err.message : "The candles could not be loaded.";
          if (!stopped) setState({ symbol, candles: have, problem });
          wait = 5000;
        }
        busy = false;
      }
      if (!stopped) timer = setTimeout(() => void ask(), wait);
    };
    const onVisible = () => void ask();
    document.addEventListener("visibilitychange", onVisible);
    void ask();
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [symbol]);

  return state?.symbol === symbol ? state : { candles: kept.get(symbol) ?? null, problem: null };
}
