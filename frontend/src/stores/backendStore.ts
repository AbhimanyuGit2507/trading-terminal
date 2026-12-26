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

export type BackendLifecyclePhase = "checking" | "waking" | "locked" | "ready" | "resting";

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
  /** Stop asking the server for anything until the page is used again (lib/rest.ts). */
  rest: () => void;
  startKeepAlive: () => () => void;
}

interface Asked {
  status: ReturnType<typeof getAuthStatus>;
  verified: ReturnType<typeof verifyTerminalPasscode> | null;
}

/** What the server says about the passcode, or null when it didn't say anything. */
async function answered({ status, verified }: Asked): Promise<Pick<BackendLifecycleState, "phase" | "authRequired"> | null> {
  try {
    if (!(await status).auth_required) return { phase: "ready", authRequired: false };
    if (verified && (await verified).authenticated) return { phase: "ready", authRequired: true };
  } catch (err) {
    if (!(err instanceof ApiError) || err.status >= 500) return null;
    // Only a real "wrong passcode" answer may forget it.
    if (err.status === 401) clearTerminalKey();
  }
  return { phase: "locked", authRequired: true };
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

  rest: () => {
    setBackendReadyForLogs(false);
    set({ phase: "resting" });
  },

  ensureBackendAwakeAndAuthed: async () => {
    setBackendReadyForLogs(false);
    if (get().phase === "resting") set({ phase: "checking" });
    const startMs = Date.now();
    let attempts = 0;

    // Ask everything at once: one round trip instead of three when the server is awake.
    const ask = (): Asked => {
      const key = getTerminalKey();
      const status = getAuthStatus();
      const verified = key ? verifyTerminalPasscode(key) : null;
      // Their errors are handled below, once the server is known to be awake.
      status.catch(() => undefined);
      verified?.catch(() => undefined);
      return { status, verified };
    };
    let asked: Asked | null = null;

    // Only the server can say that a passcode is needed. While it doesn't answer, keep trying.
    while (true) {
      attempts += 1;
      const ping = pingBackendHealth(8000);
      asked ??= ask();
      if (await ping) {
        if (attempts > 1) asked = ask(); // the first ones went to a server that didn't answer
        const phase = await answered(asked);
        if (phase !== null) {
          setBackendReadyForLogs(phase.phase === "ready");
          set({ ...phase, authError: null, ...(phase.phase === "ready" ? { lastKeepAliveAt: Date.now() } : {}) });
          return;
        }
      }
      set({
        phase: "waking",
        wakeAttempts: attempts,
        wakeElapsedSec: Math.max(1, Math.round((Date.now() - startMs) / 1000)),
      });
      await new Promise((r) => setTimeout(r, 3000));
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
