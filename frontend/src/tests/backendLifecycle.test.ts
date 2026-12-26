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
    vi.unstubAllGlobals();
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

  it("keeps trying when the answer gets lost, instead of asking for the passcode", async () => {
    vi.useFakeTimers();
    const ok = (body: object) => new Response(JSON.stringify(body), { status: 200 });
    let lost = true;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.endsWith("/health")) return ok({ status: "ok" });
      if (lost) throw new TypeError("network down");
      return ok({ auth_required: false, environment: "production" });
    }));
    const done = useBackendStore.getState().ensureBackendAwakeAndAuthed();
    await vi.advanceTimersByTimeAsync(100);
    expect(useBackendStore.getState().phase).toBe("waking");
    lost = false;
    await vi.advanceTimersByTimeAsync(3100);
    await done;
    expect(useBackendStore.getState().phase).toBe("ready");
  });

  it("asks for everything at once instead of one answer at a time", async () => {
    const storage = { getItem: () => "my-passcode", setItem: () => undefined, removeItem: () => undefined };
    vi.stubGlobal("window", { sessionStorage: storage, localStorage: storage });
    const waiting: ((body: object) => void)[] = [];
    const fetchMock = vi.fn(
      (_url: string) =>
        new Promise<Response>((resolve) =>
          waiting.push((body) => resolve(new Response(JSON.stringify(body), { status: 200 })))
        )
    );
    vi.stubGlobal("fetch", fetchMock);

    const done = useBackendStore.getState().ensureBackendAwakeAndAuthed();
    expect(fetchMock.mock.calls.map(([url]) => new URL(url).pathname)).toEqual([
      "/health",
      "/api/v1/system/auth-status",
      "/api/v1/system/auth-verify",
    ]);
    waiting[0]({ status: "ok" });
    waiting[1]({ auth_required: true, environment: "production" });
    waiting[2]({ authenticated: true });
    await done;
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

