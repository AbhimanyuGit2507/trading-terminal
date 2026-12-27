import { create } from "zustand";
import { getIntraday } from "@/lib/api/client";
import type { IntradayState, IntradayTrade } from "@/lib/api/types";

interface IntradayStore {
  data: IntradayState | null;
  problem: string | null;
  /** The options the buttons would trade, joined with "|". Their prices and candles are streamed too. */
  chosen: string;
  load: () => Promise<void>;
  put: (...trades: IntradayTrade[]) => void;
  /** Rules, buttons or stocks as the server has just saved them. */
  saved: (part: Partial<Pick<IntradayState, "rules" | "buttons" | "stocks">>) => void;
  /** The whole state, as the server gave it with its answer to a change. */
  took: (data: IntradayState) => void;
  choose: (contractIds: string[]) => void;
}

let asked = 0;

export const useIntradayStore = create<IntradayStore>((set) => ({
  data: null,
  problem: null,
  chosen: "",
  load: async () => {
    const mine = ++asked;
    try {
      const data = await getIntraday();
      // An answer that was already on its way when something changed would show the old state.
      if (mine === asked) set({ data, problem: null });
    } catch (err) {
      if (mine === asked) set({ problem: err instanceof Error ? err.message : "Could not be loaded." });
    }
  },
  put: (...trades) => {
    asked++;
    set((s) => {
      if (!s.data) return s;
      const fresh = new Map(trades.map((t) => [t.id, t]));
      const kept = s.data.trades.map((t) => fresh.get(t.id) ?? t);
      const known = new Set(kept.map((t) => t.id));
      return { data: { ...s.data, trades: [...trades.filter((t) => !known.has(t.id)), ...kept] } };
    });
  },
  saved: (part) => {
    asked++;
    set((s) => (s.data ? { data: { ...s.data, ...part } } : s));
  },
  took: (data) => {
    asked++;
    set({ data, problem: null });
  },
  choose: (contractIds) => set({ chosen: [...new Set(contractIds)].sort().join("|") }),
}));
