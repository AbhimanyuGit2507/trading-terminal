import { create } from "zustand";
import { subscribeWithSelector } from "zustand/middleware";
import {
  ApiError,
  createStrategy,
  executeOrders,
  getBatchQuotes,
  getOrderBatch,
  getStrategy,
  updateStrategy,
  wasRefused,
} from "@/lib/api/client";
import { copiesText, copyingAccounts, hasCopyProblem } from "@/lib/accounts";
import type {
  ClosedLegRecord,
  ExecutionResult,
  MarketSymbol,
  LegQuote,
  MarginBreakdown,
  OptionSide,
  SettledLegEvent,
  StrategyCreateRequest,
  StrategyLeg,
  StrategyResponse,
  TradingMode,
} from "@/lib/api/types";
import {
  type Book,
  type BookChange,
  absorbExits,
  applyResult,
  bookPnl,
  legLabel,
  guardsAreBlind,
  buildExitRequest,
  getEffectiveLegs,
  holdsDhanWork,
  isDhanMode,
  isPlan,
  legsToSquareOff,
  markPending,
  pendingKeys,
  releasePending,
  round2,
  touchedExit,
} from "@/lib/orders/book";
import { isPriced, noPriceText } from "@/lib/prices";
import { quoteIvToDecimal } from "@/lib/quant";
import { useAccountsStore } from "./accountsStore";
import { useMarketStore } from "./marketStore";
import { useRiskStore } from "./riskStore";

export { getEffectiveLegs };

export type NoticeTone = "info" | "ok" | "err";

/** How an order attempt ended. `pending` means it was sent and is still being confirmed. */
export interface OrderOutcome {
  ok: boolean;
  pending: boolean;
  message: string;
  /** Another account did not do what this one did. Your own order is not affected. */
  copyProblem?: boolean;
}

function toneOf(res: OrderOutcome): NoticeTone {
  return res.copyProblem ? "err" : res.pending ? "info" : res.ok ? "ok" : "err";
}

export interface PlaceOptions {
  /** Price to send per leg for a limit order. Leave out to fill paper orders at the market. */
  limitPrices?: Record<string, number>;
}

export interface WhatIfState {
  targetSpot: number;
  targetDatetimeIso: string;
  ivShiftPct: number;
  spotPinned?: boolean;
  timePinned?: boolean;
}

export interface ModeWorkspaceSnapshot {
  strategyId: string | null;
  strategyName: string;
  savedOriginName: string;
  legs: StrategyLeg[];
  closedLegs: ClosedLegRecord[];
  realizedPnl: number;
  lotMultiplier: number;
  profitTarget: number | null;
  margin: MarginBreakdown | null;
  whatIf: WhatIfState;
  dailyMaxLossLimit: number | null;
  autoSquareOffOnMaxLoss: boolean;
  maxLossTriggered: boolean;
}

function createEmptyWorkspace(): ModeWorkspaceSnapshot {
  return {
    strategyId: null,
    strategyName: "Untitled Strategy",
    savedOriginName: "",
    legs: [],
    closedLegs: [],
    realizedPnl: 0,
    lotMultiplier: 1,
    profitTarget: null,
    margin: null,
    whatIf: {
      targetSpot: 24350,
      targetDatetimeIso: new Date().toISOString(),
      ivShiftPct: 0,
      spotPinned: false,
      timePinned: false,
    },
    dailyMaxLossLimit: null,
    autoSquareOffOnMaxLoss: true,
    maxLossTriggered: false,
  };
}

export interface StrategyState {
  workspaceMode: "builder" | "simulator";
  strategyId: string | null;
  strategyName: string;
  savedOriginName: string;
  legs: StrategyLeg[];
  closedLegs: ClosedLegRecord[];
  realizedPnl: number;
  lotMultiplier: number;
  margin: MarginBreakdown | null;
  isLoadingMargin: boolean;
  isExecuting: boolean;
  dailyMaxLossLimit: number | null;
  autoSquareOffOnMaxLoss: boolean;
  maxLossTriggered: boolean;
  profitTarget: number | null;
  lastExecutionNotice: string | null;
  noticeTone: NoticeTone;
  noticeSeq: number;
  requotingLegId: string | null;
  whatIf: WhatIfState;
  workspacesByMode: Record<"builder" | "simulator", ModeWorkspaceSnapshot>;

  setSavedOriginName: (name: string) => void;

  setStrategyName: (name: string) => void;
  setLotMultiplier: (factor: number) => void;
  setDailyMaxLossLimit: (limit: number | null) => void;
  setAutoSquareOffOnMaxLoss: (enabled: boolean) => void;
  setProfitTarget: (target: number | null) => void;
  checkMaxLossCircuitBreaker: (totalPnl: number) => void;
  /** Leg stops and targets, strategy target and loss limit. Runs on every price update. */
  evaluateGuards: () => void;
  setMargin: (margin: MarginBreakdown | null) => void;
  setIsLoadingMargin: (loading: boolean) => void;
  setWhatIf: (patch: Partial<WhatIfState>) => void;
  resetWhatIf: (spot?: number, dtIso?: string) => void;
  switchWorkspaceMode: (fromMode: "builder" | "simulator", toMode: "builder" | "simulator") => void;

  addLeg: (leg: StrategyLeg) => void;
  replaceWithLegs: (legs: StrategyLeg[], strategyName?: string) => void;
  toggleLegEnabled: (legId: string) => void;
  flipLegSide: (legId: string) => void;
  updateLegLots: (legId: string, lots: number) => void;
  updateLegRisk: (
    legId: string,
    patch: Partial<
      Pick<StrategyLeg, "target_price" | "stop_loss_price" | "trailing_jump" | "product_type">
    >
  ) => void;
  removeLeg: (legId: string) => void;
  shiftLegStrike: (legId: string, direction: 1 | -1) => Promise<void>;
  placePlans: (opts?: PlaceOptions) => Promise<OrderOutcome>;
  exitLegs: (
    requests: Array<{ legId: string; lots?: number }>,
    opts?: { price?: number; reason?: string }
  ) => Promise<OrderOutcome>;
  partialExitLeg: (
    legId: string,
    lotsToExit: number,
    exitPriceOverride?: number
  ) => Promise<OrderOutcome>;
  squareOffAll: (reason?: string) => Promise<OrderOutcome>;
  /** Ask the server about orders whose result we don't have yet. Sends nothing. */
  syncPendingOrders: () => Promise<void>;
  applySettledLegs: (events: SettledLegEvent[], realizedDelta: number) => void;
  clearStrategy: () => void;
  /** False if refused because it would drop orders that are open or still being confirmed. */
  loadSavedStrategy: (saved: StrategyResponse) => boolean;
  /** Open a saved strategy from a fresh copy, because lists on screen can be out of date. */
  openSavedStrategy: (id: string) => Promise<boolean>;
  setLastExecutionNotice: (msg: string | null, tone?: NoticeTone) => void;
}

const LOST_ORDER_GRACE_MS = 90_000;
const GUARD_RETRY_MS = 10_000;
const BUSY: OrderOutcome = {
  ok: false,
  pending: false,
  message: "Another order is still being sent. Wait for it to finish.",
};
const missingSince = new Map<string, number>();
let guardRetryAt = 0;
let targetFired = false; // the profit target started an exit that is not finished yet
let isSyncing = false;

/** Paper trades fill at live prices, or count as practice on recorded ones while there are none. */
export function paperModeFor(workspaceMode: "builder" | "simulator", feedStatus: string): TradingMode {
  return workspaceMode === "builder" && feedStatus === "LIVE_DHAN" ? "PAPER_LIVE" : "SIMULATOR";
}

function paperMode(workspaceMode: "builder" | "simulator"): TradingMode {
  return paperModeFor(workspaceMode, useMarketStore.getState().feedStatus);
}

/** In replay, quotes must be read at the replay time, never at today's price. */
function refreshQuotes(contractIds: string[]): void {
  if (contractIds.length === 0) return;
  const market = useMarketStore.getState();
  const replay = useStrategyStore.getState().workspaceMode === "simulator";
  void market.refreshActiveLegQuotes(contractIds, replay ? market.asOfIso : undefined);
}

function nowIso(): string {
  return useMarketStore.getState().asOfIso || new Date().toISOString();
}

function strategyPayload(s: ModeWorkspaceSnapshot, mode: "builder" | "simulator") {
  return {
    name: s.strategyName.trim() || "Untitled Strategy",
    symbol: (s.legs[0]?.symbol ??
      s.closedLegs[0]?.symbol ??
      useMarketStore.getState().symbol) as MarketSymbol,
    mode,
    legs: s.legs,
    closed_legs: s.closedLegs,
    realized_pnl: s.realizedPnl,
    metadata: { saved_from: mode, lot_multiplier: s.lotMultiplier },
  } satisfies StrategyCreateRequest;
}

function snapshotOf(s: StrategyState): ModeWorkspaceSnapshot {
  return {
    strategyId: s.strategyId,
    strategyName: s.strategyName,
    savedOriginName: s.savedOriginName,
    legs: s.legs,
    closedLegs: s.closedLegs,
    realizedPnl: s.realizedPnl,
    lotMultiplier: s.lotMultiplier,
    profitTarget: s.profitTarget,
    margin: s.margin,
    whatIf: s.whatIf,
    dailyMaxLossLimit: s.dailyMaxLossLimit,
    autoSquareOffOnMaxLoss: s.autoSquareOffOnMaxLoss,
    maxLossTriggered: s.maxLossTriggered,
  };
}

/** Both workspaces as they stand now, for keeping them across a page refresh. */
export function currentWorkspaces(): Record<"builder" | "simulator", ModeWorkspaceSnapshot> {
  const s = useStrategyStore.getState();
  return { ...s.workspacesByMode, [s.workspaceMode]: snapshotOf(s) };
}

/**
 * Change the book that holds this order. The user may have switched between Builder and
 * Simulator while it was in flight, so it isn't always the one on screen.
 */
function changeBook(key: string, fn: (book: Book) => Book): "builder" | "simulator" | null {
  const s = useStrategyStore.getState();
  const has = (legs: StrategyLeg[]) => legs.some((l) => l.pending_key === key);
  if (has(s.legs)) {
    useStrategyStore.setState(fn(s));
    return s.workspaceMode;
  }
  for (const mode of ["builder", "simulator"] as const) {
    const ws = s.workspacesByMode[mode];
    if (mode !== s.workspaceMode && has(ws.legs)) {
      const { legs, closedLegs, realizedPnl } = fn(ws);
      useStrategyStore.setState({
        workspacesByMode: {
          ...s.workspacesByMode,
          [mode]: { ...ws, legs, closedLegs, realizedPnl },
        },
      });
      return mode;
    }
  }
  return null;
}

/** A stored copy may know of an exit that the server made by itself. Take it over where it is open. */
export function absorbSaved(saved: StrategyResponse): void {
  for (const mode of ["builder", "simulator"] as const) {
    const s = useStrategyStore.getState();
    const ws = currentWorkspaces()[mode];
    if (ws.strategyId !== saved.id) continue;
    const change = absorbExits(ws, saved);
    if (!change.changed) continue;
    if (mode !== s.workspaceMode) {
      useStrategyStore.setState({ workspacesByMode: { ...s.workspacesByMode, [mode]: { ...ws, ...change.book } } });
      continue;
    }
    useStrategyStore.setState(change.book);
    if (change.filledLots > 0) {
      s.setLastExecutionNotice(`The app closed ${change.filledLots} lot(s) of this strategy at its stop loss or target.`, "info");
    }
  }
}

/** After the server closed something: bring an open copy of that strategy in line. */
export async function followExits(strategyId: string): Promise<void> {
  if (!Object.values(currentWorkspaces()).some((ws) => ws.strategyId === strategyId)) return;
  absorbSaved(await getStrategy(strategyId));
}

const unstored = new Set<"builder" | "simulator">();

/** Keep the stored copy in step with executed trades. Real Dhan trades are always stored. */
async function storeBook(mode: "builder" | "simulator"): Promise<void> {
  unstored.delete(mode);
  const ws = currentWorkspaces()[mode];
  const real = ws.legs.some((l) => isDhanMode(l.placed_mode) || l.pending_action);
  if (!ws.strategyId && !real) return;
  const payload = strategyPayload(ws, mode);
  try {
    if (ws.strategyId) {
      try {
        absorbSaved(await updateStrategy(ws.strategyId, payload));
        return;
      } catch (err) {
        // Deleted elsewhere: store it again as a new one instead of losing the trade.
        if (!(err instanceof ApiError) || err.status !== 404) throw err;
      }
    }
    const saved = await createStrategy(payload);
    const s = useStrategyStore.getState();
    const ids = { strategyId: saved.id, savedOriginName: saved.name };
    if (s.workspaceMode === mode && s.strategyId === ws.strategyId) {
      useStrategyStore.setState(ids);
    } else if (s.workspaceMode !== mode) {
      useStrategyStore.setState({
        workspacesByMode: {
          ...s.workspacesByMode,
          [mode]: { ...s.workspacesByMode[mode], ...ids },
        },
      });
    }
  } catch {
    // The browser copy is still kept; it is stored again on the next trade or before leaving it.
    unstored.add(mode);
  }
}

function describe(change: BookChange, action: "OPEN" | "EXIT", mode: string): OrderOutcome {
  const where = isDhanMode(mode) ? (mode === "DHAN_LIVE" ? "Dhan LIVE" : "Dhan sandbox") : "paper";
  const money = `${change.realized >= 0 ? "+" : "-"}₹${Math.abs(change.realized).toFixed(2)}`;
  const done =
    action === "OPEN"
      ? `Executed ${change.filledLots} lot(s) on ${where}`
      : `Exited ${change.filledLots} lot(s) on ${where} (${money})`;
  if (change.problems.length === 0) return { ok: true, pending: false, message: done };
  const detail = change.problems.join("; ");
  return {
    ok: false,
    pending: false,
    message: change.filledLots > 0 ? `${done}. ${detail}` : `Order failed: ${detail}`,
  };
}

/** An automatic exit did not close everything, so the limits must be able to fire again. */
function rearmGuards(mode: "builder" | "simulator"): void {
  guardRetryAt = Date.now() + GUARD_RETRY_MS;
  targetFired = false;
  const s = useStrategyStore.getState();
  if (s.workspaceMode === mode) {
    useStrategyStore.setState({ maxLossTriggered: false });
  } else {
    useStrategyStore.setState({
      workspacesByMode: {
        ...s.workspacesByMode,
        [mode]: { ...s.workspacesByMode[mode], maxLossTriggered: false },
      },
    });
  }
}

function settleBatch(key: string, action: "OPEN" | "EXIT", result: ExecutionResult): OrderOutcome {
  const outcome = settleOwn(key, action, result);
  if (!result.accounts?.length) return outcome;
  return {
    ...outcome,
    message: `${outcome.message.replace(/\.$/, "")}. ${copiesText(result.accounts)}`,
    copyProblem: hasCopyProblem(result.accounts),
  };
}

function settleOwn(key: string, action: "OPEN" | "EXIT", result: ExecutionResult): OrderOutcome {
  let change: BookChange | null = null;
  const where = changeBook(key, (book) => {
    change = applyResult(book, key, result);
    return change.book;
  });
  missingSince.delete(key);
  const applied = change as BookChange | null;
  if (!where || !applied) return { ok: true, pending: false, message: "Order already recorded." };
  if (applied.changed) void storeBook(where);
  const legs = currentWorkspaces()[where].legs;
  if (legs.some((l) => l.pending_key === key)) {
    return {
      ok: true,
      pending: true,
      message: "Order sent. Waiting for Dhan to fill it.",
    };
  }
  const outcome = describe(applied, action, result.trading_mode);
  if (action === "EXIT") {
    if (!outcome.ok) rearmGuards(where);
    else if (targetFired) {
      targetFired = false;
      useStrategyStore.setState({ profitTarget: null });
    }
  }
  return outcome;
}

/** A refusal means nothing was sent. For real orders, check that before believing it. */
async function refusedOutcome(
  key: string,
  action: "OPEN" | "EXIT",
  mode: TradingMode,
  err: ApiError
): Promise<OrderOutcome> {
  if (isDhanMode(mode) && err.status !== 401) {
    try {
      return settleBatch(key, action, await getOrderBatch(key));
    } catch (lookup) {
      if (!(lookup instanceof ApiError) || lookup.status !== 404) {
        return {
          ok: false,
          pending: true,
          message: `${err.message} Checking whether any order went through. Don't send it again.`,
        };
      }
    }
  }
  const where = changeBook(key, (book) => releasePending(book, key));
  if (where && isDhanMode(mode)) void storeBook(where);
  if (where && action === "EXIT") rearmGuards(where);
  return { ok: false, pending: false, message: `Order failed: ${err.message}` };
}

/** Send one batch under one key. If the answer is lost, legs stay pending and are looked up. */
async function sendBatch(
  action: "OPEN" | "EXIT",
  mode: TradingMode,
  lotsByLeg: Map<string, number>,
  build: (legs: StrategyLeg[]) => Parameters<typeof executeOrders>[0]
): Promise<OrderOutcome> {
  const key = crypto.randomUUID();
  const store = useStrategyStore;
  store.setState(markPending(store.getState(), lotsByLeg, action, key));
  const workspace = store.getState().workspaceMode;
  if (isDhanMode(mode)) await storeBook(workspace);
  const legs = store.getState().legs.filter((l) => l.pending_key === key);
  try {
    const result = await executeOrders({ ...build(legs), idempotency_key: key }, key);
    return settleBatch(key, action, result);
  } catch (err) {
    const reason = err instanceof Error ? err.message : "no answer from the server";
    if (wasRefused(err)) return refusedOutcome(key, action, mode, err as ApiError);
    return {
      ok: false,
      pending: true,
      message: `No answer yet (${reason}). Checking whether the order went through. Don't send it again.`,
    };
  }
}

const REAL_IN_REPLAY = "This strategy holds a real trade at Dhan. Open it in the Builder, not in the simulator.";

export const useStrategyStore = create<StrategyState>()(
  subscribeWithSelector((set, get) => ({
    workspaceMode: "builder",
    strategyId: null,
    strategyName: "Untitled Strategy",
    savedOriginName: "",
    legs: [],
    closedLegs: [],
    realizedPnl: 0,
    lotMultiplier: 1,
    margin: null,
    isLoadingMargin: false,
    isExecuting: false,
    dailyMaxLossLimit: null,
    autoSquareOffOnMaxLoss: true,
    maxLossTriggered: false,
    profitTarget: null,
    lastExecutionNotice: null,
    noticeTone: "info",
    noticeSeq: 0,
    requotingLegId: null,
    whatIf: {
      targetSpot: 24350,
      targetDatetimeIso: new Date().toISOString(),
      ivShiftPct: 0,
      spotPinned: false,
      timePinned: false,
    },
    workspacesByMode: {
      builder: createEmptyWorkspace(),
      simulator: createEmptyWorkspace(),
    },

    setStrategyName: (strategyName) => set({ strategyName }),
    setSavedOriginName: (savedOriginName) => set({ savedOriginName }),
    setLotMultiplier: (factor) => {
      const safe = Math.max(1, Math.floor(Number.isFinite(factor) ? factor : 1));
      set({ lotMultiplier: safe });
    },
    setDailyMaxLossLimit: (limit) =>
      set({
        dailyMaxLossLimit: limit !== null && limit > 0 ? Math.round(limit) : null,
        maxLossTriggered: false,
      }),
    setAutoSquareOffOnMaxLoss: (autoSquareOffOnMaxLoss) => set({ autoSquareOffOnMaxLoss }),
    setProfitTarget: (target) =>
      set({ profitTarget: target !== null && target > 0 ? Math.round(target) : null }),

    checkMaxLossCircuitBreaker: (totalPnl) => {
      const cur = get();
      const limit = cur.dailyMaxLossLimit;
      if (limit === null || limit <= 0 || cur.maxLossTriggered) return;
      if (totalPnl > -limit || legsToSquareOff(cur.legs).length === 0) return;
      const loss = `Max loss hit: ₹${Math.abs(totalPnl).toFixed(0)} against your ₹${limit} limit.`;
      if (!cur.autoSquareOffOnMaxLoss) {
        set({ maxLossTriggered: true });
        get().setLastExecutionNotice(`${loss} Auto exit is off, so nothing was closed.`, "err");
        return;
      }
      // Never mark the limit as handled while the exit can't start, or it would not run at all.
      if (cur.isExecuting || Date.now() < guardRetryAt) return;
      set({ maxLossTriggered: true });
      get().setLastExecutionNotice(`${loss} Closing all legs.`, "err");
      void get()
        .squareOffAll("Max loss")
        .then((res) => {
          if (!res.ok && !res.pending) {
            guardRetryAt = Date.now() + GUARD_RETRY_MS;
            set({ maxLossTriggered: false });
          }
        });
    },

    evaluateGuards: () => {
      const cur = get();
      if (cur.isExecuting || cur.legs.length === 0) return;
      const quotes = useMarketStore.getState().activeLegQuotes;
      if (guardsAreBlind(cur.legs, quotes)) return;
      const pnl = bookPnl(
        getEffectiveLegs(cur.legs, cur.lotMultiplier),
        cur.realizedPnl,
        quotes
      ).guarded;
      get().checkMaxLossCircuitBreaker(pnl);
      if (get().isExecuting || Date.now() < guardRetryAt) return;

      const retryLater = (res: OrderOutcome) => {
        if (!res.ok && !res.pending) guardRetryAt = Date.now() + GUARD_RETRY_MS;
      };
      if (
        cur.profitTarget !== null &&
        pnl >= cur.profitTarget &&
        legsToSquareOff(cur.legs).length > 0
      ) {
        targetFired = true;
        void get().squareOffAll("Profit target").then(retryLater);
        return;
      }
      // Dhan holds the stop and target of its own super orders; paper legs are watched here.
      const replay = cur.workspaceMode === "simulator";
      for (const leg of cur.legs) {
        const watched = leg.placed_mode ? !isDhanMode(leg.placed_mode) : replay && leg.enabled;
        if (!watched || leg.pending_action || leg.status !== "OPEN") continue;
        const reason = touchedExit(leg, quotes[leg.contract_id]?.ltp ?? 0);
        if (reason) {
          void get().exitLegs([{ legId: leg.leg_id }], { reason }).then(retryLater);
          return;
        }
      }
    },

    setMargin: (margin) => set({ margin }),
    setIsLoadingMargin: (isLoadingMargin) => set({ isLoadingMargin }),
    setLastExecutionNotice: (lastExecutionNotice, noticeTone = "info") =>
      set((s) => ({
        lastExecutionNotice,
        noticeTone,
        noticeSeq: lastExecutionNotice ? s.noticeSeq + 1 : s.noticeSeq,
      })),

    switchWorkspaceMode: (fromMode, toMode) => {
      if (fromMode === toMode) return;
      const cur = get();
      const savedFrom = snapshotOf(cur);
      const target = cur.workspacesByMode[toMode];
      set({
        workspaceMode: toMode,
        strategyId: target.strategyId,
        strategyName: target.strategyName,
        savedOriginName: target.savedOriginName,
        legs: target.legs,
        closedLegs: target.closedLegs,
        realizedPnl: target.realizedPnl,
        lotMultiplier: target.lotMultiplier,
        profitTarget: target.profitTarget ?? null,
        margin: target.margin,
        whatIf: target.whatIf,
        dailyMaxLossLimit: target.dailyMaxLossLimit,
        autoSquareOffOnMaxLoss: target.autoSquareOffOnMaxLoss,
        maxLossTriggered: target.maxLossTriggered,
        lastExecutionNotice: null,
        workspacesByMode: {
          ...cur.workspacesByMode,
          [fromMode]: savedFrom,
        },
      });
    },

    setWhatIf: (patch) =>
      set((state) => ({
        whatIf: {
          ...state.whatIf,
          ...patch,
          spotPinned:
            patch.spotPinned !== undefined
              ? patch.spotPinned
              : patch.targetSpot !== undefined
                ? true
                : state.whatIf.spotPinned,
          timePinned:
            patch.timePinned !== undefined
              ? patch.timePinned
              : patch.targetDatetimeIso !== undefined
                ? true
                : state.whatIf.timePinned,
        },
      })),

    resetWhatIf: (spot, dtIso) => {
      const m = useMarketStore.getState();
      set({
        whatIf: {
          targetSpot: spot ?? m.spot,
          targetDatetimeIso: dtIso ?? (m.asOfIso || new Date().toISOString()),
          ivShiftPct: 0,
          spotPinned: false,
          timePinned: false,
        },
      });
    },

    addLeg: (rawLeg) => {
      if (!isPriced(rawLeg.entry_price)) {
        get().setLastExecutionNotice(`${noPriceText(legLabel(rawLeg))} It was not added.`, "err");
        return;
      }
      const leg: StrategyLeg = { ...rawLeg, entry_time: rawLeg.entry_time ?? nowIso() };
      let shouldRefreshQuote = true;
      set((state) => {
        const sameIdx = state.legs.findIndex(
          (l) =>
            isPlan(l) &&
            l.contract_id === leg.contract_id &&
            l.side === leg.side
        );
        if (sameIdx >= 0) {
          const next = [...state.legs];
          const cur = next[sameIdx];
          const totalLots = cur.lots + leg.lots;
          const weightedEntry =
            (cur.entry_price * cur.lots + leg.entry_price * leg.lots) / totalLots;
          next[sameIdx] = {
            ...cur,
            lots: totalLots,
            entry_price: round2(weightedEntry),
            enabled: true,
          };
          return { legs: next };
        }

        const oppIdx = state.legs.findIndex(
          (l) =>
            isPlan(l) &&
            l.contract_id === leg.contract_id &&
            l.side !== leg.side
        );
        if (oppIdx >= 0) {
          const cur = state.legs[oppIdx];
          const remaining = cur.lots - leg.lots;
          const label = `${leg.strike ?? leg.symbol} ${leg.option_type}`;

          if (remaining > 0) {
            const next = [...state.legs];
            next[oppIdx] = {
              ...cur,
              lots: remaining,
              enabled: true,
            };
            return {
              legs: next,
              lastExecutionNotice: `Netted ${label} ${cur.side} to ${remaining} lot(s)`,
            };
          }

          if (remaining === 0) {
            shouldRefreshQuote = false;
            return {
              legs: state.legs.filter((_, idx) => idx !== oppIdx),
              lastExecutionNotice: `Closed ${label} (net 0 lots)`,
            };
          }

          const flippedLots = Math.abs(remaining);
          const next = [...state.legs];
          next[oppIdx] = {
            ...cur,
            side: leg.side,
            lots: flippedLots,
            entry_price: leg.entry_price,
            entry_iv: leg.entry_iv,
            entry_time: leg.entry_time,
            enabled: true,
          };
          return {
            legs: next,
            lastExecutionNotice: `Flipped ${label} to ${leg.side} ${flippedLots} lot(s)`,
          };
        }

        return { legs: [...state.legs, leg] };
      });
      if (shouldRefreshQuote) {
        refreshQuotes([leg.contract_id]);
      }
    },

    replaceWithLegs: (incoming, strategyName) => {
      const legs = incoming.map((l) => ({ ...l, entry_time: l.entry_time ?? nowIso() }));
      if (holdsDhanWork(get().legs)) {
        // A preset must never wipe open Dhan positions off the screen: add it beside them.
        set((state) => ({ legs: [...state.legs, ...legs] }));
        refreshQuotes(legs.map((l) => l.contract_id));
        return;
      }
      const m = useMarketStore.getState();
      set((state) => ({
        strategyId: null,
        strategyName: strategyName ?? state.strategyName,
        savedOriginName: "",
        legs,
        closedLegs: [],
        realizedPnl: 0,
        lastExecutionNotice: null,
        whatIf: {
          targetSpot: m.spot > 0 ? m.spot : state.whatIf.targetSpot,
          targetDatetimeIso: m.asOfIso || new Date().toISOString(),
          ivShiftPct: 0,
          spotPinned: false,
          timePinned: false,
        },
      }));
      refreshQuotes(legs.map((l) => l.contract_id));
    },

    toggleLegEnabled: (legId) =>
      set((state) => ({
        legs: state.legs.map((l) =>
          l.leg_id === legId ? { ...l, enabled: !l.enabled } : l
        ),
      })),

    flipLegSide: (legId) =>
      set((state) => {
        const target = state.legs.find((l) => l.leg_id === legId);
        if (!target || !isPlan(target)) return state;
        const nextSide: OptionSide = target.side === "BUY" ? "SELL" : "BUY";
        const mergeTarget = state.legs.find(
          (l) =>
            l.leg_id !== legId &&
            isPlan(l) &&
            l.contract_id === target.contract_id &&
            l.side === nextSide
        );
        if (mergeTarget) {
          const totalLots = mergeTarget.lots + target.lots;
          const weightedEntry =
            (mergeTarget.entry_price * mergeTarget.lots + target.entry_price * target.lots) /
            totalLots;
          return {
            legs: state.legs
              .filter((l) => l.leg_id !== legId)
              .map((l) =>
                l.leg_id === mergeTarget.leg_id
                  ? { ...l, lots: totalLots, entry_price: round2(weightedEntry), enabled: true }
                  : l
              ),
          };
        }
        return {
          legs: state.legs.map((l) =>
            l.leg_id === legId ? { ...l, side: nextSide } : l
          ),
        };
      }),

    updateLegLots: (legId, lots) => {
      const safeLots = Math.max(1, Math.floor(lots));
      set((state) => ({
        legs: state.legs.map((l) =>
          l.leg_id === legId && isPlan(l) ? { ...l, lots: safeLots } : l
        ),
      }));
    },

    updateLegRisk: (legId, patch) => {
      set((state) => ({
        legs: state.legs.map((l) => (l.leg_id === legId ? { ...l, ...patch } : l)),
      }));
    },

    removeLeg: (legId) =>
      set((state) => ({
        legs: state.legs.filter((l) => l.leg_id !== legId),
      })),

    shiftLegStrike: async (legId, direction) => {
      const leg = get().legs.find((l) => l.leg_id === legId);
      if (!leg || leg.strike == null || get().requotingLegId) return;
      if (!isPlan(leg)) {
        get().setLastExecutionNotice(
          "This leg is already executed. Exit it first, then add the new strike.",
          "info"
        );
        return;
      }
      const market = useMarketStore.getState();
      const inChain =
        leg.symbol === market.symbol && leg.expiry === market.selectedChainExpiry
          ? market.strikes
          : [];
      const at = inChain.indexOf(leg.strike);
      const step =
        market.instruments.find((i) => i.symbol === leg.symbol)?.strike_step ??
        (leg.symbol === market.symbol ? market.strikeStep : 0);
      const strike = at >= 0 ? inChain[at + direction] : step ? leg.strike + direction * step : 0;
      if (!strike) {
        get().setLastExecutionNotice("No further strike is available on this side.", "info");
        return;
      }
      const parts = leg.contract_id.split(":");
      const contractId = [...parts.slice(0, 3), String(strike), leg.option_type].join(":");

      const move = (price: number, iv: number, forward: number) =>
        set((s) => ({
          legs: s.legs.map((l) =>
            l.leg_id === legId && isPlan(l)
              ? {
                  ...l,
                  strike,
                  contract_id: contractId,
                  entry_price: price,
                  entry_iv: quoteIvToDecimal(iv, l.entry_iv ?? 0.14),
                  entry_time: nowIso(),
                  forward_at_base: forward > 0 ? forward : l.forward_at_base,
                  // The old strike's stop and target prices mean nothing here.
                  stop_loss_price: null,
                  target_price: null,
                  trailing_jump: null,
                }
              : l
          ),
        }));

      const row = at >= 0 ? market.rowsByStrike[strike] : undefined;
      const rowPrice = row ? (leg.option_type === "CE" ? row.ce_ltp : row.pe_ltp) : 0;
      if (row && rowPrice > 0) {
        move(rowPrice, leg.option_type === "CE" ? row.ce_iv : row.pe_iv, market.forwardPrice);
        refreshQuotes([contractId]);
        return;
      }
      set({ requotingLegId: legId });
      try {
        const replay = get().workspaceMode === "simulator";
        const quotes: Record<string, LegQuote> = await getBatchQuotes(
          [contractId],
          replay ? market.asOfIso : undefined
        );
        const q = quotes[contractId];
        if (!q || !(q.ltp > 0)) throw new Error("no price");
        useMarketStore.getState().mergeActiveLegQuotes(quotes);
        move(q.ltp, q.iv, q.forward_price);
      } catch {
        get().setLastExecutionNotice(`No price is available for ${strike} ${leg.option_type}.`, "err");
      } finally {
        set({ requotingLegId: null });
      }
    },

    placePlans: async (opts) => {
      const state = get();
      if (state.isExecuting) return BUSY;
      const risk = useRiskStore.getState();
      const market = useMarketStore.getState();
      const mode: TradingMode =
        state.workspaceMode === "builder" && isDhanMode(risk.executionMode)
          ? risk.executionMode
          : paperMode(state.workspaceMode);
      const plans = getEffectiveLegs(state.legs, state.lotMultiplier).filter(
        (l) => isPlan(l) && l.enabled && l.status === "OPEN"
      );
      if (plans.length === 0) {
        const message = "Nothing to place: every ticked leg is already executed.";
        get().setLastExecutionNotice(message, "info");
        return { ok: false, pending: false, message };
      }
      const dhan = isDhanMode(mode);
      const copyTo = copyingAccounts(useAccountsStore.getState().accounts, mode);
      set({
        isExecuting: true,
        legs: getEffectiveLegs(state.legs, state.lotMultiplier),
        lotMultiplier: 1,
      });
      try {
        const res = await sendBatch(
          "OPEN",
          mode,
          new Map(plans.map((l) => [l.leg_id, l.lots])),
          (legs) => ({
            strategy_id: get().strategyId,
            trading_mode: mode,
            account_ids: copyTo.map((a) => a.id),
            action: "OPEN_LEGS",
            product_type: risk.productType,
            order_type: dhan ? risk.orderType : "MARKET",
            limit_buffer_ticks: dhan ? risk.limitBufferTicks : null,
            slice_if_frozen: true,
            all_or_nothing: false,
            as_of: market.asOfIso || null,
            legs: legs.map((l) => {
              const limit =
                opts?.limitPrices?.[l.leg_id] ??
                // Replay fills at the price on screen; live paper fills at the real bid or ask.
                (mode === "SIMULATOR"
                  ? market.activeLegQuotes[l.contract_id]?.ltp || null
                  : null);
              return {
                leg_id: l.leg_id,
                contract_id: l.contract_id,
                side: l.side,
                lots: l.pending_lots ?? l.lots,
                lot_size: l.lot_size,
                product_type: dhan ? risk.productType : (l.product_type ?? risk.productType),
                order_type: dhan ? risk.orderType : "MARKET",
                limit_price: dhan && risk.orderType === "MARKET" ? null : limit,
                entry_price: l.entry_price,
                target_price: dhan ? l.target_price : null,
                stop_loss_price: dhan ? l.stop_loss_price : null,
                trailing_jump: dhan ? l.trailing_jump : null,
              };
            }),
          })
        );
        get().setLastExecutionNotice(res.message, toneOf(res));
        return res;
      } finally {
        set({ isExecuting: false });
      }
    },

    exitLegs: async (requests, opts) => {
      if (get().isExecuting) return BUSY;
      const start = get();
      const legs = getEffectiveLegs(start.legs, start.lotMultiplier);
      const groups = new Map<TradingMode, Map<string, number>>();
      let real = false;
      for (const { legId, lots } of requests) {
        const leg = legs.find((l) => l.leg_id === legId);
        if (!leg || leg.pending_action || leg.status !== "OPEN") continue;
        // Past prices must never close a trade at Dhan, or book it as closed while it is still open.
        if (start.workspaceMode === "simulator" && isDhanMode(leg.placed_mode)) {
          real = true;
          continue;
        }
        // An exit goes where the leg was opened, whatever mode the screen is in now.
        const mode: TradingMode =
          start.workspaceMode === "simulator"
            ? "SIMULATOR"
            : isDhanMode(leg.placed_mode) || leg.placed_mode === "PAPER_LIVE"
              ? (leg.placed_mode as TradingMode)
              : paperMode(start.workspaceMode);
        const group = groups.get(mode) ?? new Map<string, number>();
        group.set(legId, Math.min(leg.lots, Math.max(1, Math.floor(lots ?? leg.lots))));
        groups.set(mode, group);
      }
      if (groups.size === 0) {
        const message = real ? REAL_IN_REPLAY : "There is nothing to exit.";
        if (real) get().setLastExecutionNotice(message, "err");
        return { ok: false, pending: false, message };
      }

      set({ isExecuting: true, legs, lotMultiplier: 1 });
      const market = useMarketStore.getState();
      const risk = useRiskStore.getState();
      const outcomes: OrderOutcome[] = [];
      try {
        for (const [mode, lotsByLeg] of groups) {
          const whole = legs.every(
            (l) => !lotsByLeg.has(l.leg_id) || lotsByLeg.get(l.leg_id) === l.lots
          );
          outcomes.push(
            await sendBatch("EXIT", mode, lotsByLeg, (batch) =>
              buildExitRequest(batch, {
                strategyId: get().strategyId,
                mode,
                whole,
                asOf: market.asOfIso || null,
                orderType: risk.orderType,
                productType: risk.productType,
                quotes: market.activeLegQuotes,
                price: opts?.price,
              })
            )
          );
        }
      } finally {
        set((s) => ({ isExecuting: false, margin: s.legs.length === 0 ? null : s.margin }));
      }
      const res: OrderOutcome = {
        ok: outcomes.every((o) => o.ok),
        pending: outcomes.some((o) => o.pending),
        copyProblem: outcomes.some((o) => o.copyProblem),
        message:
          (opts?.reason ? `${opts.reason}: ` : "") + outcomes.map((o) => o.message).join(" · "),
      };
      get().setLastExecutionNotice(res.message, toneOf(res));
      return res;
    },

    partialExitLeg: (legId, lotsToExit, exitPriceOverride) =>
      get().exitLegs(
        [{ legId, lots: lotsToExit }],
        exitPriceOverride && exitPriceOverride > 0 ? { price: exitPriceOverride } : undefined
      ),

    squareOffAll: (reason) =>
      get().exitLegs(
        legsToSquareOff(get().legs).map((l) => ({ legId: l.leg_id })),
        { reason }
      ),

    syncPendingOrders: async () => {
      // While a batch is being sent, its own answer settles it.
      if (isSyncing || get().isExecuting) return;
      isSyncing = true;
      try {
        for (const ws of Object.values(currentWorkspaces())) {
          for (const key of pendingKeys(ws.legs)) {
            const action = ws.legs.find((l) => l.pending_key === key)?.pending_action ?? "OPEN";
            try {
              const res = settleBatch(key, action, await getOrderBatch(key));
              if (!res.pending) get().setLastExecutionNotice(res.message, toneOf(res));
            } catch (err) {
              if (!(err instanceof ApiError) || err.status !== 404) continue;
              const since = missingSince.get(key) ?? Date.now();
              missingSince.set(key, since);
              // Allow for a request still held up on a waking server before giving up on it.
              if (Date.now() - since < LOST_ORDER_GRACE_MS) continue;
              missingSince.delete(key);
              const where = changeBook(key, (book) => releasePending(book, key));
              if (where) void storeBook(where);
              if (where && action === "EXIT") rearmGuards(where);
              get().setLastExecutionNotice(
                action === "EXIT"
                  ? "The exit never reached the server. The position is still open."
                  : "The order never reached the server. Nothing was placed.",
                "err"
              );
            }
          }
        }
      } finally {
        isSyncing = false;
      }
    },

    clearStrategy: () =>
      set({
        strategyId: null,
        strategyName: "Untitled Strategy",
        savedOriginName: "",
        legs: [],
        closedLegs: [],
        realizedPnl: 0,
        lotMultiplier: 1,
        margin: null,
        profitTarget: null,
        maxLossTriggered: false,
        lastExecutionNotice: null,
      }),

    applySettledLegs: (events, realizedDelta) => {
      if (events.length === 0) return;
      const settledIds = new Set(events.map((e) => e.leg_id));
      const newClosed: ClosedLegRecord[] = events.map((ev) => ({
        leg_id: ev.leg_id,
        contract_id: ev.contract_id,
        symbol: ev.symbol,
        expiry: ev.expiry,
        strike: ev.strike ?? null,
        option_type: ev.option_type,
        side: ev.side,
        lots_closed: ev.lots_settled,
        lot_size: ev.lot_size,
        entry_price: ev.entry_price,
        exit_price: ev.settlement_price,
        realized_pnl: ev.realized_pnl,
        closed_at: ev.settled_at,
        entry_time: get().legs.find((l) => l.leg_id === ev.leg_id)?.entry_time ?? null,
      }));
      set((cur) => ({
        legs: cur.legs.filter((l) => !settledIds.has(l.leg_id)),
        closedLegs: [...newClosed, ...cur.closedLegs],
        realizedPnl: round2(cur.realizedPnl + realizedDelta),
        lotMultiplier: cur.legs.every((l) => settledIds.has(l.leg_id)) ? 1 : cur.lotMultiplier,
        noticeSeq: cur.noticeSeq + 1,
        noticeTone: "ok",
        lastExecutionNotice: `Auto-settled ${events.length} expired leg(s) at 15:30 IST · Realized ${realizedDelta >= 0 ? "+" : ""}₹${realizedDelta.toFixed(2)}`,
      }));
    },

    loadSavedStrategy: (saved) => {
      const cur = get();
      if (cur.workspaceMode === "simulator" && holdsDhanWork(saved.legs ?? [])) {
        cur.setLastExecutionNotice(REAL_IN_REPLAY, "err");
        return false;
      }
      if (saved.id === cur.strategyId && holdsDhanWork(cur.legs)) {
        // What is on screen is newer than any stored copy.
        cur.setLastExecutionNotice(`"${saved.name}" is already open.`, "info");
        return true;
      }
      if (saved.id !== cur.strategyId) {
        const unsettled = cur.legs.some((l) => l.pending_action);
        if (unsettled || (!cur.strategyId && holdsDhanWork(cur.legs))) {
          cur.setLastExecutionNotice(
            unsettled
              ? "An order is still being confirmed. Wait for it before opening another strategy."
              : "Save this strategy first: it holds positions placed at Dhan.",
            "err"
          );
          return false;
        }
      }
      const metaMult = Number(
        (saved.metadata as Record<string, unknown> | undefined)?.lot_multiplier ?? 1
      );
      set((state) => ({
        strategyId: saved.id,
        strategyName: saved.name,
        savedOriginName: saved.name,
        legs: saved.legs ?? [],
        closedLegs: saved.closed_legs ?? [],
        realizedPnl: Number(saved.realized_pnl ?? 0),
        lotMultiplier: Number.isFinite(metaMult) && metaMult >= 1 ? Math.floor(metaMult) : 1,
        profitTarget: null,
        maxLossTriggered: false,
        noticeSeq: state.noticeSeq + 1,
        noticeTone: "ok",
        lastExecutionNotice: `Loaded "${saved.name}"`,
      }));
      if (saved.symbol && saved.symbol !== useMarketStore.getState().symbol) {
        // The simulator needs past prices of that index, not today's.
        void import("@/lib/switchIndex").then((m) => m.switchIndex(saved.symbol));
      }
      refreshQuotes((saved.legs ?? []).map((l) => l.contract_id));
      return true;
    },

    openSavedStrategy: async (id) => {
      const cur = get();
      try {
        if (id !== cur.strategyId && unstored.has(cur.workspaceMode)) {
          await storeBook(cur.workspaceMode);
          if (unstored.has(cur.workspaceMode)) throw new Error("your open trades aren't saved yet");
        }
        return get().loadSavedStrategy(await getStrategy(id));
      } catch (err) {
        const why = err instanceof Error ? err.message : "no answer from the server";
        get().setLastExecutionNotice(`Could not open that strategy: ${why}.`, "err");
        return false;
      }
    },
  }))
);
