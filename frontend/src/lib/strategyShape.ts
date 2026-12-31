import type { BacktestLegRule, BacktestRunRequest, StrategyResponse } from "@/lib/api/types";
import { type QuantLeg, evaluatePayoff, greeksBlack76Scalar, priceBlack76Scalar } from "@/lib/quant";

/** The market a strategy earns in. */
export type MarketView = "rise" | "fall" | "quiet" | "move";

export interface Shape {
  /** Index price and result at expiry. */
  curves: Array<Array<[number, number]>>;
  view: MarketView;
  /** False when a big move can cost any amount. */
  lossLimited: boolean;
}

export interface ShapeLeg {
  side: "BUY" | "SELL";
  kind: "CE" | "PE";
  /** Strikes above the one at the money. */
  offset: number;
  lots?: number;
  /** Bought or sold for the expiry after. */
  later?: boolean;
}

// A pretend index with ordinary weekly options. Only the form of the picture comes from it: no number of it is ever shown.
const SPOT = 25_000;
const STEP = 50;
const IV = 0.12;
const START = "2026-01-06T04:00:00Z";
const EXPIRY = "2026-01-13";
const LATER = "2026-01-20";
const YEARS = 7 / 365;
const FARTHEST = 60;

/** Options sold without as many bought ones lose more the further the price goes, a sold put as well as a sold call. */
function isLossLimited(legs: QuantLeg[]): boolean {
  const net = (type: QuantLeg["option_type"]) =>
    legs.filter((l) => l.option_type === type).reduce((sum, l) => sum + (l.side === "BUY" ? 1 : -1) * l.lots * l.lot_size, 0);
  return net("CE") + net("FUT") >= 0 && net("PE") - net("FUT") >= 0;
}

function curveOf(legs: QuantLeg[], spot: number, start: string): { points: Array<[number, number]>; lossLimited: boolean } {
  const found = evaluatePayoff({ spot, legs, baseDtIso: start });
  const farthest = Math.max(0, ...legs.map((l) => (l.strike == null ? 0 : Math.abs(l.strike - spot))));
  const reach = Math.max(1.6 * farthest, 1.5 * (found.sd_1_high - spot)); // the part where something happens
  return {
    points: found.points
      .filter((p) => Number.isFinite(p.expiry_pnl) && Math.abs(p.spot - spot) <= reach)
      .map((p) => [p.spot, p.expiry_pnl]),
    lossLimited: isLossLimited(legs),
  };
}

/** Compares the middle with a fall and a rise of the same size. */
export function viewOf(points: Array<[number, number]>, spot: number): MarketView {
  const at = (price: number) =>
    points.reduce((best, p) => (Math.abs(p[0] - price) < Math.abs(best[0] - price) ? p : best))[1];
  const reach = Math.min(spot - points[0]![0], points[points.length - 1]![0] - spot) * 0.8;
  const [low, middle, high] = [at(spot - reach), at(spot), at(spot + reach)];
  const small = 0.05 * (Math.max(low, middle, high) - Math.min(low, middle, high));
  if (middle - low > small && middle - high > small) return "quiet";
  if (low - middle > small && high - middle > small) return "move";
  return high >= low ? "rise" : "fall";
}

function pretendLegs(legs: ShapeLeg[]): QuantLeg[] {
  return legs.map((l, i) => {
    const strike = SPOT + l.offset * STEP;
    return {
      leg_id: String(i),
      symbol: "NIFTY",
      expiry: l.later ? LATER : EXPIRY,
      option_type: l.kind,
      side: l.side,
      lots: l.lots ?? 1,
      lot_size: 1,
      strike,
      entry_price: priceBlack76Scalar(SPOT, strike, l.later ? YEARS * 2 : YEARS, IV, l.kind),
      entry_iv: IV,
      forward_at_base: SPOT,
      enabled: true,
      status: "OPEN",
    };
  });
}

/** The picture of a ready-made strategy, whose strikes are only distances from the money. */
export function shapeOf(legs: ShapeLeg[]): Shape {
  const { points, lossLimited } = curveOf(pretendLegs(legs), SPOT, START);
  return { curves: [points], view: viewOf(points, SPOT), lossLimited };
}

/** Roughly how many strikes away a rule would choose its option. */
function offsetOf(leg: BacktestLegRule): number {
  const way = leg.option_type === "CE" ? 1 : -1;
  if (leg.strike_selection === "ATM_OFFSET") return leg.strike_offset;
  if (leg.strike_selection === "STRADDLE_WIDTH") {
    const straddle = 2 * priceBlack76Scalar(SPOT, SPOT, YEARS, IV, "CE");
    return way * Math.round((leg.target_value * straddle) / STEP);
  }
  const missed = (offset: number) => {
    const strike = SPOT + offset * STEP;
    const value =
      leg.strike_selection === "DELTA"
        ? Math.abs(greeksBlack76Scalar(SPOT, strike, YEARS, IV, leg.option_type).delta)
        : priceBlack76Scalar(SPOT, strike, YEARS, IV, leg.option_type);
    return Math.abs(value - Math.abs(leg.target_value));
  };
  const all = Array.from({ length: 2 * FARTHEST + 1 }, (_, i) => i - FARTHEST);
  return all.reduce((best, offset) => (missed(offset) < missed(best) ? offset : best), 0);
}

/** A strategy for past prices. One that waits for a breakout trades other legs after a rise than after a fall: two curves. */
export function shapeOfRules(request: BacktestRunRequest): Shape {
  const legs = request.legs.map((l) => ({ side: l.side, kind: l.option_type, offset: offsetOf(l), lots: l.lots, when: l.when }));
  const oneWay = request.breakout?.watch === "INDEX" && legs.some((l) => l.when === "UP" || l.when === "DOWN");
  if (!oneWay) return shapeOf(legs);
  const sides = [legs.filter((l) => l.when !== "DOWN"), legs.filter((l) => l.when !== "UP")].filter((side) => side.length > 0).map(shapeOf);
  return {
    curves: sides.map((s) => s.curves[0]!),
    view: sides.length > 1 ? "move" : sides[0]!.view,
    lossLimited: sides.every((s) => s.lossLimited),
  };
}

/** A saved strategy at its own strikes and prices. Once everything is closed, what it was. Null if it holds nothing. */
export function shapeOfSaved(saved: StrategyResponse): Shape | null {
  const open = saved.legs.filter((l) => l.status === "OPEN" && l.enabled);
  const legs: QuantLeg[] =
    open.length > 0
      ? open.map((l) => ({ ...l, strike: l.strike ?? null }))
      : saved.closed_legs.map((l) => ({
          leg_id: l.leg_id,
          symbol: l.symbol,
          expiry: l.expiry,
          option_type: l.option_type,
          side: l.side,
          lots: l.lots_closed,
          lot_size: l.lot_size,
          strike: l.strike ?? null,
          entry_price: l.entry_price,
          entry_iv: 0,
          enabled: true,
          status: "OPEN",
        }));
  if (legs.length === 0) return null;
  const strikes = legs.map((l) => l.strike).filter((k): k is number => k != null);
  const spot = legs.find((l) => l.forward_at_base)?.forward_at_base ?? (strikes.length ? strikes.reduce((a, b) => a + b, 0) / strikes.length : legs[0]!.entry_price);
  if (!(spot > 0)) return null;
  const start = open.map((l) => l.entry_time).filter((t): t is string => Boolean(t)).sort()[0] ?? saved.created_at;
  const { points, lossLimited } = curveOf(legs, spot, start);
  return points.length > 1 ? { curves: [points], view: viewOf(points, spot), lossLimited } : null;
}
