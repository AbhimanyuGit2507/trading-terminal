import { useEffect } from "react";
import { create } from "zustand";
import { getDhanSync } from "@/lib/api/client";
import type { DhanSync } from "@/lib/api/types";
import { inUse } from "@/lib/rest";
import { useMarketStore } from "@/stores/marketStore";

const EVERY_MS = 10_000;

interface SyncStore {
  sync: DhanSync | null;
  load: () => Promise<void>;
}

let loading = false;

export const useSyncStore = create<SyncStore>((set) => ({
  sync: null,
  load: async () => {
    if (loading) return;
    loading = true;
    try {
      set({ sync: await getDhanSync() });
    } catch {
      // Without an answer nothing is claimed about Dhan.
      set((s) => ({
        sync: {
          connected: false,
          problem: "The app's server does not answer.",
          checked_at: s.sync?.checked_at ?? null,
          contracts: [],
          orders: [],
        },
      }));
    } finally {
      loading = false;
    }
  },
}));

let watchers = 0;
let timer: ReturnType<typeof setInterval> | null = null;

function look(): void {
  const open = useMarketStore.getState().marketSchedule?.is_market_open_now ?? true;
  if (!document.hidden && open && inUse()) void useSyncStore.getState().load();
}

/**
 * The comparison with Dhan, kept current every 10 seconds while the page is visible and the market is open.
 * Several screens share one timer. Pass false where there is no real money on the screen.
 */
export function useDhanSync(wanted = true): DhanSync | null {
  const sync = useSyncStore((s) => s.sync);
  useEffect(() => {
    if (!wanted) return;
    watchers += 1;
    if (watchers === 1) timer = setInterval(look, EVERY_MS);
    void useSyncStore.getState().load(); // once, also when the market is closed
    document.addEventListener("visibilitychange", look);
    return () => {
      document.removeEventListener("visibilitychange", look);
      watchers -= 1;
      if (watchers === 0 && timer) clearInterval(timer);
    };
  }, [wanted]);
  return wanted ? sync : null;
}
