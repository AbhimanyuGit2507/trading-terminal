"use client";

import { AlertTriangle, BellRing, CheckCircle2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { BUTTON, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { actOnIntradayLevel, closeIntradayTrade, dismissIntradayLevel, keepIntradayTrade } from "@/lib/api/client";
import type { IntradayLevel, IntradayState, IntradayTrade } from "@/lib/api/types";
import { beep } from "@/lib/beep";
import { isOpenTrade } from "@/lib/intraday";
import { buttonName, isWaiting, reachedLevels } from "@/lib/intradayLevels";
import { useBackendStore } from "@/stores/backendStore";
import { useIntradayStore } from "@/stores/intradayStore";
import { useUiStore } from "@/stores/uiStore";

const KEY = "tradefastly-levels-seen";
const LOOK_MS = 3000;
const NEWS_SHOWN = 3;
const NEWS_MS = 10 * 60_000; // older than this, it is shown but makes no sound

function readSeen(): string[] {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(saved) ? saved.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

/** A level of an Assisted strategy, or the stop or target of one option: one click does it, without a second question. */
function Question({ title, text, real, button, act, leave }: { title: string; text: string; real: boolean; button: string; act: () => Promise<string | null>; leave: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const load = useIntradayStore((s) => s.load);
  const run = async (work: () => Promise<string | null | void>) => {
    setBusy(true);
    setProblem(null);
    try {
      setProblem((await work()) ?? null);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      await load();
      setBusy(false);
    }
  };
  return (
    <li className="space-y-2">
      <div className="flex items-start gap-2">
        <BellRing className="mt-0.5 h-5 w-5 shrink-0 text-amber-300" aria-hidden />
        <p className="min-w-0 break-words text-sm font-semibold text-slate-100">
          {title}
          <span className={`ml-1.5 text-[11px] font-bold ${real ? "text-rose-300" : "text-slate-400"}`}>{real ? "Real money" : "Paper"}</span>
          <span className="block text-xs font-normal text-slate-200">{text}</span>
        </p>
      </div>
      <div className="flex gap-6">
        <button type="button" disabled={busy} onClick={() => void run(act)} className={`${BUTTON} min-h-11 flex-1 bg-rose-600 text-sm hover:bg-rose-500`}>
          {busy ? "Working…" : button}
        </button>
        <button type="button" disabled={busy} onClick={() => void run(leave)} className={`${QUIET_BUTTON} min-h-11`}>
          {button === "Exit now" ? "Keep it" : "Not now"}
        </button>
      </div>
      <Problem text={problem} />
    </li>
  );
}

const asking = (data: IntradayState | null): { levels: IntradayLevel[]; trades: IntradayTrade[] } => ({
  levels: data?.levels.filter((l) => l.status === "ASKING") ?? [],
  trades: data?.trades.filter((t) => t.alert?.state === "ASKING" && isOpenTrade(t)) ?? [],
});

/** Says on every page, with a sound, that a level was reached. Stays until the person has answered or seen it. */
export function LevelAlarm() {
  const ready = useBackendStore((s) => s.phase === "ready");
  const data = useIntradayStore((s) => s.data);
  const levels = data?.levels;
  const load = useIntradayStore((s) => s.load);
  const onIntraday = useUiStore((s) => s.navMode === "intraday");
  const [seen, setSeen] = useState<string[] | null>(null);
  useEffect(() => setSeen(readSeen()), []);

  const known = levels !== undefined;
  const ask = useMemo(() => asking(data), [data]);
  const questions = ask.levels.length + ask.trades.length;
  const waiting =
    questions > 0 ||
    (levels?.some(isWaiting) ?? false) ||
    (data?.trades.some((t) => isOpenTrade(t) && (t.stop_price != null || t.target_price != null || t.trail_by != null)) ?? false);
  // The Intraday page asks by itself while it is in front.
  useEffect(() => {
    if (!ready) return;
    if (!known) void load();
    if (!waiting) return;
    const timer = setInterval(() => (document.hidden || !onIntraday) && void load(), LOOK_MS);
    return () => clearInterval(timer);
  }, [ready, known, waiting, onIntraday, load]);

  const news = useMemo(() => (seen && levels ? reachedLevels(levels, new Set(seen)) : []), [levels, seen]);
  const recent = (at: string | null | undefined) => at && Date.now() - Date.parse(at) < NEWS_MS;
  const loud = [
    ...[...ask.levels, ...news].filter((l) => recent(l.acted_at)).map((l) => l.id),
    ...ask.trades.filter((t) => recent(t.alert!.at)).map((t) => `${t.id}${t.alert!.at}`),
  ].join("|");
  useEffect(() => {
    if (!loud) return;
    beep();
    let left = 5;
    const timer = setInterval(() => (left-- > 0 ? beep() : clearInterval(timer)), 5000);
    return () => clearInterval(timer);
  }, [loud]);

  if (news.length === 0 && questions === 0) return null;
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
    <div role="alertdialog" aria-label="Level reached" className="pointer-events-auto rounded-xl border-2 border-amber-400 bg-[#111827] p-3 shadow-2xl">
      <ul className="max-h-[50dvh] space-y-3 overflow-y-auto">
        {ask.levels.map((l) => (
          <Question
            key={l.id}
            title={data?.runs.find((r) => r.id === l.run_id)?.name ?? buttonName(l.button)}
            text={l.message ?? ""}
            real={l.trading_mode === "DHAN_LIVE"}
            button={l.kind === "ENTRY" ? `Press ${l.button} now` : "Exit now"}
            act={async () => (await actOnIntradayLevel(l.id)).problem ?? null}
            leave={async () => void (await dismissIntradayLevel(l.id))}
          />
        ))}
        {ask.trades.map((t) => (
          <Question
            key={t.id}
            title={t.name}
            text={t.alert!.text}
            real={t.trading_mode === "DHAN_LIVE"}
            button="Exit now"
            act={async () => {
              await closeIntradayTrade(t.id);
              return null;
            }}
            leave={async () => void (await keepIntradayTrade(t.id))}
          />
        ))}
        {news.slice(0, NEWS_SHOWN).map((l) => {
          const Icon = l.status === "FAILED" ? AlertTriangle : l.status === "DONE" ? CheckCircle2 : BellRing;
          return (
            <li key={l.id} className="flex items-start gap-2">
              <Icon className={`mt-0.5 h-5 w-5 shrink-0 ${l.status === "FAILED" ? "text-rose-400" : l.status === "DONE" ? "text-emerald-400" : "text-amber-300"}`} aria-hidden />
              <p className="text-sm font-semibold text-slate-100">
                {data?.runs.find((r) => r.id === l.run_id)?.name ?? buttonName(l.button)}
                <span className="ml-1.5 text-[11px] font-bold text-slate-400">{l.trading_mode === "DHAN_LIVE" ? "Real money" : "Paper"}</span>
                <span className="block text-xs font-normal text-slate-200">{l.message}</span>
              </p>
            </li>
          );
        })}
      </ul>
      {news.length > NEWS_SHOWN && <p className="mt-2 text-xs text-slate-400">and {news.length - NEWS_SHOWN} more from today</p>}
      {news.length > 0 && (
        <button type="button" onClick={done} className={`${BUTTON} mt-3 w-full bg-amber-600 hover:bg-amber-500`}>
          OK
        </button>
      )}
    </div>
  );
}
