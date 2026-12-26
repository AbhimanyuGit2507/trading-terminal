import { create } from "zustand";
import {
  ApiError,
  getAuthStatus,
  pingBackendHealth,
  verifyTerminalPasscode,
} from "@/lib/api/client";
import {
  clearTerminalKey,
  getTerminalKey,
  setBackendReadyForLogs,
  setTerminalKey,
} from "@/lib/auth";

export type BackendLifecyclePhase = "checking" | "waking" | "locked" | "ready";

export const RENDER_KEEPALIVE_INTERVAL_MS = 240_000; // 4m (Render free sleeps after 15m idle)

export interface BackendLifecycleState {
  phase: BackendLifecyclePhase;
  wakeAttempts: number;
  wakeElapsedSec: number;
  authRequired: boolean;
  authError: string | null;
  lastKeepAliveAt: number | null;

  ensureBackendAwakeAndAuthed: () => Promise<void>;
  unlockWithPasscode: (key: string, remember: boolean) => Promise<boolean>;
  markLocked: () => void;
  startKeepAlive: () => () => void;
}

export const useBackendStore = create<BackendLifecycleState>((set, get) => ({
  phase: "checking",
  wakeAttempts: 0,
  wakeElapsedSec: 0,
  authRequired: false,
  authError: null,
  lastKeepAliveAt: null,

  markLocked: () => {
    setBackendReadyForLogs(false);
    set({ phase: "locked", authRequired: true });
  },

  ensureBackendAwakeAndAuthed: async () => {
    setBackendReadyForLogs(false);
    const startMs = Date.now();
    let attempts = 0;

    // Ask everything at once: one round trip instead of three when the server is awake.
    const ask = () => {
      const key = getTerminalKey();
      const status = getAuthStatus();
      const verified = key ? verifyTerminalPasscode(key) : null;
      // Their errors are handled below, once the server is known to be awake.
      status.catch(() => undefined);
      verified?.catch(() => undefined);
      return { status, verified };
    };
    let asked: ReturnType<typeof ask> | null = null;

    while (true) {
      attempts += 1;
      const ping = pingBackendHealth(8000);
      asked ??= ask();
      const ok = await ping;
      if (ok) {
        if (attempts > 1) asked = ask(); // the first ones went to a sleeping server
        break;
      }

      set({
        phase: "waking",
        wakeAttempts: attempts,
        wakeElapsedSec: Math.max(1, Math.round((Date.now() - startMs) / 1000)),
      });
      await new Promise((r) => setTimeout(r, 3000));
    }

    try {
      const authStatus = await asked.status;
      if (!authStatus.auth_required) {
        setBackendReadyForLogs(true);
        set({
          phase: "ready",
          authRequired: false,
          authError: null,
          lastKeepAliveAt: Date.now(),
        });
        return;
      }

      if (asked.verified) {
        try {
          const verified = await asked.verified;
          if (verified.authenticated) {
            setBackendReadyForLogs(true);
            set({
              phase: "ready",
              authRequired: true,
              authError: null,
              lastKeepAliveAt: Date.now(),
            });
            return;
          }
        } catch (err) {
          // Only a real "wrong passcode" answer may forget it, not a network hiccup.
          if (err instanceof ApiError && err.status === 401) clearTerminalKey();
        }
      }

      set({ phase: "locked", authRequired: true, authError: null });
    } catch {
      // Fail closed if auth-status probe fails so protected terminals never bypass lock screen
      set({
        phase: "locked",
        authRequired: true,
        authError: "Unable to verify terminal authentication. Retry or enter passcode.",
      });
    }
  },

  unlockWithPasscode: async (key: string, remember: boolean) => {
    set({ authError: null });
    try {
      const res = await verifyTerminalPasscode(key.trim());
      if (res.authenticated) {
        setTerminalKey(key.trim(), remember);
        setBackendReadyForLogs(true);
        set({
          phase: "ready",
          authRequired: true,
          authError: null,
          lastKeepAliveAt: Date.now(),
        });
        return true;
      }
      set({ authError: "Invalid terminal passcode" });
      return false;
    } catch (err) {
      set({
        authError: err instanceof Error ? err.message : "Authentication failed",
      });
      return false;
    }
  },

  startKeepAlive: () => {
    if (typeof globalThis.setInterval === "undefined") return () => undefined;

    let active = true;
    const ping = async () => {
      if (!active || get().phase !== "ready") return;
      const ok = await pingBackendHealth(8000);
      if (ok && active) {
        set({ lastKeepAliveAt: Date.now() });
      }
    };

    const timer = globalThis.setInterval(() => {
      void ping();
    }, RENDER_KEEPALIVE_INTERVAL_MS);

    const stop = () => {
      active = false;
      globalThis.clearInterval(timer);
    };

    // Stop keep-alive immediately when user closes/leaves the browser page
    if (typeof window !== "undefined") {
      window.addEventListener("pagehide", stop);
      window.addEventListener("beforeunload", stop);
    }

    return () => {
      if (typeof window !== "undefined") {
        window.removeEventListener("pagehide", stop);
        window.removeEventListener("beforeunload", stop);
      }
      stop();
    };
  },
}));
