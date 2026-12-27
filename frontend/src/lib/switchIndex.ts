import type { MarketSymbol } from "@/lib/api/types";
import { getIstDateStr } from "@/lib/format";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useStrategyStore } from "@/stores/strategyStore";

/** Show another index or stock: its live chain, or in the simulator its prices of the same past moment. */
export async function switchIndex(next: MarketSymbol): Promise<void> {
  const market = useMarketStore.getState();
  if (next === market.symbol) return;
  const sim = useSimulatorStore.getState();
  if (sim.mode === "simulator") {
    // Nothing of the old index may stay on screen under the new name.
    useMarketStore.setState({ symbol: next, selectedChainExpiry: "", expiries: [], strikes: [], rowsByStrike: {}, spot: 0, atmStrike: 0 });
    const dates = await sim.loadAvailableDates(next);
    const { simDatetimeIso } = useSimulatorStore.getState();
    const sameMoment = dates.includes(getIstDateStr(simDatetimeIso)) ? simDatetimeIso : null;
    const target = sameMoment ?? (dates.length > 0 ? `${dates[dates.length - 1]}T09:20:00+05:30` : simDatetimeIso);
    if (target) await sim.jumpToDateTime(target);
    return;
  }
  try {
    const snap = await market.loadChain(next);
    useStrategyStore.getState().resetWhatIf(snap.spot, snap.as_of);
  } catch {
    // loadChain already shows the error above the workspace
  }
}
