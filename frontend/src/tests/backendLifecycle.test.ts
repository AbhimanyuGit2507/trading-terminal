import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RENDER_KEEPALIVE_INTERVAL_MS, useBackendStore } from "@/stores/backendStore";
import { clearTerminalKey } from "@/lib/auth";

describe("TradeFastly Backend Wake-Up, Auth Gate & Keep-Alive", () => {
  beforeEach(() => {
    clearTerminalKey();
    useBackendStore.setState({
      phase: "checking",
      wakeAttempts: 0,
      wakeElapsedSec: 0,
      authRequired: false,
      authError: null,
      lastKeepAliveAt: null,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("moves to ready when backend health is OK and auth is not required", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: "ok" }), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ auth_required: false, environment: "development" }),
          { status: 200 }
        )
      );
    vi.stubGlobal("fetch", fetchMock);

    await useBackendStore.getState().ensureBackendAwakeAndAuthed();
    expect(useBackendStore.getState().phase).toBe("ready");
    expect(useBackendStore.getState().authRequired).toBe(false);
  });

  it("locks when backend requires TERMINAL_ACCESS_KEY and unlocks on valid passcode", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: "ok" }), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ auth_required: true, environment: "production" }),
          { status: 200 }
        )
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ authenticated: true }), { status: 200 })
      );
    vi.stubGlobal("fetch", fetchMock);

    await useBackendStore.getState().ensureBackendAwakeAndAuthed();
    expect(useBackendStore.getState().phase).toBe("locked");
    expect(useBackendStore.getState().authRequired).toBe(true);

    const ok = await useBackendStore.getState().unlockWithPasscode("my-passcode", true);
    expect(ok).toBe(true);
    expect(useBackendStore.getState().phase).toBe("ready");
  });

  it("keeps backend alive on interval while open and stops on cleanup", async () => {
    vi.useFakeTimers();
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ status: "ok" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    useBackendStore.setState({ phase: "ready" });
    const stop = useBackendStore.getState().startKeepAlive();

    await vi.advanceTimersByTimeAsync(RENDER_KEEPALIVE_INTERVAL_MS + 100);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    stop();
    await vi.advanceTimersByTimeAsync(RENDER_KEEPALIVE_INTERVAL_MS * 2);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

