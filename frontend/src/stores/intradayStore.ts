import { create } from "zustand";
import { getIntraday } from "@/lib/api/client";
import type { IntradaySettings, IntradayState, IntradayTrade } from "@/lib/api/types";

interface IntradayStore {
  data: IntradayState | null;
  problem: string | null;
  /** The option chosen on the page. Its price and candle are streamed too. */
  chosen: string | null;
  load: () => Promise<void>;
  put: (trade: IntradayTrade) => void;
  setSettings: (settings: IntradaySettings) => void;
  choose: (contractId: string | null) => void;
}

let asked = 0;

export const useIntradayStore = create<IntradayStore>((set) => ({
  data: null,
  problem: null,
  chosen: null,
  load: async () => {
    const mine = ++asked;
    try {
      const data = (await getIntraday()) as IntradayState;
      // An answer that was already on its way when something changed would show the old state.
      if (mine === asked) set({ data, problem: null });
    } catch (err) {
      if (mine === asked) set({ problem: err instanceof Error ? err.message : "Could not be loaded." });
    }
  },
  put: (trade) => {
    asked++;
    set((s) => {
      if (!s.data) return s;
      const known = s.data.trades.some((t) => t.id === trade.id);
      const trades = known ? s.data.trades.map((t) => (t.id === trade.id ? trade : t)) : [trade, ...s.data.trades];
      return { data: { ...s.data, trades } };
    });
  },
  setSettings: (settings) => {
    asked++;
    set((s) => (s.data ? { data: { ...s.data, settings } } : s));
  },
  choose: (chosen) => set({ chosen }),
}));
