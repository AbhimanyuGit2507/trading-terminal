import { useEffect, useRef, useState } from "react";
import { getIntradayReady } from "@/lib/api/client";
import type { IntradayReady, IntradayRunKey } from "@/lib/api/types";

/** What each big button would trade right now, asked every 2 seconds while prices are live. */
export function useReady(what: (IntradayRunKey & { boost: boolean; match_premium: boolean }) | null, live: boolean, version: string): { ready: IntradayReady | null; problem: string | null } {
  const [state, setState] = useState<{ name: string; ready: IntradayReady | null; problem: string | null }>({ name: "", ready: null, problem: null });
  const name = what ? JSON.stringify(what) : "";
  const newest = useRef(0);
  useEffect(() => {
    if (!name) return;
    let waiting = false;
    const ask = async (first = false) => {
      if (waiting || (document.hidden && !first)) return;
      waiting = true;
      const mine = ++newest.current;
      try {
        const ready = await getIntradayReady({ ...JSON.parse(name), id: crypto.randomUUID(), button: "UP" });
        if (mine === newest.current) setState({ name, ready, problem: null });
      } catch (err) {
        if (mine === newest.current) setState({ name, ready: null, problem: err instanceof Error ? err.message : "Not known right now." });
      } finally {
        waiting = false;
      }
    };
    void ask(true);
    const timer = setInterval(() => void ask(), live ? 2_000 : 30_000);
    return () => clearInterval(timer);
  }, [name, live, version]);
  return state.name === name && name ? state : { ready: null, problem: null };
}
