import { getOptionChain } from "@/lib/api/client";
import { dropWarning, holdsDhanWork } from "@/lib/orders/book";
import { type PresetKey, buildPresetLegs } from "@/lib/presets";
import { chosenAtmStrike } from "@/stores/atm";
import { useMarketStore } from "@/stores/marketStore";
import { useStrategyStore } from "@/stores/strategyStore";

/** Puts a ready-made strategy into the Builder at the prices now. It places no order. True if it is there. */
export async function applyPreset(key: PresetKey, label: string): Promise<boolean> {
  const say = useStrategyStore.getState().setLastExecutionNotice;
  const market = useMarketStore.getState();
  const snap = market.getCurrentSnapshot();
  if (!snap || snap.rows.length === 0) {
    say("There are no option prices right now, so a preset can't be built.", "err");
    return false;
  }
  const { legs } = useStrategyStore.getState();
  // With real trades on screen a preset is added beside them, so nothing is lost.
  const warning = holdsDhanWork(legs) ? null : dropWarning(legs);
  if (warning && !window.confirm(warning)) return false;
  try {
    const next = key === "calendar_spread" ? market.expiries.find((e) => e.expiry_date > market.selectedChainExpiry) : undefined;
    const far = next ? await getOptionChain(market.symbol, next.expiry_date, market.asOfIso || undefined) : null;
    const generated = buildPresetLegs(key, { ...snap, atm_strike: chosenAtmStrike() }, far, 1);
    if (generated.length === 0) {
      say(`${label} can't be built: at least one of its strikes has no price right now.`, "err");
      return false;
    }
    useStrategyStore.getState().replaceWithLegs(generated, `${market.symbol} ${label}`);
    return true;
  } catch (err) {
    say(`${label} failed: ${err instanceof Error ? err.message : "no prices"}`, "err");
    return false;
  }
}
