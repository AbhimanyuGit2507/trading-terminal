import { useCallback, useEffect, useRef, useState } from "react";
import { type ChartLines, getChartLines, saveChartLines } from "@/lib/api/candles";
import { inUse } from "@/lib/rest";

const AGAIN_MS = 5000;

/** The lines and the lock of a symbol. Every change is saved on the server, the newest one last. */
export function useLines(symbol: string) {
  const [state, setState] = useState<{ symbol: string; data: ChartLines } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const save = useRef<(data: ChartLines) => void>(() => undefined);

  useEffect(() => {
    let stopped = false;
    let saving = false;
    let waiting: ChartLines | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setProblem(null);

    const load = async () => {
      clearTimeout(timer);
      if (stopped || saving || waiting || document.hidden) return;
      let again = !inUse();
      if (!again) {
        try {
          const data = await getChartLines(symbol);
          if (stopped || saving || waiting) return;
          setState({ symbol, data });
          setProblem(null);
        } catch {
          if (!stopped) setProblem("Your lines could not be loaded. Trying again.");
          again = true;
        }
      }
      if (again && !stopped) timer = setTimeout(() => void load(), AGAIN_MS);
    };

    const send = async () => {
      clearTimeout(timer);
      if (saving) return;
      saving = true;
      while (waiting) {
        const data: ChartLines = waiting;
        waiting = null;
        try {
          await saveChartLines(symbol, data);
          if (!stopped) setProblem(null);
        } catch {
          waiting ??= data;
          if (stopped) break;
          setProblem("Your lines are not saved yet. Trying again.");
          timer = setTimeout(() => void send(), AGAIN_MS);
          break;
        }
      }
      saving = false;
    };

    save.current = (data) => {
      waiting = data;
      void send();
    };
    const onVisible = () => void load(); // another device may have changed them
    document.addEventListener("visibilitychange", onVisible);
    void load();
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [symbol]);

  const change = useCallback(
    (data: ChartLines, store: boolean) => {
      setState({ symbol, data });
      if (store) save.current(data);
    },
    [symbol]
  );

  return { data: state?.symbol === symbol ? state.data : null, problem, change };
}
