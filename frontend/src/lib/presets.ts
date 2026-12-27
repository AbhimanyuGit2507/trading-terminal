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
  bias: "Neutral" | "Bullish" | "Bearish" | "Volatility";
}

export const STRATEGY_PRESETS: PresetDefinition[] = [
  { key: "short_straddle", label: "Short Straddle", bias: "Neutral" },
  { key: "long_straddle", label: "Long Straddle", bias: "Volatility" },
  { key: "short_strangle", label: "Short Strangle", bias: "Neutral" },
  { key: "iron_fly", label: "Iron Fly", bias: "Neutral" },
  { key: "iron_condor", label: "Iron Condor", bias: "Neutral" },
  { key: "bull_call_spread", label: "Bull Call Spread", bias: "Bullish" },
  { key: "bear_put_spread", label: "Bear Put Spread", bias: "Bearish" },
  { key: "calendar_spread", label: "Calendar Spread", bias: "Neutral" },
];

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

  const wanted: Record<PresetKey, () => Array<StrategyLeg | null>> = {
    short_straddle: () => [leg("CE", "SELL"), leg("PE", "SELL")],
    long_straddle: () => [leg("CE", "BUY"), leg("PE", "BUY")],
    short_strangle: () => [leg("CE", "SELL", 2), leg("PE", "SELL", -2)],
    iron_fly: () => [leg("CE", "SELL"), leg("PE", "SELL"), leg("CE", "BUY", 4), leg("PE", "BUY", -4)],
    iron_condor: () => [leg("CE", "SELL", 2), leg("CE", "BUY", 5), leg("PE", "SELL", -2), leg("PE", "BUY", -5)],
    bull_call_spread: () => [leg("CE", "BUY"), leg("CE", "SELL", 3)],
    bear_put_spread: () => [leg("PE", "BUY"), leg("PE", "SELL", -3)],
    calendar_spread: () => [leg("CE", "SELL"), farChain ? leg("CE", "BUY", 0, farChain) : null],
  };
  const legs = wanted[preset]();
  return legs.every((l) => l !== null) ? legs : [];
}
