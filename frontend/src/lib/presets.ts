import type {
  ExchangeSegment,
  MarketSymbol,
  OptionChainRow,
  OptionChainSnapshot,
  OptionSide,
  StrategyLeg,
} from "./api/types";
import { isPriced } from "./prices";
import { isIndex } from "./stocks";
import type { ShapeLeg } from "./strategyShape";

export type PresetKey =
  | "short_straddle"
  | "long_straddle"
  | "short_strangle"
  | "iron_fly"
  | "iron_condor"
  | "bull_call_spread"
  | "bear_put_spread"
  | "calendar_spread";

export interface PresetDefinition {
  key: PresetKey;
  label: string;
  about: string;
}

export const STRATEGY_PRESETS: PresetDefinition[] = [
  { key: "short_straddle", label: "Short Straddle", about: "Sells the call and the put at the money. Earns when the price hardly moves." },
  { key: "long_straddle", label: "Long Straddle", about: "Buys the call and the put at the money. Needs a big move, either way." },
  { key: "short_strangle", label: "Short Strangle", about: "Sells a call and a put two strikes away. Less money than a straddle, more room." },
  { key: "iron_fly", label: "Iron Fly", about: "A short straddle with a bought call and put as protection." },
  { key: "iron_condor", label: "Iron Condor", about: "A short strangle with a bought call and put as protection." },
  { key: "bull_call_spread", label: "Bull Call Spread", about: "Buys a call and sells a higher one, which makes it cheaper." },
  { key: "bear_put_spread", label: "Bear Put Spread", about: "Buys a put and sells a lower one, which makes it cheaper." },
  { key: "calendar_spread", label: "Calendar Spread", about: "Sells a call of this expiry and buys the same one of the next expiry." },
];

const sell = (kind: "CE" | "PE", offset = 0): ShapeLeg => ({ side: "SELL", kind, offset });
const buy = (kind: "CE" | "PE", offset = 0): ShapeLeg => ({ side: "BUY", kind, offset });

/** Strikes counted from the one at the money. */
export const PRESET_LEGS: Record<PresetKey, ShapeLeg[]> = {
  short_straddle: [sell("CE"), sell("PE")],
  long_straddle: [buy("CE"), buy("PE")],
  short_strangle: [sell("CE", 2), sell("PE", -2)],
  iron_fly: [sell("CE"), sell("PE"), buy("CE", 4), buy("PE", -4)],
  iron_condor: [sell("CE", 2), buy("CE", 5), sell("PE", -2), buy("PE", -5)],
  bull_call_spread: [buy("CE"), sell("CE", 3)],
  bear_put_spread: [buy("PE"), sell("PE", -3)],
  calendar_spread: [sell("CE"), { ...buy("CE"), later: true }],
};

function makeLegFromRow(
  row: OptionChainRow,
  optionType: "CE" | "PE",
  side: OptionSide,
  lots: number,
  snapshot: {
    symbol: MarketSymbol;
    exchange: ExchangeSegment;
    expiry: string;
    lot_size: number;
    forward_price: number;
    as_of: string;
  }
): StrategyLeg {
  const isCall = optionType === "CE";
  return {
    leg_id: crypto.randomUUID(),
    contract_id: isCall ? row.ce_contract_id : row.pe_contract_id,
    symbol: snapshot.symbol,
    exchange: snapshot.exchange,
    expiry: snapshot.expiry,
    strike: row.strike,
    option_type: optionType,
    side,
    lots,
    lot_size: snapshot.lot_size,
    entry_price: isCall ? row.ce_ltp : row.pe_ltp,
    entry_iv: (isCall ? row.ce_iv : row.pe_iv) / 100.0,
    forward_at_base: snapshot.forward_price,
    entry_time: snapshot.as_of,
    enabled: true,
    status: "OPEN",
  };
}

/** The legs of a preset, or none at all if any of them has no price. Half a spread is another trade. */
export function buildPresetLegs(
  preset: PresetKey,
  chain: OptionChainSnapshot,
  farChain?: OptionChainSnapshot | null,
  lots = 1
): StrategyLeg[] {
  if (chain.rows.length === 0) return [];
  const byStrike = new Map(chain.rows.map((r) => [r.strike, r]));
  const atm = chain.rows.reduce((best, r) =>
    Math.abs(r.strike - chain.atm_strike) < Math.abs(best.strike - chain.atm_strike) ? r : best
  ).strike;

  const listed = [...byStrike.keys()].sort((a, b) => a - b);
  /**
   * Index strikes are counted in exchange steps, so a missing one is never swapped for another.
   * Stocks have uneven steps, so theirs are counted along the list the exchange gives.
   */
  const leg = (type: "CE" | "PE", side: OptionSide, steps = 0, from = chain): StrategyLeg | null => {
    const strike = isIndex(chain.symbol) ? atm + steps * chain.strike_step : listed[listed.indexOf(atm) + steps];
    const row = from === chain ? byStrike.get(strike) : from.rows.find((r) => r.strike === strike);
    if (!row || !isPriced(type === "CE" ? row.ce_ltp : row.pe_ltp)) return null;
    return makeLegFromRow(row, type, side, lots, from);
  };

  const legs = PRESET_LEGS[preset].map((l) => (l.later ? farChain ? leg(l.kind, l.side, l.offset, farChain) : null : leg(l.kind, l.side, l.offset)));
  return legs.every((l) => l !== null) ? legs : [];
}
