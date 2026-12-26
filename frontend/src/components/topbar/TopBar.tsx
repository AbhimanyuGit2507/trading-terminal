"use client";

import { useEffect, useState } from "react";
import {
  Activity,
  BarChart3,
  Bell,
  BookMarked,
  ChevronDown,
  History,
  LockOpen,
  OctagonAlert,
  Radio,
  Sliders,
} from "lucide-react";
import type { ExecutionMode, IndexSymbol } from "@/lib/api/types";
import { copiesText, hasCopyProblem } from "@/lib/accounts";
import { formatDhanPill } from "@/lib/dhanStatus";
import { getIstDateStr } from "@/lib/format";
import { goTo } from "@/lib/navigation";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { type ChartsSubTab, type NavMode, useUiStore } from "@/stores/uiStore";

const SYMBOLS: IndexSymbol[] = ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"];

const NAV_ITEMS: Array<{ key: NavMode; label: string; badge?: string }> = [
  { key: "home", label: "Home" },
  { key: "intraday", label: "Intraday" },
  { key: "builder", label: "Builder" },
  { key: "backtest", label: "Backtest" },
  { key: "simulator", label: "Simulator" },
  { key: "portfolio", label: "Portfolio" },
  { key: "option_chain", label: "Option Chain" },
  { key: "charts", label: "Charts" },
  { key: "automation", label: "Automation" },
  { key: "journal", label: "Journal" },
  { key: "accounts", label: "Accounts" },
];

/** Pages that choose their own index, or need none. */
const OWN_INDEX: NavMode[] = ["home", "intraday", "backtest", "automation", "journal", "accounts"];

export function TopBar() {
  const [chartsDropdownOpen, setChartsDropdownOpen] = useState(false);

  useEffect(() => {
    if (!chartsDropdownOpen) return;
    const onDismiss = () => setChartsDropdownOpen(false);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setChartsDropdownOpen(false);
    };
    window.addEventListener("click", onDismiss);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", onDismiss);
      window.removeEventListener("keydown", onKey);
    };
  }, [chartsDropdownOpen]);

  const symbol = useMarketStore((s) => s.symbol);
  const wsStatus = useMarketStore((s) => s.wsStatus);
  const feedStatus = useMarketStore((s) => s.feedStatus);
  const dhanStatus = useMarketStore((s) => s.dhanStatus);
  const marketSchedule = useMarketStore((s) => s.marketSchedule);
  const loadChain = useMarketStore((s) => s.loadChain);

  const simMode = useSimulatorStore((s) => s.mode);
  const simDatetimeIso = useSimulatorStore((s) => s.simDatetimeIso);
  const loadAvailableDates = useSimulatorStore((s) => s.loadAvailableDates);
  const jumpToDateTime = useSimulatorStore((s) => s.jumpToDateTime);

  const resetWhatIf = useStrategyStore((s) => s.resetWhatIf);
  const setLastExecutionNotice = useStrategyStore((s) => s.setLastExecutionNotice);

  const navMode = useUiStore((s) => s.navMode);
  const chartsSubTab = useUiStore((s) => s.chartsSubTab);
  const setChartsSubTab = useUiStore((s) => s.setChartsSubTab);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const setLiveModeConfirmOpen = useUiStore((s) => s.setLiveModeConfirmOpen);
  const setKillUnlockModalOpen = useUiStore((s) => s.setKillUnlockModalOpen);

  const executionMode = useRiskStore((s) => s.executionMode);
  const riskState = useRiskStore((s) => s.riskState);
  const isKillArmed = useRiskStore((s) => s.isKillArmed);
  const isTriggeringKill = useRiskStore((s) => s.isTriggeringKill);
  const requestModeSwitch = useRiskStore((s) => s.requestModeSwitch);
  const armOrTriggerKillSwitch = useRiskStore((s) => s.armOrTriggerKillSwitch);

  const handleSymbolChange = async (nextSym: IndexSymbol) => {
    if (nextSym === symbol) return;
    if (navMode === "simulator" || simMode === "simulator") {
      // The old index's expiry means nothing for the new one.
      useMarketStore.setState({ symbol: nextSym, selectedChainExpiry: "" });
      const dates = await loadAvailableDates(nextSym);
      const sameMoment = dates.includes(getIstDateStr(simDatetimeIso)) ? simDatetimeIso : null;
      const target =
        sameMoment ??
        (dates.length > 0 ? `${dates[dates.length - 1]}T09:20:00+05:30` : simDatetimeIso);
      if (target) await jumpToDateTime(target);
      return;
    }
    try {
      const snap = await loadChain(nextSym, undefined, undefined);
      resetWhatIf(snap.spot, snap.as_of);
    } catch {
      // loadChain already shows the error above the workspace
    }
  };

  const handleNavClick = async (nextNav: NavMode) => {
    setChartsDropdownOpen((o) => nextNav === "charts" && !o);
    await goTo(nextNav);
  };

  const handlePickChartSubTab = async (sub: ChartsSubTab) => {
    setChartsSubTab(sub);
    setChartsDropdownOpen(false);
    await goTo("charts");
  };

  const handleExecModeClick = async (next: ExecutionMode) => {
    if (next !== "PAPER_LIVE" && !dhanStatus?.connected && !dhanStatus?.trading_ready) {
      setLastExecutionNotice(
        `Connect your DhanHQ Client ID & daily token first to switch to ${
          next === "DHAN_LIVE" ? "Live" : "Sandbox"
        } mode.`
      );
      setActiveDrawer("dhan");
      return;
    }
    if (next === "DHAN_LIVE") {
      setLiveModeConfirmOpen(true);
      return;
    }
    const res = await requestModeSwitch(next, false);
    if (!res.ok) {
      setLastExecutionNotice(
        res.error ??
          (next === "PAPER_LIVE"
            ? "Unable to switch backend execution mode to Paper."
            : "Connect DhanHQ token before switching to Sandbox."),
        "err"
      );
      if (next !== "PAPER_LIVE") {
        setActiveDrawer("dhan");
      }
    }
  };

  const handleKillSwitchClick = async () => {
    const res = await armOrTriggerKillSwitch("Kill switch pressed");
    if (res.triggered) {
      const t = res.triggered;
      // When something is still open, the risk store already shows the red warning.
      const others = t.accounts?.length ? ` Other accounts: ${copiesText(t.accounts)}` : "";
      const tone = hasCopyProblem(t.accounts) ? "err" : null;
      if (t.flat) {
        setLastExecutionNotice(
          `Kill switch done: all positions closed, ${t.cancelled_orders} order(s) cancelled. New orders are blocked.${others}`,
          tone ?? "ok"
        );
      } else if ((t.environments ?? []).length === 0) {
        setLastExecutionNotice(
          "Kill switch is on: new orders are blocked. This app has placed no live orders, so your Dhan account was not touched." + others,
          tone ?? "info"
        );
      } else if (tone) {
        setLastExecutionNotice(others.trim(), tone);
      }
      void useStrategyStore.getState().syncPendingOrders();
    } else if (res.error) {
      setLastExecutionNotice(
        `Kill switch failed: ${res.error}. Close your positions in the Dhan app now.`,
        "err"
      );
    }
  };

  const pill = formatDhanPill(feedStatus, dhanStatus, wsStatus);
  const pillToneClass =
    pill.tone === "emerald"
      ? "border-emerald-500/35 bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20"
      : pill.tone === "rose"
        ? "border-rose-500/40 bg-rose-500/15 text-rose-300 hover:bg-rose-500/25"
        : pill.tone === "amber"
          ? "border-amber-500/35 bg-amber-500/10 text-amber-400 hover:bg-amber-500/20"
          : "border-slate-700 bg-slate-800/90 text-slate-300 hover:bg-slate-700";

  return (
    <header className="sticky top-0 z-30 border-b border-slate-800 bg-[#0d131f]/95 backdrop-blur">
      <div className="mx-auto flex max-w-[1720px] flex-wrap items-center justify-between gap-2.5 px-4 py-2">
        {/* Brand + 5 StockMock Primary Modes + Index Switcher */}
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2 border-r border-slate-800 pr-3">
            <div className="flex h-7 w-7 items-center justify-center rounded-md border border-teal-500/40 bg-teal-500/15 text-teal-400">
              <Activity className="h-4 w-4" />
            </div>
            <div>
              <span className="text-sm font-bold tracking-tight text-white">TradeFastly</span>
              <span className="ml-1.5 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-teal-300">
                PRO F&amp;O
              </span>
            </div>
          </div>

          {/* Primary Platform Modes */}
          <nav
            aria-label="Primary Platform Modes"
            className="relative flex flex-wrap items-center gap-1 rounded-lg border border-slate-800 bg-slate-900/90 p-0.5"
          >
            {NAV_ITEMS.map((item) => {
              const active = navMode === item.key;
              if (item.key === "charts") {
                return (
                  <div key={item.key} className="relative">
                    <button
                      type="button"
                      onClick={() => void handleNavClick("charts")}
                      className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-semibold transition-colors ${
                        active
                          ? "bg-teal-600 text-white shadow-sm"
                          : "text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                      }`}
                    >
                      <BarChart3 className="h-3.5 w-3.5" />
                      <span>Charts</span>
                      <ChevronDown className="h-3 w-3 opacity-80" />
                    </button>
                    {chartsDropdownOpen && (
                      <div className="pop-enter absolute left-0 top-full z-40 mt-1 w-48 rounded-lg border border-slate-700 bg-[#111827] p-1 shadow-2xl">
                        {(
                          [
                            { key: "rolling_straddle", label: "Rolling Straddle Chart" },
                            { key: "oi_profile", label: "Open Interest & OI Chg" },
                            { key: "iv_skew", label: "IV Smile & Skew Curve" },
                          ] as const
                        ).map((opt) => (
                          <button
                            key={opt.key}
                            type="button"
                            onClick={() => void handlePickChartSubTab(opt.key)}
                            className={`block w-full rounded px-2.5 py-1.5 text-left text-xs ${
                              chartsSubTab === opt.key && navMode === "charts"
                                ? "bg-teal-600/20 font-semibold text-teal-300"
                                : "text-slate-300 hover:bg-slate-800"
                            }`}
                          >
                            {opt.label}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                );
              }
              return (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => void handleNavClick(item.key)}
                  className={`rounded-md px-2.5 py-1 text-xs font-semibold transition-colors ${
                    active
                      ? "bg-teal-600 text-white shadow-sm"
                      : "text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                  }`}
                >
                  {item.label}
                </button>
              );
            })}
          </nav>

          {/* Index selector, only on pages that follow it */}
          {!OWN_INDEX.includes(navMode) && (
            <div className="flex items-center gap-0.5 rounded-lg border border-slate-800 bg-slate-900 p-0.5">
              {SYMBOLS.map((sym) => {
                const active = sym === symbol;
                return (
                  <button
                    key={sym}
                    type="button"
                    onClick={() => void handleSymbolChange(sym)}
                    className={`rounded-md px-2 py-1 text-[11px] font-semibold transition-colors ${
                      active
                        ? "bg-blue-600 text-white shadow-sm"
                        : "text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                    }`}
                  >
                    {sym}
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Right: Execution Environment + Kill Switch + Saved + Orders + Dhan Token */}
        <div className="flex flex-wrap items-center gap-2">
          {navMode !== "simulator" && (navMode === "home" || navMode === "intraday" || !OWN_INDEX.includes(navMode)) && (
            <div
              className="flex items-center rounded-lg border border-slate-800 bg-slate-900 p-0.5"
              role="group"
              aria-label="Execution Environment"
            >
              {(
                [
                  { key: "PAPER_LIVE", label: "Paper", activeCls: "bg-blue-600 text-white" },
                  { key: "DHAN_SANDBOX", label: "Sandbox", activeCls: "bg-amber-600 text-white" },
                  { key: "DHAN_LIVE", label: "Live", activeCls: "bg-rose-600 text-white" },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => void handleExecModeClick(opt.key)}
                  className={`rounded-md px-2 py-1 text-[11px] font-semibold transition-colors ${
                    executionMode === opt.key
                      ? opt.activeCls
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          )}

          {(executionMode === "DHAN_SANDBOX" ||
            executionMode === "DHAN_LIVE" ||
            riskState?.daily_kill_switch_active) &&
            (riskState?.daily_kill_switch_active ? (
              <button
                type="button"
                onClick={() => setKillUnlockModalOpen(true)}
                className="inline-flex animate-pulse items-center gap-1 rounded-md border border-rose-500 bg-rose-700 px-2.5 py-1 text-[11px] font-bold text-white shadow-sm hover:bg-rose-600"
              >
                <LockOpen className="h-3.5 w-3.5" />
                <span>UNLOCK KILL SWITCH</span>
              </button>
            ) : (
              <button
                type="button"
                disabled={isTriggeringKill}
                onClick={() => void handleKillSwitchClick()}
                className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-[11px] font-bold transition-colors ${
                  isKillArmed
                    ? "animate-pulse border-rose-500 bg-rose-600 text-white"
                    : "border-rose-500/60 bg-rose-950/40 text-rose-300 hover:bg-rose-600 hover:text-white"
                }`}
              >
                <OctagonAlert className="h-3.5 w-3.5" />
                <span>
                  {isTriggeringKill
                    ? "EXITING…"
                    : isKillArmed
                      ? "Click to Exit All"
                      : "KILL SWITCH"}
                </span>
              </button>
            ))}

          <button
            type="button"
            onClick={() => setActiveDrawer("strategies")}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <BookMarked className="h-3.5 w-3.5 text-blue-400" />
            <span>Saved</span>
          </button>

          <button
            type="button"
            onClick={() => setActiveDrawer("orders")}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <History className="h-3.5 w-3.5 text-slate-400" />
            <span>Orders</span>
          </button>

          <button
            type="button"
            onClick={() => setActiveDrawer("alerts")}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <Bell className="h-3.5 w-3.5 text-amber-300" />
            <span>Alerts</span>
          </button>

          <button
            type="button"
            onClick={() => setActiveDrawer("admin")}
            title="Admin: Market Hours, Holidays & Daily Auto-Download"
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <Sliders className="h-3.5 w-3.5 text-teal-400" />
            <span>Admin</span>
          </button>

          {marketSchedule && marketSchedule.freeze_off_market_hours && !marketSchedule.is_market_open_now && (
            <span
              title={`Feed frozen (${marketSchedule.market_status_reason}) · Open ${marketSchedule.market_open_ist}–${marketSchedule.market_close_ist} IST`}
              className="rounded-full border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-300"
            >
              {marketSchedule.market_status_reason === "HOLIDAY"
                ? "HOLIDAY"
                : marketSchedule.market_status_reason === "WEEKEND"
                  ? "WEEKEND"
                  : "OFF HRS"}
            </span>
          )}

          <button
            type="button"
            onClick={() => setActiveDrawer("dhan")}
            title={pill.title}
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors ${pillToneClass}`}
          >
            <Radio className="h-3 w-3 shrink-0" />
            <span>{pill.label}</span>
          </button>
        </div>
      </div>

      {(riskState?.exit_incomplete || riskState?.breaker_error) && (
        <div
          role="alert"
          className="border-t border-rose-500 bg-rose-700 px-4 py-1.5 text-xs font-semibold text-white"
        >
          {riskState.exit_incomplete
            ? "The emergency exit has not finished. Some positions may still be open. The server keeps retrying; check the Dhan app now."
            : `Loss protection can't check your Dhan account right now: ${riskState.breaker_error}`}
        </div>
      )}
    </header>
  );
}
