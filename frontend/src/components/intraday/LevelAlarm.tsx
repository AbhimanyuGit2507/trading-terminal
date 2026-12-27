"use client";

import { AlertTriangle, BellRing, CheckCircle2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { BUTTON } from "@/components/ui/panel";
import { buttonName, isWaiting, reachedLevels } from "@/lib/intradayLevels";
import { useBackendStore } from "@/stores/backendStore";
import { useIntradayStore } from "@/stores/intradayStore";
import { useUiStore } from "@/stores/uiStore";

const KEY = "tradefastly-levels-seen";
const LOOK_MS = 5000;
const NEWS_MS = 10 * 60_000; // older than this, it is shown but makes no sound

function readSeen(): string[] {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(saved) ? saved.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

function beep(): void {
  try {
    const audio = new AudioContext();
    for (const start of [0, 0.25, 0.5]) {
      const tone = audio.createOscillator();
      const volume = audio.createGain();
      tone.frequency.value = 880;
      volume.gain.value = 0.15;
      tone.connect(volume).connect(audio.destination);
      tone.start(audio.currentTime + start);
      tone.stop(audio.currentTime + start + 0.15);
    }
    setTimeout(() => void audio.close(), 1200);
  } catch {
    // No sound here. The message is on the screen.
  }
}

/** Says on every page, with a sound, that a level was reached. Stays until the person has seen it. */
export function LevelAlarm() {
  const ready = useBackendStore((s) => s.phase === "ready");
  const levels = useIntradayStore((s) => s.data?.levels);
  const load = useIntradayStore((s) => s.load);
  const onIntraday = useUiStore((s) => s.navMode === "intraday");
  const [seen, setSeen] = useState<string[] | null>(null);
  useEffect(() => setSeen(readSeen()), []);

  const known = levels !== undefined;
  const waiting = levels?.some(isWaiting) ?? false;
  // The Intraday page asks by itself while it is in front.
  useEffect(() => {
    if (!ready) return;
    if (!known) void load();
    if (!waiting) return;
    const timer = setInterval(() => (document.hidden || !onIntraday) && void load(), LOOK_MS);
    return () => clearInterval(timer);
  }, [ready, known, waiting, onIntraday, load]);

  const news = useMemo(() => (seen && levels ? reachedLevels(levels, new Set(seen)) : []), [levels, seen]);
  const loud = news.filter((l) => l.acted_at && Date.now() - Date.parse(l.acted_at) < NEWS_MS).map((l) => l.id).join("|");
  useEffect(() => {
    if (!loud) return;
    beep();
    let left = 5;
    const timer = setInterval(() => (left-- > 0 ? beep() : clearInterval(timer)), 5000);
    return () => clearInterval(timer);
  }, [loud]);

  if (news.length === 0) return null;
  const done = () => {
    const all = [...(seen ?? []), ...news.map((l) => l.id)].slice(-200);
    setSeen(all);
    try {
      window.localStorage.setItem(KEY, JSON.stringify(all));
    } catch {
      // Shown again after a reload, nothing worse.
    }
  };
  return (
    <div role="alertdialog" aria-label="Level reached" className="fixed inset-x-2 top-16 z-[60] mx-auto max-w-lg rounded-xl border-2 border-amber-400 bg-[#111827] p-3 shadow-2xl">
      <ul className="max-h-[50dvh] space-y-2 overflow-y-auto">
        {news.map((l) => {
          const Icon = l.status === "FAILED" ? AlertTriangle : l.status === "DONE" ? CheckCircle2 : BellRing;
          return (
            <li key={l.id} className="flex items-start gap-2">
              <Icon className={`mt-0.5 h-5 w-5 shrink-0 ${l.status === "FAILED" ? "text-rose-400" : l.status === "DONE" ? "text-emerald-400" : "text-amber-300"}`} aria-hidden />
              <p className="text-sm font-semibold text-slate-100">
                {buttonName(l.button)}
                <span className="ml-1.5 text-[11px] font-bold text-slate-400">{l.trading_mode === "DHAN_LIVE" ? "Real money" : "Paper"}</span>
                <span className="block text-xs font-normal text-slate-200">{l.message}</span>
              </p>
            </li>
          );
        })}
      </ul>
      <button type="button" onClick={done} className={`${BUTTON} mt-3 w-full bg-amber-600 hover:bg-amber-500`}>
        OK
      </button>
    </div>
  );
}
