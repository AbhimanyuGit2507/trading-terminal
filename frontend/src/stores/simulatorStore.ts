import { create } from "zustand";
import {
  getAvailableSimulatorDates,
  jumpSimulator,
  stepSimulator,
} from "@/lib/api/client";
import type { IndexSymbol, SimulatorStepResponse, SimulatorStepSize } from "@/lib/api/types";
import { getIstDateStr, shiftIstDateStr } from "@/lib/format";
import { useMarketStore } from "./marketStore";
import { getEffectiveLegs, useStrategyStore } from "./strategyStore";
import { useUiStore } from "./uiStore";

export type AppMode = "builder" | "simulator";
export type PlaybackSpeed = 1 | 2 | 5 | 10;

const _stepPrefetchCache = new Map<string, SimulatorStepResponse>();
const _stepInflight = new Map<string, Promise<SimulatorStepResponse>>();
let _queuedStep: SimulatorStepSize | null = null;

function buildStepCacheKey(
  symbol: IndexSymbol,
  chainExpiry: string,
  curIso: string,
  step: SimulatorStepSize,
  activeContracts: string[]
): string {
  return `${symbol}|${chainExpiry}|${curIso}|${step}|${activeContracts.join(",")}`;
}

export function clearSimulatorPrefetchCache(): void {
  _stepPrefetchCache.clear();
  _stepInflight.clear();
}

function prefetchAdjacentSteps(
  symbol: IndexSymbol,
  chainExpiry: string,
  fromIso: string,
  stepsToPrefetch: SimulatorStepSize[]
): void {
  const strategy = useStrategyStore.getState();
  const effectiveLegs = getEffectiveLegs(strategy.legs, strategy.lotMultiplier);
  const activeContracts = effectiveLegs
    .filter((l) => l.status === "OPEN")
    .map((l) => l.contract_id);

  for (const nextStep of stepsToPrefetch) {
    const key = buildStepCacheKey(symbol, chainExpiry, fromIso, nextStep, activeContracts);
    if (_stepPrefetchCache.has(key) || _stepInflight.has(key)) continue;
    const p = stepSimulator({
      symbol,
      current_as_of: fromIso,
      step: nextStep,
      chain_expiry: chainExpiry || null,
      active_contracts: activeContracts,
      open_legs: effectiveLegs,
    })
      .then((res) => {
        if (!res.settled_legs || res.settled_legs.length === 0) {
          _stepPrefetchCache.set(key, res);
          if (_stepPrefetchCache.size > 36) {
            const oldestKey = _stepPrefetchCache.keys().next().value;
            if (oldestKey !== undefined) _stepPrefetchCache.delete(oldestKey);
          }
        }
        return res;
      })
      .finally(() => {
        _stepInflight.delete(key);
      });
    _stepInflight.set(key, p);
  }
}

function shiftIsoDate(dateStr: string, deltaDays: number): string {
  return shiftIstDateStr(dateStr, deltaDays);
}

export interface SimulatorState {
  mode: AppMode;
  simDatetimeIso: string;
  availableDates: string[];
  expiryDates: string[];
  minDate: string | null;
  maxDate: string | null;
  dataSource: "parquet" | "mock_fallback";
  endOfData: boolean;
  isPlaying: boolean;
  playbackSpeed: PlaybackSpeed;
  autoStepSize: SimulatorStepSize;
  isStepping: boolean;
  isLoadingDates: boolean;
  error: string | null;

  setMode: (mode: AppMode) => Promise<void>;
  setSimDatetimeIso: (iso: string) => void;
  setPlaybackSpeed: (speed: PlaybackSpeed) => void;
  setAutoStepSize: (step: SimulatorStepSize) => void;
  togglePlay: () => void;
  stopPlay: () => void;
  loadAvailableDates: (symbol: IndexSymbol) => Promise<string[]>;
  promptBeyondCache: (requestedDate?: string) => void;
  jumpToDateTime: (targetIso: string) => Promise<void>;
  stepTime: (step: SimulatorStepSize) => Promise<void>;
}

export const useSimulatorStore = create<SimulatorState>((set, get) => ({
  mode: "builder",
  simDatetimeIso: "",
  availableDates: [],
  expiryDates: [],
  minDate: null,
  maxDate: null,
  dataSource: "parquet",
  endOfData: false,
  isPlaying: false,
  playbackSpeed: 1,
  autoStepSize: "+5m",
  isStepping: false,
  isLoadingDates: false,
  error: null,

  setMode: async (nextMode) => {
    const prevMode = get().mode;
    if (prevMode === nextMode) return;

    useStrategyStore.getState().switchWorkspaceMode(prevMode, nextMode);
    set({ mode: nextMode, isPlaying: false, endOfData: false, error: null });

    const market = useMarketStore.getState();
    if (nextMode === "simulator") {
      const dates = await get().loadAvailableDates(market.symbol);
      const preferredDate =
        get().expiryDates[get().expiryDates.length - 1] ??
        dates[dates.length - 1];
      const targetIso = preferredDate
        ? `${preferredDate}T09:20:00+05:30`
        : get().simDatetimeIso || market.asOfIso || new Date().toISOString();
      await get().jumpToDateTime(targetIso);
    } else {
      try {
        const snap = await market.loadChain(market.symbol);
        useStrategyStore.getState().resetWhatIf(snap.spot, snap.as_of);
      } catch {
        // non-fatal if offline
      }
    }
  },

  setSimDatetimeIso: (simDatetimeIso) => set({ simDatetimeIso }),
  setPlaybackSpeed: (playbackSpeed) => set({ playbackSpeed }),
  setAutoStepSize: (autoStepSize) => set({ autoStepSize }),
  togglePlay: () => set((s) => ({ isPlaying: !s.isPlaying })),
  stopPlay: () => set({ isPlaying: false }),

  loadAvailableDates: async (symbol) => {
    set({ isLoadingDates: true });
    try {
      const res = await getAvailableSimulatorDates(symbol);
      set({
        availableDates: res.dates,
        expiryDates: res.expiry_dates,
        minDate: res.min_date ?? (res.dates[0] ?? null),
        maxDate: res.max_date ?? (res.dates[res.dates.length - 1] ?? null),
        dataSource: res.data_source,
        isLoadingDates: false,
      });
      return res.dates;
    } catch {
      set({ isLoadingDates: false });
      return [];
    }
  },

  promptBeyondCache: (requestedDate) => {
    const market = useMarketStore.getState();
    const { minDate, maxDate } = get();
    const toDate = minDate ? shiftIsoDate(minDate, -1) : getIstDateStr();
    const fromDate = requestedDate && requestedDate < toDate
      ? requestedDate
      : shiftIsoDate(toDate, -30);
    const reason = minDate && maxDate
      ? `Requested historical replay beyond cached ${market.symbol} window (${minDate} to ${maxDate}). Download older candles from DhanHQ?`
      : `No local historical Parquet data cached for ${market.symbol}. Download from DhanHQ?`;
    useUiStore.getState().openIngestPrompt({
      symbol: market.symbol,
      fromDate,
      toDate,
      reason,
    });
  },

  jumpToDateTime: async (targetIso) => {
    const market = useMarketStore.getState();
    const strategy = useStrategyStore.getState();
    const effectiveLegs = getEffectiveLegs(strategy.legs, strategy.lotMultiplier);
    const activeContracts = effectiveLegs
      .filter((l) => l.status === "OPEN")
      .map((l) => l.contract_id);

    clearSimulatorPrefetchCache();
    _queuedStep = null;
    set({ isStepping: true, isPlaying: false, error: null });
    try {
      const res = await jumpSimulator({
        symbol: market.symbol,
        target_dt: targetIso,
        chain_expiry: market.selectedChainExpiry || null,
        active_contracts: activeContracts,
        open_legs: effectiveLegs,
      });
      market.setSnapshot(res.chain);
      if (res.leg_quotes) {
        market.mergeActiveLegQuotes(res.leg_quotes);
      }
      set({
        simDatetimeIso: res.new_as_of,
        dataSource: res.data_source,
        endOfData: res.end_of_data,
        isStepping: false,
      });
      strategy.setWhatIf({
        targetSpot: res.chain.spot,
        targetDatetimeIso: res.new_as_of,
        spotPinned: false,
        timePinned: false,
      });
      if (res.requires_download) {
        get().promptBeyondCache(res.requested_date ?? getIstDateStr(targetIso));
      } else {
        prefetchAdjacentSteps(market.symbol, res.chain.expiry, res.new_as_of, ["+1m", "+5m"]);
      }
    } catch (err) {
      set({
        isStepping: false,
        error: err instanceof Error ? err.message : "Simulator jump failed",
      });
    }
  },

  stepTime: async (step) => {
    if (get().isStepping) {
      _queuedStep = step;
      return;
    }
    const market = useMarketStore.getState();
    const strategy = useStrategyStore.getState();
    const curIso = get().simDatetimeIso || market.asOfIso || new Date().toISOString();
    const effectiveLegs = getEffectiveLegs(strategy.legs, strategy.lotMultiplier);
    const activeContracts = effectiveLegs
      .filter((l) => l.status === "OPEN")
      .map((l) => l.contract_id);
    const cacheKey = buildStepCacheKey(
      market.symbol,
      market.selectedChainExpiry || "",
      curIso,
      step,
      activeContracts
    );

    const cachedRes = _stepPrefetchCache.get(cacheKey);
    const inflightReq = cachedRes ? null : _stepInflight.get(cacheKey);
    if (!cachedRes) {
      set({ isStepping: true, error: null });
    }
    try {
      const res =
        cachedRes ??
        (inflightReq
          ? await inflightReq
          : await stepSimulator({
              symbol: market.symbol,
              current_as_of: curIso,
              step,
              chain_expiry: market.selectedChainExpiry || null,
              active_contracts: activeContracts,
              open_legs: effectiveLegs,
            }));
      _stepPrefetchCache.delete(cacheKey);
      market.setSnapshot(res.chain);
      if (res.leg_quotes) {
        market.mergeActiveLegQuotes(res.leg_quotes);
      }
      if (res.settled_legs && res.settled_legs.length > 0) {
        strategy.applySettledLegs(res.settled_legs, Number(res.realized_pnl_delta ?? 0));
      }
      const shouldPause =
        Boolean(res.end_of_data) || (res.settled_legs?.length ?? 0) > 0;
      set((s) => ({
        simDatetimeIso: res.new_as_of,
        dataSource: res.data_source,
        endOfData: res.end_of_data,
        isPlaying: shouldPause ? false : s.isPlaying,
        isStepping: false,
      }));
      strategy.setWhatIf({
        targetSpot: res.chain.spot,
        targetDatetimeIso: res.new_as_of,
        spotPinned: false,
        timePinned: false,
      });
      if (res.requires_download) {
        _queuedStep = null;
        get().promptBeyondCache(res.requested_date ?? getIstDateStr(curIso));
      } else {
        const nextPrefetch: SimulatorStepSize[] = step.startsWith("-")
          ? [step as SimulatorStepSize, "-1m"]
          : [step as SimulatorStepSize, "+1m"];
        prefetchAdjacentSteps(
          market.symbol,
          res.chain.expiry,
          res.new_as_of,
          Array.from(new Set(nextPrefetch))
        );
      }
      if (_queuedStep) {
        const queued = _queuedStep;
        _queuedStep = null;
        void get().stepTime(queued);
      }
    } catch (err) {
      _queuedStep = null;
      set({
        isStepping: false,
        isPlaying: false,
        error: err instanceof Error ? err.message : "Simulator step failed",
      });
    }
  },
}));
