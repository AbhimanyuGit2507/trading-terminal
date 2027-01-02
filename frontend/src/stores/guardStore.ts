import { create } from "zustand";
import { answerGuard, getGuards, getSlippage, saveGuard } from "@/lib/api/client";
import type { GuardsState, GuardUpdate, StrategySlippage } from "@/lib/api/types";
import { newExits } from "@/lib/guards";
import { followExits } from "@/stores/strategyStore";

interface GuardStore {
  state: GuardsState | null;
  /** By strategy, of everything that was ordered for it. */
  slippage: Record<string, StrategySlippage>;
  /** Goes up when the server closed something, so that lists of strategies are read again. */
  exitsSeen: number;
  load: () => Promise<void>;
  loadSlippage: () => Promise<void>;
  /** Both fail with a sentence for the user. */
  save: (strategyId: string, req: GuardUpdate) => Promise<void>;
  answer: (strategyId: string, level: string, answer: "exit" | "keep") => Promise<void>;
}

let asked = 0;

export const useGuardStore = create<GuardStore>((set, get) => {
  const take = (state: GuardsState): void => {
    const closed = newExits(get().state, state);
    set((s) => ({ state, exitsSeen: s.exitsSeen + (closed.length > 0 ? 1 : 0) }));
    for (const id of closed) void followExits(id).catch(() => undefined); // the next save brings it too
  };
  /** An answer that was on its way while something changed would show the old state. */
  const ask = async (request: () => Promise<GuardsState>): Promise<void> => {
    const mine = ++asked;
    const state = await request();
    if (mine === asked) take(state);
  };
  return {
    state: null,
    slippage: {},
    exitsSeen: 0,
    load: () => ask(getGuards).catch(() => undefined),
    loadSlippage: async () => {
      try {
        set({ slippage: Object.fromEntries((await getSlippage()).map((s) => [s.strategy_id, s])) });
      } catch {
        // Shown as not known.
      }
    },
    save: (strategyId, req) => ask(() => saveGuard(strategyId, req)),
    answer: async (strategyId, level, answer) => {
      try {
        await ask(() => answerGuard(strategyId, level, answer));
      } catch (err) {
        void get().load(); // the alert says what came of it
        throw err;
      }
    },
  };
});
