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
  Menu,
  OctagonAlert,
  Radio,
  Sliders,
} from "lucide-react";
import { PageHelpButton } from "@/components/topbar/PageHelpButton";
import { StockPicker } from "@/components/stocks/StockPicker";
import type { ExecutionMode } from "@/lib/api/types";
import { copiesText, hasCopyProblem } from "@/lib/accounts";
import { formatDhanPill } from "@/lib/dhanStatus";
import { INDICES } from "@/lib/stocks";
import { switchIndex } from "@/lib/switchIndex";
import { getIstDateStr } from "@/lib/format";
import { goTo } from "@/lib/navigation";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { type ChartsSubTab, type NavMode, useUiStore } from "@/stores/uiStore";

const NAV_ITEMS: Array<{ key: NavMode; label: string }> = [
  { key: "home", label: "Home" },
  { key: "intraday", label: "Intraday" },
  { key: "builder", label: "Builder" },
  { key: "backtest", label: "Backtest" },
  { key: "simulator", label: "Simulator" },
  { key: "portfolio", label: "Portfolio" },
  { key: "option_chain", label: "Option Chain" },
  { key: "stocks", label: "Stocks" },
  { key: "charts", label: "Charts" },
  { key: "automation", label: "Automation" },
  { key: "journal", label: "Journal" },
  { key: "accounts", label: "Accounts" },
];

/** Pages that choose their own index or stock, or need none. */
const OWN_INDEX: NavMode[] = ["home", "intraday", "stocks", "backtest", "automation", "journal", "accounts"];

const TOOLS = [
  { drawer: "strategies", label: "Saved", hint: "Saved strategies", Icon: BookMarked, tone: "text-blue-400" },
  { drawer: "orders", label: "Orders", hint: "Orders", Icon: History, tone: "text-slate-400" },
  { drawer: "alerts", label: "Alerts", hint: "Alerts", Icon: Bell, tone: "text-amber-300" },
  { drawer: "admin", label: "Admin", hint: "Admin: Market Hours, Holidays & Daily Auto-Download", Icon: Sliders, tone: "text-teal-400" },
] as const;

export function TopBar() {
  const [chartsDropdownOpen, setChartsDropdownOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false); // all pages and tools, on small screens

  useEffect(() => {
    if (!chartsDropdownOpen && !menuOpen) return;
    const onDismiss = () => {
      setChartsDropdownOpen(false);
      setMenuOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onDismiss();
    };
    // The click that opens a menu arrives here too, right after it opened.
    const onClick = (e: MouseEvent) => {
      if (!(e.target instanceof Element && e.target.closest("[data-opens-menu]"))) onDismiss();
    };
    window.addEventListener("click", onClick);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", onClick);
      window.removeEventListener("keydown", onKey);
    };
  }, [chartsDropdownOpen, menuOpen]);

  const symbol = useMarketStore((s) => s.symbol);
  const wsStatus = useMarketStore((s) => s.wsStatus);
  const feedStatus = useMarketStore((s) => s.feedStatus);
  const dhanStatus = useMarketStore((s) => s.dhanStatus);
  const marketSchedule = useMarketStore((s) => s.marketSchedule);

  const simMode = useSimulatorStore((s) => s.mode);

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

  const handleNavClick = async (nextNav: NavMode) => {
    setChartsDropdownOpen((o) => nextNav === "charts" && navMode === "charts" && !o); // the first click shows the page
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
            ? "Could not switch to Paper. Try again."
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

  const pageLabel = NAV_ITEMS.find((item) => item.key === navMode)?.label ?? "Pages";
  const pill = formatDhanPill(feedStatus, dhanStatus, simMode === "simulator" ? "connected" : wsStatus); // a replay needs no stream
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
      <div className="mx-auto max-w-[1720px] px-3 pb-1.5 pt-0.5 sm:px-4">
        {/* Row 1: brand and pages. The right end stays free for the clock. */}
        <div className="relative flex h-9 items-center gap-2 pr-[72px]">
          <div className="flex shrink-0 items-center gap-2">
            <div className="flex h-7 w-7 items-center justify-center rounded-md border border-teal-500/40 bg-teal-500/15 text-teal-400">
              <Activity className="h-4 w-4" />
            </div>
            <span className="text-sm font-bold tracking-tight text-white lg:hidden xl:inline">TradeFastly</span>
          </div>

          {/* Small screens: one button for everything */}
          <button
            type="button"
            data-opens-menu
            aria-haspopup="true"
            aria-expanded={menuOpen}
            aria-label={`Menu, now on ${pageLabel}`}
            onClick={() => setMenuOpen((o) => !o)}
            className="inline-flex min-w-0 items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 lg:hidden"
          >
            <Menu className="h-4 w-4 shrink-0 text-teal-400" />
            <span className="truncate">{pageLabel}</span>
            <ChevronDown className="h-3 w-3 shrink-0 opacity-80" />
          </button>
          {menuOpen && (
            <div className="pop-enter absolute inset-x-0 top-full z-40 rounded-lg border border-slate-700 bg-[#111827] p-1.5 shadow-2xl lg:hidden">
              <nav aria-label="All pages" className="grid grid-cols-3 gap-1">
                {NAV_ITEMS.map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    aria-current={navMode === item.key ? "page" : undefined}
                    onClick={() => void goTo(item.key)}
                    className={`rounded-md px-2 py-2.5 text-left text-xs font-semibold ${
                      navMode === item.key ? "bg-teal-600 text-white" : "text-slate-200 hover:bg-slate-800"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </nav>
              <div className="mt-1.5 grid grid-cols-4 gap-1 border-t border-slate-700 pt-1.5">
                {TOOLS.map(({ drawer, label, Icon, tone }) => (
                  <button
                    key={drawer}
                    type="button"
                    onClick={() => setActiveDrawer(drawer)}
                    className="flex flex-col items-center gap-1 rounded-md py-2 text-xs font-medium text-slate-200 hover:bg-slate-800"
                  >
                    <Icon className={`h-4 w-4 ${tone}`} />
                    {label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Primary Platform Modes */}
          <nav
            aria-label="Primary Platform Modes"
            className="hidden items-center rounded-lg border border-slate-800 bg-slate-900/90 p-0.5 lg:flex xl:gap-1"
          >
            {NAV_ITEMS.map((item) => {
              const active = navMode === item.key;
              if (item.key === "charts") {
                return (
                  <div key={item.key} className="relative">
                    <button
                      type="button"
                      data-opens-menu
                      aria-haspopup="true"
                      aria-expanded={chartsDropdownOpen}
                      onClick={() => void handleNavClick("charts")}
                      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md px-2 py-1 text-xs font-semibold transition-colors xl:px-2.5 ${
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
                  className={`whitespace-nowrap rounded-md px-2 py-1 text-xs font-semibold transition-colors xl:px-2.5 ${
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
        </div>

        {/* Row 2: what is traded and how on the left, tools and connection on the right */}
        <div className="mt-1 flex flex-wrap items-center gap-2">
          {/* Index or stock, only on pages that follow it */}
          {!OWN_INDEX.includes(navMode) && (
            <div className="flex items-center gap-0.5 rounded-lg border border-slate-800 bg-slate-900 p-0.5">
              {INDICES.map((sym) => {
                const active = sym === symbol;
                return (
                  <button
                    key={sym}
                    type="button"
                    onClick={() => void switchIndex(sym)}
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
              <StockPicker symbol={symbol} onPick={(next) => void switchIndex(next)} />
            </div>
          )}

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

          <div className="ml-auto flex items-center gap-1.5">
          {TOOLS.map(({ drawer, label, hint, Icon, tone }) => (
            <button
              key={drawer}
              type="button"
              aria-label={label}
              title={hint}
              onClick={() => setActiveDrawer(drawer)}
              className="hidden items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs font-medium leading-none text-slate-200 hover:bg-slate-800 lg:inline-flex"
            >
              <Icon className={`h-3.5 w-3.5 ${tone}`} />
              <span className="hidden min-[1340px]:inline">{label}</span>
            </button>
          ))}

          <PageHelpButton key={navMode} page={navMode} name={pageLabel} />

          {marketSchedule && marketSchedule.freeze_off_market_hours && !marketSchedule.is_market_open_now && marketSchedule.market_status_reason !== "WEEKEND" && (
            <span
              title={`Feed frozen (${marketSchedule.market_status_reason}) · Open ${marketSchedule.market_open_ist}–${marketSchedule.market_close_ist} IST`}
              className="rounded-full border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-amber-300"
            >
              {marketSchedule.market_status_reason === "HOLIDAY" ? "HOLIDAY" : "OFF HRS"}
            </span>
          )}

          <button
            type="button"
            onClick={() => setActiveDrawer("dhan")}
            title={pill.title}
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors ${pillToneClass}`}
          >
            <Radio className="h-3 w-3 shrink-0" />
            <span className="whitespace-nowrap">{pill.label}</span>
          </button>
          </div>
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
