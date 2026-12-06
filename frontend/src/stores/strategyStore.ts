import { create } from "zustand";
import { subscribeWithSelector } from "zustand/middleware";
import { executeOrders } from "@/lib/api/client";
import type {
  ClosedLegRecord,
  IndexSymbol,
  MarginBreakdown,
  OptionSide,
  SettledLegEvent,
  StrategyLeg,
  StrategyResponse,
} from "@/lib/api/types";
import { useMarketStore } from "./marketStore";
import { useRiskStore } from "./riskStore";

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
  lastExecutionNotice: string | null;
  noticeSeq: number;
  whatIf: WhatIfState;
  workspacesByMode: Record<"builder" | "simulator", ModeWorkspaceSnapshot>;

  updateOpenLegEntriesFromFills: (
    fills: Array<{ contract_id: string; fill_price: string | number; status: string; quantity: number }>,
    lotMultiplierUsed: number,
    hasRejected?: boolean
  ) => void;
  setSavedOriginName: (name: string) => void;

  setStrategyName: (name: string) => void;
  setLotMultiplier: (factor: number) => void;
  setDailyMaxLossLimit: (limit: number | null) => void;
  setAutoSquareOffOnMaxLoss: (enabled: boolean) => void;
  checkMaxLossCircuitBreaker: (totalPnl: number) => void;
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
  partialExitLeg: (legId: string, lotsToExit: number, exitPriceOverride?: number) => Promise<void>;
  squareOffAll: () => Promise<void>;
  applySettledLegs: (events: SettledLegEvent[], realizedDelta: number) => void;
  clearStrategy: () => void;
  loadSavedStrategy: (saved: StrategyResponse) => void;
  setLastExecutionNotice: (msg: string | null) => void;
}

function round2(v: number): number {
  return Math.round(v * 100) / 100;
}

export function getEffectiveLegs(legs: StrategyLeg[], lotMultiplier: number): StrategyLeg[] {
  const mult = Math.max(1, Math.floor(lotMultiplier));
  if (mult === 1) return legs;
  return legs.map((l) => ({ ...l, lots: l.lots * mult }));
}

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
    lastExecutionNotice: null,
    noticeSeq: 0,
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
    checkMaxLossCircuitBreaker: (totalPnl) => {
      const cur = get();
      if (
        cur.dailyMaxLossLimit === null ||
        cur.dailyMaxLossLimit <= 0 ||
        cur.maxLossTriggered ||
        cur.legs.filter((l) => l.enabled && l.status === "OPEN").length === 0
      ) {
        return;
      }
      if (totalPnl <= -cur.dailyMaxLossLimit) {
        set((s) => ({
          maxLossTriggered: true,
          noticeSeq: s.noticeSeq + 1,
          lastExecutionNotice: `MAX LOSS BREACHED (₹${Math.abs(totalPnl).toFixed(0)} >= ₹${cur.dailyMaxLossLimit}) — ${cur.autoSquareOffOnMaxLoss ? "Auto Paper Square-Off triggered!" : "Alert active!"}`,
        }));
        if (cur.autoSquareOffOnMaxLoss && !cur.isExecuting) {
          void get().squareOffAll();
        }
      }
    },
    setMargin: (margin) => set({ margin }),
    setIsLoadingMargin: (isLoadingMargin) => set({ isLoadingMargin }),
    setLastExecutionNotice: (lastExecutionNotice) =>
      set((s) => ({ lastExecutionNotice, noticeSeq: lastExecutionNotice ? s.noticeSeq + 1 : s.noticeSeq })),

    updateOpenLegEntriesFromFills: (fills, lotMultiplierUsed, hasRejected = false) => {
      const mult = Math.max(1, Math.floor(lotMultiplierUsed));
      const qtyWeightByCid: Record<string, { num: number; den: number }> = {};
      for (const f of fills) {
        if (f.status === "REJECTED" || f.status === "CANCELLED") continue;
        const px = Number(f.fill_price);
        if (!Number.isFinite(px) || px <= 0 || f.quantity <= 0) continue;
        const acc = qtyWeightByCid[f.contract_id] ?? { num: 0, den: 0 };
        acc.num += px * f.quantity;
        acc.den += f.quantity;
        qtyWeightByCid[f.contract_id] = acc;
      }
      if (Object.keys(qtyWeightByCid).length === 0) return;
      set((state) => ({
        lotMultiplier: hasRejected ? state.lotMultiplier : 1,
        legs: state.legs.map((l) => {
          if (l.status !== "OPEN" || !l.enabled) return l;
          const agg = qtyWeightByCid[l.contract_id];
          if (!agg || agg.den <= 0) return l;
          return {
            ...l,
            lots: l.lots * mult,
            entry_price: round2(agg.num / agg.den),
          };
        }),
      }));
    },

    switchWorkspaceMode: (fromMode, toMode) => {
      if (fromMode === toMode) return;
      const cur = get();
      const savedFrom: ModeWorkspaceSnapshot = {
        strategyId: cur.strategyId,
        strategyName: cur.strategyName,
        savedOriginName: cur.savedOriginName,
        legs: cur.legs,
        closedLegs: cur.closedLegs,
        realizedPnl: cur.realizedPnl,
        lotMultiplier: cur.lotMultiplier,
        margin: cur.margin,
        whatIf: cur.whatIf,
        dailyMaxLossLimit: cur.dailyMaxLossLimit,
        autoSquareOffOnMaxLoss: cur.autoSquareOffOnMaxLoss,
        maxLossTriggered: cur.maxLossTriggered,
      };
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

    addLeg: (leg) => {
      let shouldRefreshQuote = true;
      set((state) => {
        const sameIdx = state.legs.findIndex(
          (l) =>
            l.status === "OPEN" &&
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
            l.status === "OPEN" &&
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
        void useMarketStore.getState().refreshActiveLegQuotes([leg.contract_id]);
      }
    },

    replaceWithLegs: (legs, strategyName) => {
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
      const cids = legs.map((l) => l.contract_id);
      if (cids.length > 0) {
        void useMarketStore.getState().refreshActiveLegQuotes(cids);
      }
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
        if (!target) return state;
        const nextSide: OptionSide = target.side === "BUY" ? "SELL" : "BUY";
        const mergeTarget = state.legs.find(
          (l) =>
            l.leg_id !== legId &&
            l.status === "OPEN" &&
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
          l.leg_id === legId ? { ...l, lots: safeLots } : l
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

    partialExitLeg: async (legId, lotsToExit, exitPriceOverride) => {
      const state = get();
      const leg = state.legs.find((l) => l.leg_id === legId);
      if (!leg || lotsToExit < 1) return;

      const mult = Math.max(1, state.lotMultiplier);
      const effectiveOpenLots = leg.lots * mult;
      const clampedExitLots = Math.min(effectiveOpenLots, Math.floor(lotsToExit));
      const market = useMarketStore.getState();
      const risk = useRiskStore.getState();
      const liveQuote = market.activeLegQuotes[leg.contract_id];
      const closingSide: OptionSide = leg.side === "BUY" ? "SELL" : "BUY";

      const tradingMode =
        state.workspaceMode === "simulator"
          ? "SIMULATOR"
          : risk.executionMode === "DHAN_LIVE" || risk.executionMode === "DHAN_SANDBOX"
            ? risk.executionMode
            : market.feedStatus === "LIVE_DHAN"
              ? "PAPER_LIVE"
              : "SIMULATOR";

      set({ isExecuting: true });
      try {
        const res = await executeOrders({
          strategy_id: state.strategyId,
          trading_mode: tradingMode,
          action: clampedExitLots === effectiveOpenLots ? "SQUARE_OFF_ALL" : "PARTIAL_EXIT",
          product_type: leg.product_type ?? risk.productType,
          order_type: risk.orderType,
          slice_if_frozen: true,
          as_of: market.asOfIso || null,
          legs: [
            {
              leg_id: leg.leg_id,
              contract_id: leg.contract_id,
              side: closingSide,
              lots: clampedExitLots,
              lot_size: leg.lot_size,
              product_type: leg.product_type ?? risk.productType,
              order_type: risk.orderType,
              limit_price:
                exitPriceOverride !== undefined && exitPriceOverride > 0
                  ? String(exitPriceOverride)
                  : liveQuote
                    ? String(liveQuote.ltp)
                    : String(leg.entry_price),
              entry_price: String(leg.entry_price),
            },
          ],
        });

        const activeFills = res.fills.filter(
          (f) => f.status !== "REJECTED" && f.status !== "CANCELLED"
        );
        if (res.fills.length > 0 && activeFills.length === 0) {
          const rejErr = res.fills[0]?.oms_error || "Exit order rejected by broker.";
          set((cur) => ({
            isExecuting: false,
            noticeSeq: cur.noticeSeq + 1,
            lastExecutionNotice: `Exit failed: ${rejErr}`,
          }));
          return;
        }

        const totalFillQty = activeFills.reduce((sum, f) => sum + f.quantity, 0);
        const weightedFillPx =
          totalFillQty > 0
            ? activeFills.reduce((sum, f) => sum + Number(f.fill_price) * f.quantity, 0) /
              totalFillQty
            : (liveQuote?.ltp ?? leg.entry_price);
        const fillPx = round2(weightedFillPx);
        const computedDelta = round2(
          (leg.side === "BUY" ? fillPx - leg.entry_price : leg.entry_price - fillPx) *
            clampedExitLots *
            leg.lot_size
        );
        const serverDelta = Number(res.realized_pnl_delta);
        const delta =
          Number.isFinite(serverDelta) && Math.abs(serverDelta) > 0
            ? serverDelta
            : computedDelta;

        const closedRecord: ClosedLegRecord = {
          leg_id: leg.leg_id,
          contract_id: leg.contract_id,
          symbol: leg.symbol as IndexSymbol,
          expiry: leg.expiry,
          strike: leg.strike ?? null,
          option_type: leg.option_type,
          side: leg.side,
          lots_closed: clampedExitLots,
          lot_size: leg.lot_size,
          entry_price: leg.entry_price,
          exit_price: fillPx,
          realized_pnl: delta,
          closed_at: activeFills[0]?.executed_at ?? new Date().toISOString(),
        };

        set((cur) => {
          const remainingEffective = effectiveOpenLots - clampedExitLots;
          let nextMultiplier = cur.lotMultiplier;
          let nextLegs: StrategyLeg[];

          if (remainingEffective <= 0) {
            nextLegs = cur.legs.filter((l) => l.leg_id !== legId);
          } else if (remainingEffective % mult === 0) {
            nextLegs = cur.legs.map((l) =>
              l.leg_id === legId ? { ...l, lots: remainingEffective / mult } : l
            );
          } else {
            // Normalize all open legs to base 1x when partial exit splits a multiplied block unevenly
            nextMultiplier = 1;
            nextLegs = cur.legs.map((l) =>
              l.leg_id === legId
                ? { ...l, lots: remainingEffective }
                : { ...l, lots: l.lots * mult }
            );
          }

          return {
            legs: nextLegs,
            lotMultiplier: nextMultiplier,
            closedLegs: [closedRecord, ...cur.closedLegs],
            realizedPnl: round2(cur.realizedPnl + delta),
            isExecuting: false,
            noticeSeq: cur.noticeSeq + 1,
            lastExecutionNotice: `Exited ${clampedExitLots} lot(s) @ ₹${fillPx.toFixed(2)} (${delta >= 0 ? "+" : ""}₹${delta.toFixed(2)})`,
          };
        });
      } catch (err) {
        set((cur) => ({
          isExecuting: false,
          noticeSeq: cur.noticeSeq + 1,
          lastExecutionNotice:
            err instanceof Error ? `Exit failed: ${err.message}` : "Partial exit failed",
        }));
      }
    },

    squareOffAll: async () => {
      const state = get();
      const mult = Math.max(1, state.lotMultiplier);
      const openLegs = state.legs.filter((l) => l.status === "OPEN" && l.enabled);
      if (openLegs.length === 0) return;

      const market = useMarketStore.getState();
      const risk = useRiskStore.getState();
      const tradingMode =
        state.workspaceMode === "simulator"
          ? "SIMULATOR"
          : risk.executionMode === "DHAN_LIVE" || risk.executionMode === "DHAN_SANDBOX"
            ? risk.executionMode
            : market.feedStatus === "LIVE_DHAN"
              ? "PAPER_LIVE"
              : "SIMULATOR";
      set({ isExecuting: true });
      try {
        const res = await executeOrders({
          strategy_id: state.strategyId,
          trading_mode: tradingMode,
          action: "SQUARE_OFF_ALL",
          product_type: risk.productType,
          order_type: risk.orderType,
          slice_if_frozen: true,
          as_of: market.asOfIso || null,
          legs: openLegs.map((leg) => {
            const q = market.activeLegQuotes[leg.contract_id];
            return {
              leg_id: leg.leg_id,
              contract_id: leg.contract_id,
              side: (leg.side === "BUY" ? "SELL" : "BUY") as OptionSide,
              lots: leg.lots * mult,
              lot_size: leg.lot_size,
              product_type: leg.product_type ?? risk.productType,
              order_type: risk.orderType,
              limit_price: q ? String(q.ltp) : String(leg.entry_price),
              entry_price: String(leg.entry_price),
            };
          }),
        });

        const nowIso = new Date().toISOString();
        const closedIds = new Set<string>();
        const rejectedLabels: string[] = [];
        const newClosed: ClosedLegRecord[] = [];
        let computedDeltaTotal = 0;

        for (const leg of openLegs) {
          const legFills = res.fills.filter((f) => f.contract_id === leg.contract_id);
          const goodFills = legFills.filter(
            (f) => f.status !== "REJECTED" && f.status !== "CANCELLED"
          );
          if (legFills.length > 0 && goodFills.length === 0) {
            rejectedLabels.push(
              `${leg.strike ?? leg.symbol} ${leg.option_type} (${legFills[0].oms_error || legFills[0].status})`
            );
            continue;
          }
          closedIds.add(leg.leg_id);
          const totalQty = goodFills.reduce((s, f) => s + f.quantity, 0);
          const exitPx =
            totalQty > 0
              ? round2(
                  goodFills.reduce((s, f) => s + Number(f.fill_price) * f.quantity, 0) /
                    totalQty
                )
              : (market.activeLegQuotes[leg.contract_id]?.ltp ?? leg.entry_price);
          const effLots = leg.lots * mult;
          const qty = effLots * leg.lot_size;
          const legPnl = round2(
            leg.side === "BUY"
              ? (exitPx - leg.entry_price) * qty
              : (leg.entry_price - exitPx) * qty
          );
          computedDeltaTotal += legPnl;
          newClosed.push({
            leg_id: leg.leg_id,
            contract_id: leg.contract_id,
            symbol: leg.symbol as IndexSymbol,
            expiry: leg.expiry,
            strike: leg.strike ?? null,
            option_type: leg.option_type,
            side: leg.side,
            lots_closed: effLots,
            lot_size: leg.lot_size,
            entry_price: leg.entry_price,
            exit_price: exitPx,
            realized_pnl: legPnl,
            closed_at: goodFills[0]?.executed_at ?? nowIso,
          });
        }

        const serverDelta = Number(res.realized_pnl_delta);
        const delta =
          Number.isFinite(serverDelta) && Math.abs(serverDelta) > 0
            ? serverDelta
            : round2(computedDeltaTotal);

        set((cur) => {
          const remainingLegs = cur.legs.filter((l) => !closedIds.has(l.leg_id));
          return {
            legs: remainingLegs,
            lotMultiplier: remainingLegs.length === 0 ? 1 : cur.lotMultiplier,
            closedLegs: [...newClosed, ...cur.closedLegs],
            realizedPnl: round2(cur.realizedPnl + delta),
            isExecuting: false,
            margin: remainingLegs.length === 0 ? null : cur.margin,
            noticeSeq: cur.noticeSeq + 1,
            lastExecutionNotice:
              rejectedLabels.length > 0
                ? `Square-off partial/rejected: ${rejectedLabels.join("; ")}`
                : `Squared off ${newClosed.length} leg(s) · Realized ${delta >= 0 ? "+" : ""}₹${delta.toFixed(2)}`,
          };
        });
      } catch (err) {
        set((cur) => ({
          isExecuting: false,
          noticeSeq: cur.noticeSeq + 1,
          lastExecutionNotice:
            err instanceof Error ? `Square-off failed: ${err.message}` : "Square-off failed",
        }));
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
      }));
      set((cur) => ({
        legs: cur.legs.filter((l) => !settledIds.has(l.leg_id)),
        closedLegs: [...newClosed, ...cur.closedLegs],
        realizedPnl: round2(cur.realizedPnl + realizedDelta),
        lotMultiplier: cur.legs.every((l) => settledIds.has(l.leg_id)) ? 1 : cur.lotMultiplier,
        noticeSeq: cur.noticeSeq + 1,
        lastExecutionNotice: `Auto-settled ${events.length} expired leg(s) at 15:30 IST · Realized ${realizedDelta >= 0 ? "+" : ""}₹${realizedDelta.toFixed(2)}`,
      }));
    },

    loadSavedStrategy: (saved) => {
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
        noticeSeq: state.noticeSeq + 1,
        lastExecutionNotice: `Loaded "${saved.name}"`,
      }));
      const market = useMarketStore.getState();
      if (saved.symbol && saved.symbol !== market.symbol) {
        void market.loadChain(saved.symbol);
      }
      const cids = (saved.legs ?? []).map((l) => l.contract_id);
      if (cids.length > 0) {
        void useMarketStore.getState().refreshActiveLegQuotes(cids);
      }
    },
  }))
);
