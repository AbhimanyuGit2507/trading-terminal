import { create } from "zustand";
import {
  getAvailableSimulatorDates,
  jumpSimulator,
  stepSimulator,
} from "@/lib/api/client";
import type { MarketSymbol, SimulatorStepResponse, SimulatorStepSize } from "@/lib/api/types";
import { getIstDateStr, shiftIstDateStr } from "@/lib/format";
import { legLabel } from "@/lib/orders/book";
import { useMarketStore } from "./marketStore";
import { getEffectiveLegs, useStrategyStore } from "./strategyStore";
import { useUiStore } from "./uiStore";

export type AppMode = "builder" | "simulator";
export type PlaybackSpeed = 1 | 2 | 5 | 10;

const _stepPrefetchCache = new Map<string, SimulatorStepResponse>();
const _stepInflight = new Map<string, Promise<SimulatorStepResponse>>();
/** Only the newest jump or step may change the screen; slower, older answers are dropped. */
let _requestSeq = 0;
let _queuedStep: SimulatorStepSize | null = null;

function buildStepCacheKey(
  symbol: MarketSymbol,
  chainExpiry: string,
  curIso: string,
  step: SimulatorStepSize,
  activeContracts: string[]
): string {
  return `${symbol}|${chainExpiry}|${curIso}|${step}|${activeContracts.join(",")}`;
}

/** Put one replay moment on screen. Prices of the moment before must not live on in it. */
function showMoment(res: SimulatorStepResponse): void {
  const market = useMarketStore.getState();
  const strategy = useStrategyStore.getState();
  market.setSnapshot(res.chain);
  useMarketStore.setState({ activeLegQuotes: res.leg_quotes ?? {} });
  if (res.settled_legs && res.settled_legs.length > 0) {
    strategy.applySettledLegs(res.settled_legs, Number(res.realized_pnl_delta ?? 0));
  }
  const today = getIstDateStr(res.new_as_of);
  const closed = Date.parse(res.new_as_of) >= Date.parse(`${today}T15:30:00+05:30`);
  const stuck = useStrategyStore
    .getState()
    .legs.filter((l) => l.status === "OPEN" && (l.expiry < today || (closed && l.expiry === today)));
  if (stuck.length > 0) {
    strategy.setLastExecutionNotice(
      `${stuck.map(legLabel).join(", ")} expired, but the closing price is not stored, so it can't be settled. Exit it at a price you enter, or remove it.`,
      "err"
    );
  }
}

export function clearSimulatorPrefetchCache(): void {
  _stepPrefetchCache.clear();
  _stepInflight.clear();
}

function prefetchAdjacentSteps(
  symbol: MarketSymbol,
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
      dry_run: true, // a look ahead must not record any settlement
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
  dataSource: "parquet" | "mock_fallback" | "none";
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
  loadAvailableDates: (symbol: MarketSymbol) => Promise<string[]>;
  promptBeyondCache: (requestedDate?: string) => void;
  jumpToDateTime: (targetIso: string) => Promise<void>;
  stepTime: (step: SimulatorStepSize) => Promise<void>;
}

/** Until the first stored moment is there, the page has nothing of its own to show. */
export const isOpeningReplay = (s: SimulatorState) => s.mode === "simulator" && (s.isLoadingDates || (s.isStepping && !s.simDatetimeIso));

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

    // Replay prices must never be compared with live legs, or the other way round.
    _requestSeq++;
    _queuedStep = null;
    clearSimulatorPrefetchCache();
    useMarketStore.getState().resetQuotes();
    useStrategyStore.getState().switchWorkspaceMode(prevMode, nextMode);
    set({ mode: nextMode, isPlaying: false, isStepping: false, endOfData: false, error: null });

    const market = useMarketStore.getState();
    if (nextMode === "simulator") {
      const dates = await get().loadAvailableDates(market.symbol);
      if (get().mode !== "simulator") return;
      useMarketStore.setState({ selectedChainExpiry: "" }); // today's expiry is not the replay's
      const lastDate = dates[dates.length - 1];
      const previous = get().simDatetimeIso;
      // Come back to the moment the user left, if there is data for it.
      const targetIso =
        previous && dates.includes(getIstDateStr(previous))
          ? previous
          : lastDate
            ? `${lastDate}T09:20:00+05:30`
            : market.asOfIso || new Date().toISOString();
      await get().jumpToDateTime(targetIso);
    } else {
      try {
        useMarketStore.setState({ selectedChainExpiry: "" });
        const snap = await market.loadChain(market.symbol);
        if (get().mode !== "builder") return;
        const cids = useStrategyStore.getState().legs.map((l) => l.contract_id);
        void market.refreshActiveLegQuotes(cids);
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
      : `No past data is stored for ${market.symbol} yet. Download it from Dhan?`;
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

    // On a new day follow the nearest expiry, unless a later one was picked on purpose.
    const onNearest = market.selectedChainExpiry === market.expiries[0]?.expiry_date;
    const newDay = getIstDateStr(targetIso) !== getIstDateStr(market.asOfIso);
    const chainExpiry = onNearest && newDay ? "" : market.selectedChainExpiry;

    clearSimulatorPrefetchCache();
    _queuedStep = null;
    const seq = ++_requestSeq;
    set({ isStepping: true, isPlaying: false, error: null });
    try {
      const res = await jumpSimulator({
        symbol: market.symbol,
        target_dt: targetIso,
        chain_expiry: chainExpiry || null,
        active_contracts: activeContracts,
        open_legs: effectiveLegs,
      });
      if (seq !== _requestSeq || get().mode !== "simulator") return;
      showMoment(res);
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
      if (seq !== _requestSeq) return;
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

    const seq = ++_requestSeq;
    const cachedRes = _stepPrefetchCache.get(cacheKey);
    const inflightReq = cachedRes ? null : _stepInflight.get(cacheKey);
    if (!cachedRes) {
      set({ isStepping: true, error: null });
    }
    try {
      const early = cachedRes ?? (inflightReq ? await inflightReq : null);
      const res =
        early && !early.settled_legs?.length
          ? early
          : await stepSimulator({
              symbol: market.symbol,
              current_as_of: curIso,
              step,
              chain_expiry: market.selectedChainExpiry || null,
              active_contracts: activeContracts,
              open_legs: effectiveLegs,
              dry_run: false,
            });
      if (seq !== _requestSeq) return;
      _stepPrefetchCache.delete(cacheKey);
      showMoment(res);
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
      if (seq !== _requestSeq) return;
      _queuedStep = null;
      set({
        isStepping: false,
        isPlaying: false,
        error: err instanceof Error ? err.message : "Simulator step failed",
      });
    }
  },
}));
