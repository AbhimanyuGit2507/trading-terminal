import { executeOrders, updateStrategy, wasRefused } from "@/lib/api/client";
import { copiesText, hasCopyProblem } from "@/lib/accounts";
import type { LegQuote, StrategyResponse, TradingMode } from "@/lib/api/types";
import {
  type Book,
  applyResult,
  buildExitRequest,
  getEffectiveLegs,
  isDhanMode,
  legsToSquareOff,
  markPending,
  releasePending,
} from "@/lib/orders/book";

export interface PortfolioExitContext {
  quotes: Record<string, LegQuote>;
  paperMode: TradingMode;
  asOf: string | null;
  orderType: "LIMIT" | "MARKET";
  productType: "MARGIN" | "INTRADAY";
}

/**
 * Close every open leg of a saved strategy that is not open on screen. The stored copy is
 * updated before and after each order, so a lost answer leaves the leg marked as exiting.
 */
export async function squareOffSaved(
  strategy: StrategyResponse,
  ctx: PortfolioExitContext
): Promise<{ strategy: StrategyResponse; problems: string[] }> {
  const multiplier = Number(strategy.metadata?.lot_multiplier ?? 1) || 1;
  let book: Book = {
    legs: getEffectiveLegs(strategy.legs, multiplier),
    closedLegs: strategy.closed_legs,
    realizedPnl: Number(strategy.realized_pnl ?? 0),
  };
  const store = () =>
    updateStrategy(strategy.id, {
      legs: book.legs,
      closed_legs: book.closedLegs,
      realized_pnl: book.realizedPnl,
      metadata: { ...(strategy.metadata ?? {}), lot_multiplier: 1 },
    });

  const targets = legsToSquareOff(book.legs);
  const byMode = new Map<TradingMode, Map<string, number>>();
  for (const leg of targets) {
    const mode = isDhanMode(leg.placed_mode) || leg.placed_mode === "PAPER_LIVE" ? (leg.placed_mode as TradingMode) : ctx.paperMode;
    const group = byMode.get(mode) ?? new Map<string, number>();
    group.set(leg.leg_id, leg.lots);
    byMode.set(mode, group);
  }

  const problems: string[] = [];
  for (const [mode, lots] of byMode) {
    const key = crypto.randomUUID();
    book = markPending(book, lots, "EXIT", key);
    if (isDhanMode(mode)) await store();
    const request = buildExitRequest(
      book.legs.filter((l) => l.pending_key === key),
      { ...ctx, strategyId: strategy.id, mode, whole: true }
    );
    try {
      const result = await executeOrders(request, key);
      const change = applyResult(book, key, result);
      book = change.book;
      problems.push(...change.problems);
      if (hasCopyProblem(result.accounts)) problems.push(copiesText(result.accounts));
      if (book.legs.some((l) => l.pending_key === key)) {
        problems.push("Some exits are still waiting at Dhan. Open the strategy to follow them.");
      }
    } catch (err) {
      const reason = err instanceof Error ? err.message : "no answer from the server";
      if (wasRefused(err)) {
        book = releasePending(book, key);
        problems.push(`Exit failed: ${reason}`);
      } else {
        problems.push(`No answer yet (${reason}). Open the strategy to see whether it was closed.`);
      }
    }
  }
  return { strategy: await store(), problems };
}
