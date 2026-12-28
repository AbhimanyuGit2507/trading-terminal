"use client";

import { BookOpen, CheckCircle2, Circle, FlaskConical, History, Timer, LineChart, Loader2, Repeat } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { CARD, money, QUIET_BUTTON } from "@/components/ui/panel";
import {
  getAlertSettings,
  getAvailableSimulatorDates,
  getNseHistoryStatus,
  getRules,
  listStrategyRules,
} from "@/lib/api/client";
import type { AlertSettings, AvailableDatesResponse, DisciplineState, EodHistoryStatus, StrategyRule } from "@/lib/api/types";
import { formatDay, formatIstShort } from "@/lib/format";
import { goTo } from "@/lib/navigation";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { type NavMode, useUiStore } from "@/stores/uiStore";
import { OpenNow } from "./OpenNow";

const REFRESH_MS = 30_000;

interface Loaded {
  dates: AvailableDatesResponse;
  nse: EodHistoryStatus;
  rules: DisciplineState;
  alerts: AlertSettings;
  strategies: StrategyRule[];
}

const PLACES: Array<{ page: NavMode; icon: ReactNode; title: string; text: string }> = [
  { page: "intraday", icon: <Timer className="h-4 w-4" />, title: "Quick intraday trade", text: "Press UP, DOWN or SIDEWAYS. The trade closes by itself at the time you set." },
  { page: "builder", icon: <LineChart className="h-4 w-4" />, title: "Trade", text: "Pick options, see the payoff, then place the order on paper or with Dhan." },
  { page: "simulator", icon: <History className="h-4 w-4" />, title: "Practise on a past day", text: "Go back to any stored day and trade it minute by minute." },
  { page: "backtest", icon: <FlaskConical className="h-4 w-4" />, title: "Test a strategy", text: "See how fixed rules would have done over months of past prices." },
  { page: "automation", icon: <Repeat className="h-4 w-4" />, title: "Paper trade by rules", text: "Let tested strategies run by themselves on live prices, without real orders." },
  { page: "journal", icon: <BookOpen className="h-4 w-4" />, title: "Learn from my trades", text: "Results by day, costly habits, and limits that protect you from them." },
];

export function HomePanel() {
  const dhan = useMarketStore((s) => s.dhanStatus);
  const schedule = useMarketStore((s) => s.marketSchedule);
  const mode = useRiskStore((s) => s.executionMode);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const activeDrawer = useUiStore((s) => s.activeDrawer);
  const [data, setData] = useState<Partial<Loaded>>({});
  const [failed, setFailed] = useState<ReadonlyArray<keyof Loaded>>([]);

  // Each part loads on its own, so one that fails doesn't hide the others.
  useEffect(() => {
    if (activeDrawer !== null) return; // look again once a settings window closes
    let gone = false;
    const get = <K extends keyof Loaded>(key: K, load: () => Promise<Loaded[K]>) =>
      load().then(
        (value) => {
          if (gone) return;
          setData((d) => ({ ...d, [key]: value }));
          setFailed((f) => f.filter((k) => k !== key));
        },
        () => {
          if (!gone) setFailed((f) => (f.includes(key) ? f : [...f, key]));
        }
      );
    const loadAll = () => {
      void get("dates", () => getAvailableSimulatorDates("NIFTY"));
      void get("nse", getNseHistoryStatus);
      void get("rules", getRules);
      void get("alerts", getAlertSettings);
      void get("strategies", listStrategyRules);
    };
    loadAll();
    const timer = setInterval(() => !document.hidden && loadAll(), REFRESH_MS);
    return () => {
      gone = true;
      clearInterval(timer);
    };
  }, [activeDrawer]);

  const { dates, nse, rules, alerts, strategies } = data;
  const steps: Array<{ done: boolean | null; title: string; text: string; action: string; go: () => void; failed?: boolean }> = [
    {
      done: dhan === null ? null : dhan.mode === "LIVE_DHAN",
      title: "Connect Dhan",
      text:
        dhan?.mode === "LIVE_DHAN"
          ? `Live prices are on${dhan.expires_at ? `, and the login lasts until ${formatIstShort(dhan.expires_at)}` : ""}. The server extends it by itself every morning and evening.`
          : (dhan?.message ?? "Needed for live prices, paper trading and orders."),
      action: "Dhan",
      go: () => setActiveDrawer("dhan"),
    },
    {
      done: dates ? dates.dates.length > 0 : null,
      failed: failed.includes("dates"),
      title: "Store past prices",
      text: dates?.max_date
        ? `${dates.dates.length} days of NIFTY by the minute, up to ${formatDay(dates.max_date)}.`
        : "The simulator and Backtest need them. Choose the dates once and download.",
      action: "Download",
      go: () => setActiveDrawer("ingest"),
    },
    {
      done: nse ? nse.days > 0 : null,
      failed: failed.includes("nse"),
      title: "Store daily NSE prices",
      text: nse?.days ? `${nse.days} days, up to ${formatDay(nse.last_day)}.` : "Free, about 15 minutes. Needed for the VIX and gap limits.",
      action: "Open",
      go: () => void goTo("automation"),
    },
    {
      done: rules ? rules.rules.enabled : null,
      failed: failed.includes("rules"),
      title: "Set your own limits",
      text: rules?.rules.enabled ? "Your trading limits are on." : "For example at most 5 trades a day, or stop after two losses.",
      action: "Set limits",
      go: () => void goTo("journal"),
    },
    {
      done: alerts ? alerts.people.length > 0 : null,
      failed: failed.includes("alerts"),
      title: "Get messages on your phone",
      text: alerts?.paused ? "Telegram alerts are paused." : alerts?.people.length ? "Telegram is connected." : "Fills, stops, problems and a daily summary, through Telegram.",
      action: "Alerts",
      go: () => setActiveDrawer("alerts"),
    },
  ];
  const left = steps.filter((s) => s.done === false).length;
  const active = (strategies ?? []).filter((s) => s.paper || s.open_legs.length > 0);

  return (
    <div className="mx-auto max-w-5xl space-y-3">
      <section className={`${CARD} flex flex-wrap items-center gap-x-6 gap-y-2`}>
        <h1 className="text-base font-bold text-slate-100">
          {schedule === null ? "Checking the market…" : schedule.is_market_open_now ? "The market is open" : "The market is closed"}
        </h1>
        <p className="text-xs text-slate-300">
          {mode === "DHAN_LIVE"
            ? "Orders are real: they go to your Dhan account."
            : mode === "DHAN_SANDBOX"
              ? "Orders go to Dhan's sandbox, not to your account."
              : "You are on paper: orders use pretend money."}
        </p>
      </section>

      <OpenNow />

      <section aria-label="What do you want to do?" className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {PLACES.map((p) => (
          <button key={p.page} type="button" onClick={() => void goTo(p.page)} className={`${CARD} flex flex-col items-start text-left hover:border-blue-500/60`}>
            <span className="flex items-center gap-2 text-sm font-bold text-slate-100">
              <span className="text-blue-400">{p.icon}</span>
              {p.title}
            </span>
            <span className="mt-1 block text-xs leading-relaxed text-slate-400">{p.text}</span>
          </button>
        ))}
      </section>

      <div className="grid items-start gap-3 lg:grid-cols-2">
        <section className={CARD}>
          <h2 className="text-sm font-bold text-slate-100">{left === 0 ? "Setup" : `Setup: ${left} left`}</h2>
          <ul className="mt-2 divide-y divide-slate-800">
            {steps.map((s) => (
              <li key={s.title} className="flex items-center gap-3 py-2.5">
                <span role="img" aria-label={s.done === null ? (s.failed ? "Unknown" : "Checking") : s.done ? "Done" : "To do"} className="shrink-0">
                  {s.done ? (
                    <CheckCircle2 className="h-5 w-5 text-emerald-400" />
                  ) : s.done === null && !s.failed ? (
                    <Loader2 className="h-5 w-5 animate-spin text-slate-500" />
                  ) : (
                    <Circle className="h-5 w-5 text-slate-500" />
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="text-xs font-bold text-slate-100">{s.title}</div>
                  <p className="text-[11px] leading-snug text-slate-400">{s.done === null && s.failed ? "Could not be checked just now." : s.text}</p>
                </div>
                <button type="button" onClick={s.go} className={QUIET_BUTTON}>
                  {s.action}
                </button>
              </li>
            ))}
          </ul>
        </section>

        <section className={CARD}>
          <h2 className="text-sm font-bold text-slate-100">Strategies on paper</h2>
          {strategies === undefined && (
            <p className="mt-2 text-xs text-slate-400">{failed.includes("strategies") ? "Could not be loaded just now." : "Loading…"}</p>
          )}
          {strategies !== undefined && active.length === 0 && (
            <p className="mt-2 text-xs leading-relaxed text-slate-300">
              None yet. Test a strategy, then start it on paper from its result. What each one is doing shows up here.
            </p>
          )}
          <ul className="mt-1 divide-y divide-slate-800">
            {active.map((s) => (
              <li key={s.id} className="flex items-baseline justify-between gap-3 py-2 text-xs">
                <div className="min-w-0">
                  <div className="truncate font-bold text-slate-100">{s.name}</div>
                  <div className="text-[11px] text-slate-400">{s.today}</div>
                </div>
                <div className="shrink-0 text-right">
                  {s.open_pnl != null && <div>Open {money(s.open_pnl)}</div>}
                  <div className="text-[11px] text-slate-400">All so far {money(s.net_pnl)}</div>
                </div>
              </li>
            ))}
          </ul>
          {strategies !== undefined && (
            <button type="button" onClick={() => void goTo(active.length ? "automation" : "backtest")} className={`${QUIET_BUTTON} mt-2`}>
              {active.length ? "See details" : "Test a strategy"}
            </button>
          )}
        </section>
      </div>
    </div>
  );
}
