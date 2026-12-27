import type { MarketSymbol } from "@/lib/api/types";
import { holdsDhanWork } from "@/lib/orders/book";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import {
  currentWorkspaces,
  type ModeWorkspaceSnapshot,
  useStrategyStore,
} from "@/stores/strategyStore";

const KEY = "tradefastly_workspace_v1";

interface StoredWorkspace {
  /** Which browser tab wrote this. */
  tab?: string;
  symbol: MarketSymbol;
  simDatetimeIso: string;
  workspaces: Record<"builder" | "simulator", ModeWorkspaceSnapshot>;
}

/** Stays the same when this tab is refreshed, and differs between tabs. */
function tabId(): string {
  let id = window.sessionStorage.getItem(`${KEY}_tab`);
  if (!id) {
    id = crypto.randomUUID();
    window.sessionStorage.setItem(`${KEY}_tab`, id);
  }
  return id;
}

function holdsPositions(ws: StoredWorkspace["workspaces"]): boolean {
  return holdsDhanWork([...(ws.builder?.legs ?? []), ...(ws.simulator?.legs ?? [])]);
}

/** True if another tab stored real positions that this tab doesn't know about. */
function wouldLosePositions(next: StoredWorkspace): boolean {
  const raw = window.localStorage.getItem(KEY);
  if (!raw) return false;
  const stored = JSON.parse(raw) as StoredWorkspace;
  return (
    stored.tab !== next.tab && holdsPositions(stored.workspaces) && !holdsPositions(next.workspaces)
  );
}

/** Bring back both workspaces after a refresh. Returns the index the user was looking at. */
export function restoreWorkspaces(): MarketSymbol | null {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return null;
    const saved = JSON.parse(raw) as StoredWorkspace;
    const { builder, simulator } = saved.workspaces;
    if (!Array.isArray(builder?.legs) || !Array.isArray(simulator?.legs)) return null;
    // Never overwrite work already on screen (for example after unlocking again).
    const now = currentWorkspaces();
    if (now.builder.legs.length > 0 || now.simulator.legs.length > 0) return null;
    useStrategyStore.setState((s) => ({
      ...saved.workspaces[s.workspaceMode],
      workspacesByMode: { builder, simulator },
    }));
    if (saved.simDatetimeIso) {
      useSimulatorStore.setState({ simDatetimeIso: saved.simDatetimeIso });
    }
    return saved.symbol ?? null;
  } catch {
    return null;
  }
}

/** Keep the browser copy current. Returns the function that stops it. */
export function keepWorkspacesSaved(): () => void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  const save = () => {
    timer = null;
    try {
      const data: StoredWorkspace = {
        tab: tabId(),
        symbol: useMarketStore.getState().symbol,
        simDatetimeIso: useSimulatorStore.getState().simDatetimeIso,
        workspaces: currentWorkspaces(),
      };
      if (wouldLosePositions(data)) return;
      window.localStorage.setItem(KEY, JSON.stringify(data));
    } catch {
      // Storage full or blocked: the app still works, it just won't survive a refresh.
    }
  };
  const soon = () => {
    timer ??= setTimeout(save, 400);
  };
  const flush = () => {
    if (timer) clearTimeout(timer);
    save();
  };
  const stops = [
    useStrategyStore.subscribe(soon),
    useSimulatorStore.subscribe(soon),
    useMarketStore.subscribe((s) => s.symbol, soon),
  ];
  window.addEventListener("pagehide", flush);
  return () => {
    stops.forEach((stop) => stop());
    window.removeEventListener("pagehide", flush);
    if (timer) clearTimeout(timer);
  };
}
