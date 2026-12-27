import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { isSessionTime, mayRest, noteUse, REST_AFTER_MS, restWhenUnused, type PageState } from "@/lib/rest";
import { useBackendStore } from "@/stores/backendStore";
import type { IntradayState } from "@/lib/api/types";
import { useIntradayStore } from "@/stores/intradayStore";
import { useMarketStore } from "@/stores/marketStore";

const unused: PageState = { idleMs: REST_AFTER_MS, hidden: false, marketOpen: false, holding: false, playing: false };

describe("a page nobody uses", () => {
  it("rests when the market is closed, but not while used or playing", () => {
    expect(mayRest(unused)).toBe(true);
    expect(mayRest({ ...unused, holding: true })).toBe(true);
    expect(mayRest({ ...unused, idleMs: REST_AFTER_MS - 1 })).toBe(false);
    expect(mayRest({ ...unused, playing: true })).toBe(false);
  });

  it("never rests in an open market while it is on screen or guards an order", () => {
    const open = { ...unused, marketOpen: true };
    expect(mayRest(open)).toBe(false);
    expect(mayRest({ ...open, hidden: true, holding: true })).toBe(false);
    expect(mayRest({ ...open, hidden: true })).toBe(true);
  });

  it("knows the session in India time", () => {
    const hours = { market_open_ist: "09:15", market_close_ist: "15:45" };
    expect(isSessionTime(new Date("2026-12-28T09:04:00+05:30"), hours)).toBe(false);
    expect(isSessionTime(new Date("2026-12-28T09:05:00+05:30"), hours)).toBe(true);
    expect(isSessionTime(new Date("2026-12-28T15:45:00+05:30"), hours)).toBe(false);
    expect(isSessionTime(new Date("2026-12-27T12:00:00+05:30"), hours)).toBe(false);
  });
});

describe("resting and carrying on", () => {
  const asked = vi.fn();
  let listeners: Record<string, () => void>;
  let stop: () => void;
  let open = false;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-27T20:00:00+05:30")); // a Sunday evening
    listeners = {};
    open = false;
    const add = (name: string, fn: () => void) => void (listeners[name] = fn);
    vi.stubGlobal("window", { addEventListener: add, removeEventListener: () => undefined, sessionStorage: { getItem: () => null }, localStorage: { getItem: () => null } });
    vi.stubGlobal("document", { hidden: false, addEventListener: add, removeEventListener: () => undefined });
    asked.mockReset();
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      asked(new URL(url).pathname);
      const body = url.includes("market-schedule")
        ? { is_market_open_now: open, market_open_ist: "09:15", market_close_ist: "15:45" }
        : { status: "ok", auth_required: false };
      return new Response(JSON.stringify(body), { status: 200 });
    }));
    useBackendStore.setState({ phase: "ready" });
    useMarketStore.setState({ marketSchedule: null });
    stop = restWhenUnused();
  });
  afterEach(() => {
    stop();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });
  const phase = () => useBackendStore.getState().phase;
  const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

  it("goes silent after 15 minutes and carries on at a touch", async () => {
    await wait(REST_AFTER_MS - 60_000);
    expect(phase()).toBe("ready");
    await wait(60_000);
    expect(phase()).toBe("resting");
    asked.mockReset();
    await wait(3 * 3600_000);
    expect(asked).not.toHaveBeenCalled();
    listeners.pointerdown();
    await wait(100);
    expect(phase()).toBe("ready");
  });

  it("stays while a download reports that it needs the server", async () => {
    for (let i = 0; i < 40; i++) {
      await wait(60_000);
      noteUse();
    }
    expect(phase()).toBe("ready");
  });

  it("in the background it stays awake while a level is waiting, to sound the alarm", async () => {
    open = true;
    vi.stubGlobal("document", { hidden: true, addEventListener: () => undefined, removeEventListener: () => undefined });
    useIntradayStore.setState({ data: { levels: [{ status: "WAITING" }] } as IntradayState });
    await wait(2 * REST_AFTER_MS);
    expect(phase()).toBe("ready");
    useIntradayStore.setState({ data: { levels: [{ status: "DONE" }] } as IntradayState });
    await wait(60_000);
    expect(phase()).toBe("resting");
    useIntradayStore.setState({ data: null });
  });

  it("carries on by itself when the market opens", async () => {
    await wait(REST_AFTER_MS);
    expect(phase()).toBe("resting");
    open = true;
    await wait(new Date("2026-12-28T09:04:00+05:30").getTime() - Date.now());
    expect(phase()).toBe("resting");
    await wait(2 * 60_000);
    expect(phase()).toBe("ready");
    await wait(3600_000);
    expect(phase()).toBe("ready");
  });

  it("opened on a holiday, it rests and stays silent", async () => {
    vi.setSystemTime(new Date("2026-12-28T10:30:00+05:30"));
    noteUse();
    await wait(REST_AFTER_MS + 60_000);
    expect(phase()).toBe("resting");
    await wait(3600_000);
    expect(phase()).toBe("resting");
  });

  it("on a holiday it looks once and rests again", async () => {
    await wait(REST_AFTER_MS);
    await wait(new Date("2026-12-28T09:06:00+05:30").getTime() - Date.now());
    expect(phase()).toBe("ready");
    await wait(REST_AFTER_MS + 60_000);
    expect(phase()).toBe("resting");
    asked.mockReset();
    await wait(4 * 3600_000);
    expect(asked).not.toHaveBeenCalled();
  });
});
