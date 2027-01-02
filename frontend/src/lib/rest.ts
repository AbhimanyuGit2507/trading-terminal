import type { MarketScheduleResponse } from "@/lib/api/types";
import { needsWatching } from "@/lib/guards";
import { isWaiting } from "@/lib/intradayLevels";
import { useBackendStore } from "@/stores/backendStore";
import { useGuardStore } from "@/stores/guardStore";
import { useIntradayStore } from "@/stores/intradayStore";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useStrategyStore } from "@/stores/strategyStore";

/**
 * A page that stays open keeps the free server awake, and its hours are limited. So a page that
 * nobody uses stops asking the server for anything, and carries on at the first touch.
 */
export const REST_AFTER_MS = 15 * 60_000;
const LOOK_EVERY_MS = 60_000;

let lastUse = Date.now();
/** Someone, or a download that has to finish, is using the server right now. */
export const noteUse = (): void => {
  lastUse = Date.now();
};

/** False while the page rests, waits for the server or is locked: then nothing may ask it. */
export const inUse = (): boolean => useBackendStore.getState().phase === "ready";

export interface PageState {
  idleMs: number;
  hidden: boolean;
  marketOpen: boolean;
  /** Open orders of the Builder, whose stops this page watches, or levels whose alarm it has to sound. */
  holding: boolean;
  playing: boolean;
}

export function mayRest(s: PageState): boolean {
  if (s.idleMs < REST_AFTER_MS || s.playing) return false;
  return !s.marketOpen || (s.hidden && !s.holding);
}

/** From ten minutes before the open until the close, India time. Holidays are not known here. */
export function isSessionTime(now: Date, schedule: Pick<MarketScheduleResponse, "market_open_ist" | "market_close_ist"> | null): boolean {
  const ist = new Date(now.getTime() + 330 * 60_000);
  const weekday = ist.getUTCDay();
  const minutes = (hhmm: string) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5));
  const at = ist.getUTCHours() * 60 + ist.getUTCMinutes();
  return (
    weekday >= 1 &&
    weekday <= 5 &&
    at >= minutes(schedule?.market_open_ist ?? "09:15") - 10 &&
    at < minutes(schedule?.market_close_ist ?? "15:45")
  );
}

function holdsOrders(): boolean {
  if (useIntradayStore.getState().data?.levels.some(isWaiting)) return true;
  if (needsWatching(useGuardStore.getState().state)) return true;
  const s = useStrategyStore.getState();
  const legs = s.workspaceMode === "builder" ? s.legs : s.workspacesByMode.builder.legs;
  return legs.some((l) => Boolean(l.pending_action) || (Boolean(l.placed_mode) && l.status === "OPEN"));
}

/** Watch whether the page is used. Returns the function that stops it. */
export function restWhenUnused(): () => void {
  noteUse();
  let resumedOn = "";

  const wake = () => {
    noteUse();
    if (useBackendStore.getState().phase === "resting") void useBackendStore.getState().ensureBackendAwakeAndAuthed();
  };
  const onVisible = () => {
    if (!document.hidden) wake();
  };

  const today = () => new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10);
  const inSession = () => isSessionTime(new Date(), useMarketStore.getState().marketSchedule);

  const look = async () => {
    const { phase, rest } = useBackendStore.getState();
    const state = (): PageState => ({
      idleMs: Date.now() - lastUse,
      hidden: document.hidden,
      marketOpen: useMarketStore.getState().marketSchedule?.is_market_open_now ?? true,
      holding: holdsOrders(),
      playing: useSimulatorStore.getState().mode === "simulator" && useSimulatorStore.getState().isPlaying,
    });
    if (phase === "resting") {
      // A page left open overnight carries on by itself, once a day, when the market opens.
      const wanted = !document.hidden || holdsOrders();
      if (wanted && resumedOn !== today() && inSession()) {
        resumedOn = today();
        wake();
      }
      return;
    }
    if (phase !== "ready" || state().idleMs < REST_AFTER_MS) return;
    await useMarketStore.getState().loadMarketSchedule(); // a hidden page has not kept this current
    if (useBackendStore.getState().phase === "ready" && mayRest(state())) {
      if (inSession()) resumedOn = today(); // the server has just said that this is a holiday
      rest();
    }
  };

  const uses = ["pointerdown", "keydown", "wheel", "touchmove"] as const;
  uses.forEach((name) => window.addEventListener(name, wake, { passive: true, capture: true }));
  document.addEventListener("visibilitychange", onVisible);
  const timer = setInterval(() => void look(), LOOK_EVERY_MS);
  return () => {
    uses.forEach((name) => window.removeEventListener(name, wake, { capture: true }));
    document.removeEventListener("visibilitychange", onVisible);
    clearInterval(timer);
  };
}
