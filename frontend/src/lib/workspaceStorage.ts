import type { IndexSymbol } from "@/lib/api/types";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import {
  currentWorkspaces,
  type ModeWorkspaceSnapshot,
  useStrategyStore,
} from "@/stores/strategyStore";

const KEY = "tradefastly_workspace_v1";

interface StoredWorkspace {
  symbol: IndexSymbol;
  simDatetimeIso: string;
  workspaces: Record<"builder" | "simulator", ModeWorkspaceSnapshot>;
}

/** Bring back both workspaces after a refresh. Returns the index the user was looking at. */
export function restoreWorkspaces(): IndexSymbol | null {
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
    const data: StoredWorkspace = {
      symbol: useMarketStore.getState().symbol,
      simDatetimeIso: useSimulatorStore.getState().simDatetimeIso,
      workspaces: currentWorkspaces(),
    };
    try {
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
