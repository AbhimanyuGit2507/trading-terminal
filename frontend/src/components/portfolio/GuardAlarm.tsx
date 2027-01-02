"use client";

import { BellRing } from "lucide-react";
import { useEffect, useMemo } from "react";
import { AlertAnswers } from "@/components/portfolio/GuardControls";
import { beep } from "@/lib/beep";
import { needsWatching, ringing } from "@/lib/guards";
import { useBackendStore } from "@/stores/backendStore";
import { useGuardStore } from "@/stores/guardStore";
import { useMarketStore } from "@/stores/marketStore";

const WATCHING_MS = 3_000;
const QUIET_MS = 60_000;
const NEWS_MS = 10 * 60_000; // older than this, it is shown but makes no sound

/** Says on every page, with a sound, that a saved strategy reached its stop loss or target. Stays until answered. */
export function GuardAlarm() {
  const ready = useBackendStore((s) => s.phase === "ready");
  const state = useGuardStore((s) => s.state);
  const load = useGuardStore((s) => s.load);
  const marketOpen = useMarketStore((s) => s.marketSchedule?.is_market_open_now ?? true);
  const busy = needsWatching(state) && marketOpen;
  useEffect(() => {
    if (!ready) return;
    void load();
    // A hidden page still has to make the sound. Without levels it only looks for ones set elsewhere.
    const timer = setInterval(() => (busy || !document.hidden) && void load(), busy ? WATCHING_MS : QUIET_MS);
    return () => clearInterval(timer);
  }, [ready, busy, load]);

  const news = useMemo(() => ringing(state), [state]);
  const loud = news
    .filter(({ alert }) => Date.now() - Date.parse(alert.at) < NEWS_MS)
    .map(({ guard, alert }) => `${guard.strategy_id}|${alert.level}|${alert.at}`)
    .join(",");
  useEffect(() => {
    if (!loud) return;
    beep();
    let left = 5;
    const timer = setInterval(() => (left-- > 0 ? beep() : clearInterval(timer)), 5000);
    return () => clearInterval(timer);
  }, [loud]);

  if (!ready || news.length === 0) return null;
  return (
    <div role="alertdialog" aria-label="Stop loss or target reached" className="fixed inset-x-2 bottom-3 z-[61] mx-auto max-w-lg rounded-xl border-2 border-amber-400 bg-[#111827] p-3 shadow-2xl">
      <ul className="max-h-[50dvh] space-y-3 overflow-y-auto">
        {news.map(({ guard, alert }) => (
          <li key={`${guard.strategy_id}|${alert.level}`} className="space-y-2">
            <div className="flex items-start gap-2">
              <BellRing className="mt-0.5 h-5 w-5 shrink-0 text-amber-300" aria-hidden />
              <p className="min-w-0 break-words text-sm font-semibold text-slate-100">
                {guard.name}
                <span className={`ml-1.5 text-[11px] font-bold ${guard.real ? "text-rose-300" : "text-slate-400"}`}>{guard.real ? "Real money" : "Paper"}</span>
                <span className="block text-xs font-normal text-slate-200">
                  {alert.leg_id ? `${alert.name}: ` : "Whole strategy: "}
                  {alert.text}
                </span>
                {alert.message && <span className="block text-xs font-normal text-rose-300">{alert.message}</span>}
              </p>
            </div>
            <AlertAnswers guard={guard} alert={alert} />
          </li>
        ))}
      </ul>
    </div>
  );
}
