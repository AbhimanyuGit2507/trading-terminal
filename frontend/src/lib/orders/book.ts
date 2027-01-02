import type {
  BatchOrderRequest,
  ClosedLegRecord,
  ExecutionResult,
  LegQuote,
  OptionSide,
  StrategyLeg,
  TradingMode,
} from "@/lib/api/types";
import { isPriced } from "@/lib/prices";

/**
 * A leg is one of three things:
 *  - a plan: `placed_mode` empty. Free to edit; its P&L is what-if.
 *  - pending: `pending_action` set. An order was sent and the result is not final yet.
 *  - placed: `placed_mode` says where it was executed. Only an exit can change it.
 */
export interface Book {
  legs: StrategyLeg[];
  closedLegs: ClosedLegRecord[];
  realizedPnl: number;
}

export interface BookChange {
  book: Book;
  changed: boolean;
  filledLots: number;
  realized: number;
  problems: string[];
}

const FINAL = new Set(["TRADED", "FILLED", "REJECTED", "CANCELLED", "EXPIRED"]);

export function round2(v: number): number {
  return Math.round(v * 100) / 100;
}

export function isDhanMode(mode: string | null | undefined): boolean {
  return mode === "DHAN_LIVE" || mode === "DHAN_SANDBOX" || mode === "LIVE" || mode === "SANDBOX";
}

export function isRealMoney(mode: string | null | undefined): boolean {
  return mode === "DHAN_LIVE" || mode === "LIVE";
}

export function isPlan(leg: StrategyLeg): boolean {
  return !leg.placed_mode && !leg.pending_action;
}

export function legLabel(leg: Pick<StrategyLeg, "strike" | "symbol" | "option_type">): string {
  return leg.option_type === "FUT" ? `${leg.symbol} FUT` : `${leg.strike} ${leg.option_type}`;
}

export function closingSide(side: OptionSide): OptionSide {
  return side === "BUY" ? "SELL" : "BUY";
}

export function legPnl(leg: StrategyLeg, price: number, lots = leg.lots): number {
  const diff = leg.side === "BUY" ? price - leg.entry_price : leg.entry_price - price;
  return round2(diff * lots * leg.lot_size);
}

/** The lot multiplier scales plans only. A placed leg already has its real size. */
export function getEffectiveLegs(legs: StrategyLeg[], lotMultiplier: number): StrategyLeg[] {
  const mult = Math.max(1, Math.floor(lotMultiplier));
  if (mult === 1) return legs;
  return legs.map((l) => (isPlan(l) ? { ...l, lots: l.lots * mult } : l));
}

/** True if real orders stand behind these legs, so they can't just be dropped or deleted. */
export function holdsDhanWork(legs: StrategyLeg[]): boolean {
  return legs.some((l) => Boolean(l.pending_action) || isDhanMode(l.placed_mode));
}

/**
 * What the user must agree to before these legs leave the screen, or null when nothing is lost.
 * Paper trades live only in the strategy on screen, so what was not saved is forgotten.
 */
export function dropWarning(legs: StrategyLeg[]): string | null {
  const atDhan = legs.filter((l) => l.pending_action || isDhanMode(l.placed_mode));
  if (atDhan.length > 0)
    return `${atDhan.map(legLabel).join(", ")} was sent to Dhan. Removing it here does NOT close it: the position stays open at Dhan. Remove it from this screen anyway?`;
  const paper = legs.filter((l) => l.placed_mode && l.status === "OPEN");
  return paper.length > 0
    ? `${paper.map(legLabel).join(", ")} is an open paper trade. What you have not saved is lost. Go on?`
    : null;
}

/** A copy that is a plan again: nothing executed, pending or booked. */
export function asPlan(leg: StrategyLeg): StrategyLeg {
  return {
    ...leg,
    leg_id: crypto.randomUUID(),
    placed_mode: null,
    pending_action: null,
    pending_key: null,
    pending_lots: null,
    entry_time: null,
    stop_loss_price: null,
    target_price: null,
    trailing_jump: null,
  };
}

/** What a square-off should close: every executed leg, plus ticked plans when nothing is at Dhan. */
export function legsToSquareOff(legs: StrategyLeg[]): StrategyLeg[] {
  const open = legs.filter((l) => l.status === "OPEN" && !l.pending_action);
  const atDhan = open.some((l) => isDhanMode(l.placed_mode));
  return open.filter((l) => Boolean(l.placed_mode) || (!atDhan && l.enabled));
}

export function markPending(
  book: Book,
  lotsByLeg: Map<string, number>,
  action: "OPEN" | "EXIT",
  key: string
): Book {
  return {
    ...book,
    legs: book.legs.map((l) =>
      lotsByLeg.has(l.leg_id)
        ? { ...l, pending_action: action, pending_key: key, pending_lots: lotsByLeg.get(l.leg_id) }
        : l
    ),
  };
}

export interface ExitContext {
  strategyId: string | null;
  mode: TradingMode;
  /** True when every leg closes in full. */
  whole: boolean;
  asOf: string | null;
  orderType: "LIMIT" | "MARKET";
  productType: "MARGIN" | "INTRADAY";
  quotes: Record<string, LegQuote>;
  price?: number;
}

export function buildExitRequest(legs: StrategyLeg[], ctx: ExitContext): BatchOrderRequest {
  const typed = ctx.price && ctx.price > 0 ? ctx.price : null;
  return {
    strategy_id: ctx.strategyId,
    trading_mode: ctx.mode,
    action: ctx.whole ? "SQUARE_OFF_ALL" : "PARTIAL_EXIT",
    slice_if_frozen: true,
    all_or_nothing: false,
    as_of: ctx.asOf,
    order_type: typed ? "LIMIT" : isDhanMode(ctx.mode) ? ctx.orderType : "MARKET",
    legs: legs.map((l) => ({
      leg_id: l.leg_id,
      contract_id: l.contract_id,
      side: closingSide(l.side),
      lots: l.pending_lots ?? l.lots,
      lot_size: l.lot_size,
      product_type: l.product_type ?? ctx.productType,
      // Without a price, the server uses its newest quote, or refuses if there is none.
      limit_price:
        typed ?? (ctx.mode === "SIMULATOR" ? ctx.quotes[l.contract_id]?.ltp || null : null),
      entry_price: l.entry_price,
    })),
  };
}

function settle(leg: StrategyLeg): StrategyLeg {
  return { ...leg, pending_action: null, pending_key: null, pending_lots: null };
}

/** The order never reached the server, or was refused outright: put legs back as they were. */
export function releasePending(book: Book, key: string): Book {
  return { ...book, legs: book.legs.map((l) => (l.pending_key === key ? settle(l) : l)) };
}

export function pendingKeys(legs: StrategyLeg[]): string[] {
  return Array.from(
    new Set(legs.flatMap((l) => (l.pending_action && l.pending_key ? [l.pending_key] : [])))
  );
}

interface LegOutcome {
  final: boolean;
  filledQty: number;
  price: number;
  time: string;
  product: string | null;
  error: string | null;
}

function outcomesFor(legs: StrategyLeg[], result: ExecutionResult): Map<string, LegOutcome> {
  const out = new Map<string, LegOutcome>();
  const pool = new Map<string, { left: number; base: Omit<LegOutcome, "filledQty"> }>();
  for (const leg of legs) {
    const side = leg.pending_action === "EXIT" ? closingSide(leg.side) : leg.side;
    const id = `${leg.contract_id}|${side}`;
    let entry = pool.get(id);
    if (!entry) {
      const fills = result.fills.filter(
        (f) => !f.is_parent && f.contract_id === leg.contract_id && f.side === side
      );
      const qty = fills.reduce((s, f) => s + f.filled_qty, 0);
      const value = fills.reduce((s, f) => s + Number(f.fill_price) * f.filled_qty, 0);
      const bad = fills.find((f) => f.oms_error) ?? fills.find((f) => f.filled_qty < f.quantity);
      entry = {
        left: qty,
        base: {
          final: fills.every((f) => FINAL.has(f.status)),
          price: qty > 0 ? round2(value / qty) : 0,
          time: fills.find((f) => f.filled_qty > 0)?.executed_at ?? new Date().toISOString(),
          product: fills.find((f) => f.product_type)?.product_type ?? null,
          error: fills.length === 0 ? "not sent" : (bad?.oms_error || bad?.status) ?? null,
        },
      };
      pool.set(id, entry);
    }
    const take = Math.min(entry.left, (leg.pending_lots ?? leg.lots) * leg.lot_size);
    entry.left -= take;
    out.set(leg.leg_id, { ...entry.base, filledQty: take });
  }
  return out;
}

function mergePlaced(legs: StrategyLeg[], placed: StrategyLeg): StrategyLeg[] {
  const plain = (l: StrategyLeg) => l.stop_loss_price == null && l.target_price == null;
  const twin = legs.findIndex(
    (l) =>
      !l.pending_action &&
      l.placed_mode === placed.placed_mode &&
      l.contract_id === placed.contract_id &&
      l.side === placed.side &&
      l.product_type === placed.product_type &&
      plain(l) &&
      plain(placed)
  );
  if (twin < 0) return [...legs, placed];
  const cur = legs[twin];
  const lots = cur.lots + placed.lots;
  const next = [...legs];
  next[twin] = {
    ...cur,
    lots,
    entry_price: round2((cur.entry_price * cur.lots + placed.entry_price * placed.lots) / lots),
  };
  return next;
}

/** Apply an answer for one order batch. Legs whose orders are still working are left pending. */
export function applyResult(book: Book, key: string, result: ExecutionResult): BookChange {
  const mine = book.legs.filter((l) => l.pending_key === key && l.pending_action);
  const outcomes = outcomesFor(mine, result);
  const change: BookChange = { book, changed: false, filledLots: 0, realized: 0, problems: [] };
  let legs: StrategyLeg[] = [];
  const closed: ClosedLegRecord[] = [];

  for (const leg of book.legs) {
    const outcome = leg.pending_key === key ? outcomes.get(leg.leg_id) : undefined;
    if (!outcome || !outcome.final) {
      legs.push(leg);
      continue;
    }
    change.changed = true;
    const asked = leg.pending_lots ?? leg.lots;
    const filled = Math.min(asked, Math.floor(outcome.filledQty / leg.lot_size));
    change.filledLots += filled;
    if (filled < asked) {
      const got = filled > 0 ? `only ${filled} of ${asked} lots filled` : "not filled";
      change.problems.push(
        `${legLabel(leg)}: ${got}${outcome.error ? ` (${outcome.error})` : ""}`
      );
    }
    const base = settle(leg);

    if (leg.pending_action === "OPEN") {
      if (filled === 0) {
        legs.push(base);
        continue;
      }
      if (filled < asked) {
        legs.push({ ...base, leg_id: crypto.randomUUID(), lots: asked - filled });
      }
      legs = mergePlaced(legs, {
        ...base,
        lots: filled,
        entry_price: outcome.price,
        entry_time: outcome.time,
        placed_mode: result.trading_mode as TradingMode,
        // Dhan keeps MARGIN and INTRADAY as separate positions, so the leg must remember which.
        product_type: (outcome.product as StrategyLeg["product_type"]) ?? base.product_type,
        enabled: true,
      });
      continue;
    }

    if (filled > 0) {
      const pnl = legPnl(leg, outcome.price, filled);
      change.realized = round2(change.realized + pnl);
      closed.push({
        leg_id: leg.leg_id,
        contract_id: leg.contract_id,
        symbol: leg.symbol,
        expiry: leg.expiry,
        strike: leg.strike ?? null,
        option_type: leg.option_type,
        side: leg.side,
        lots_closed: filled,
        lot_size: leg.lot_size,
        entry_price: leg.entry_price,
        exit_price: outcome.price,
        realized_pnl: pnl,
        closed_at: outcome.time,
        entry_time: leg.entry_time ?? null,
        placed_mode: leg.placed_mode ?? null,
        exit_key: key,
      });
    }
    if (leg.lots > filled) legs.push({ ...base, lots: leg.lots - filled });
  }

  if (change.changed) {
    change.book = {
      legs,
      closedLegs: [...closed, ...book.closedLegs],
      realizedPnl: round2(book.realizedPnl + change.realized),
    };
  }
  return change;
}

/**
 * The server closes legs by itself at their stop loss or target. Take over what it closed, and mark what it
 * is closing now, so that nothing is closed twice from this screen.
 */
export function absorbExits(book: Book, saved: { legs: StrategyLeg[]; closed_legs: ClosedLegRecord[] }): BookChange {
  const known = new Set(book.closedLegs.map((c) => `${c.exit_key}|${c.leg_id}`));
  const news = saved.closed_legs.filter((c) => c.exit_key && !known.has(`${c.exit_key}|${c.leg_id}`));
  const change: BookChange = { book, changed: false, filledLots: 0, realized: 0, problems: [] };
  let legs = book.legs;
  for (const record of news) {
    change.filledLots += record.lots_closed;
    change.realized = round2(change.realized + record.realized_pnl);
    legs = legs.flatMap((l) => {
      if (l.leg_id !== record.leg_id) return [l];
      const rest = l.pending_key === record.exit_key ? settle(l) : l;
      return l.lots > record.lots_closed ? [{ ...rest, lots: l.lots - record.lots_closed }] : [];
    });
  }
  const closing = new Map(saved.legs.filter((l) => l.pending_action === "EXIT" && l.pending_key).map((l) => [l.leg_id, l]));
  const booked = new Set([...news, ...book.closedLegs].map((c) => `${c.exit_key}|${c.leg_id}`));
  const marked = legs.map((l) => {
    const there = closing.get(l.leg_id);
    if (!there || l.pending_action || booked.has(`${there.pending_key}|${l.leg_id}`)) return l;
    return { ...l, pending_action: "EXIT" as const, pending_key: there.pending_key, pending_lots: there.pending_lots };
  });
  change.changed = news.length > 0 || marked.some((l, i) => l !== legs[i]);
  if (change.changed) {
    change.book = {
      legs: marked,
      closedLegs: [...news, ...book.closedLegs],
      realizedPnl: round2(book.realizedPnl + change.realized),
    };
  }
  return change;
}

/** Has the price touched this leg's own stop or target? */
export function touchedExit(leg: StrategyLeg, ltp: number): "Stop loss" | "Target" | null {
  if (!(ltp > 0)) return null;
  const long = leg.side === "BUY";
  const { stop_loss_price: stop, target_price: target } = leg;
  if (stop != null && stop > 0 && (long ? ltp <= stop : ltp >= stop)) return "Stop loss";
  if (target != null && target > 0 && (long ? ltp >= target : ltp <= target)) return "Target";
  return null;
}

export interface BookPnl {
  unrealized: number;
  total: number;
  /** P&L the loss limit watches: only Dhan legs count once any leg is at Dhan. */
  guarded: number;
  /** Counted legs that have no price now. Their profit or loss is unknown and not in the totals. */
  unpriced: number;
}

export function bookPnl(
  legs: StrategyLeg[],
  realized: number,
  quotes: Record<string, LegQuote>
): BookPnl {
  const open = legs.filter((l) => l.status === "OPEN");
  const atDhan = open.some((l) => isDhanMode(l.placed_mode));
  let unrealized = 0;
  let guarded = 0;
  let unpriced = 0;
  for (const leg of open) {
    const price = quotes[leg.contract_id]?.ltp;
    if (!isPriced(price)) {
      if (leg.enabled || leg.placed_mode) unpriced++;
      continue;
    }
    const pnl = legPnl(leg, price);
    if (leg.enabled || leg.placed_mode) unrealized += pnl;
    if (atDhan ? isDhanMode(leg.placed_mode) : leg.enabled || leg.placed_mode) guarded += pnl;
  }
  return {
    unrealized: round2(unrealized),
    total: round2(unrealized + realized),
    guarded: round2(guarded + realized),
    unpriced,
  };
}

/** The loss limit and target need every leg's price: a missing one could hide a loss. */
export function guardsAreBlind(legs: StrategyLeg[], quotes: Record<string, LegQuote>): boolean {
  return legs.some((l) => {
    if (l.status !== "OPEN" || !(l.enabled || l.placed_mode)) return false;
    const quote = quotes[l.contract_id];
    // Recorded or old prices must never close a position that was opened at live prices.
    const needsLive = isDhanMode(l.placed_mode) || l.placed_mode === "PAPER_LIVE";
    return !isPriced(quote?.ltp) || (needsLive && !quote?.is_live);
  });
}
