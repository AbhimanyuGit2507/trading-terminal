import { create } from "zustand";
import { fetchStockHistory, getStocks } from "@/lib/api/client";
import type { Stocks } from "@/lib/api/types";
import { getIstDateStr } from "@/lib/format";

const KEY = "tradefastly_stocks_v1";
const FRESH_MS = 10 * 60_000;
const RECENT = 6;

interface StocksState {
  data: Stocks | null;
  problem: string | null;
  starred: string[];
  recent: string[];
  /** Load the list if it is not here yet, or old. */
  load: (again?: boolean) => Promise<void>;
  fetchHistory: () => Promise<void>;
  used: (symbol: string) => void;
  toggleStar: (symbol: string) => void;
  /** Bring back what this browser remembers. */
  restore: () => void;
}

let loadedAt = 0;
let asking: Promise<void> | null = null;

function remember({ starred, recent }: Pick<StocksState, "starred" | "recent">): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify({ starred, recent }));
  } catch {
    // Without storage they last until the page is closed.
  }
}

export const useStocksStore = create<StocksState>((set, get) => ({
  data: null,
  problem: null,
  starred: [],
  recent: [],
  load: async (again = false) => {
    if (!again && get().data && Date.now() - loadedAt < FRESH_MS) return;
    asking ??= getStocks()
      .then((data) => {
        loadedAt = Date.now();
        set({ data, problem: null });
      })
      .catch((err: unknown) => {
        set({ problem: err instanceof Error ? err.message : "The stocks could not be loaded." });
      })
      .finally(() => {
        asking = null;
      });
    await asking;
  },
  fetchHistory: async () => {
    try {
      const sync = await fetchStockHistory(365);
      set((s) => ({ data: s.data ? { ...s.data, sync } : s.data, problem: null }));
    } catch (err) {
      set({ problem: err instanceof Error ? err.message : "The history could not be started." });
    }
  },
  used: (symbol) => {
    set((s) => ({ recent: [symbol, ...s.recent.filter((x) => x !== symbol)].slice(0, RECENT) }));
    remember(get());
  },
  toggleStar: (symbol) => {
    set((s) => ({
      starred: s.starred.includes(symbol) ? s.starred.filter((x) => x !== symbol) : [...s.starred, symbol],
    }));
    remember(get());
  },
  restore: () => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(KEY) ?? "{}") as Partial<StocksState>;
      const names = (list: unknown) => (Array.isArray(list) ? list.filter((x): x is string => typeof x === "string") : []);
      set({ starred: names(saved.starred), recent: names(saved.recent) });
    } catch {
      // Unreadable: start without.
    }
  },
}));

/** Whether NSE's ban list for today names this stock. An old list says nothing about today. */
export function bannedToday(data: Stocks | null, symbol: string): boolean {
  return data?.ban_day === getIstDateStr() && data.stocks.some((s) => s.symbol === symbol && s.banned);
}
