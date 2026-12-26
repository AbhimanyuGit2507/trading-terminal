import { create } from "zustand";
import { listAccounts } from "@/lib/api/client";
import type { BrokerAccount } from "@/lib/api/types";

interface AccountsState {
  accounts: BrokerAccount[];
  error: string | null;
  load: () => Promise<void>;
  put: (account: BrokerAccount) => void;
}

let changes = 0;

export const useAccountsStore = create<AccountsState>((set) => ({
  accounts: [],
  error: null,
  load: async () => {
    const started = changes;
    try {
      const accounts = await listAccounts();
      // A setting saved while the list was on its way is newer than the list.
      if (started === changes) set({ accounts, error: null });
    } catch (err) {
      set({ error: err instanceof Error ? err.message : "The accounts could not be loaded." });
    }
  },
  put: (account) => {
    changes += 1;
    set((s) => ({
      accounts: s.accounts.some((a) => a.id === account.id)
        ? s.accounts.map((a) => (a.id === account.id ? account : a))
        : [...s.accounts, account],
    }));
  },
}));
