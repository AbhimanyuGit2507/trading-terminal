"use client";

import { PanelLeftOpen } from "lucide-react";
import { type CSSProperties, type PointerEvent as ReactPointerEvent, useCallback, useEffect, useMemo, useRef } from "react";
import { AccountsPanel } from "@/components/accounts/AccountsPanel";
import { AutomationPanel } from "@/components/automation/AutomationPanel";
import { BacktestPanel } from "@/components/backtest/BacktestPanel";
import { StrategyBuilderPanel } from "@/components/builder/StrategyBuilderPanel";
import { ChartsPanel } from "@/components/charts/ChartsPanel";
import { HomePanel } from "@/components/home/HomePanel";
import { IntradayPanel } from "@/components/intraday/IntradayPanel";
import { JournalPanel } from "@/components/journal/JournalPanel";
import { AdminMarketModal } from "@/components/modals/AdminMarketModal";
import { LevelAlarm } from "@/components/intraday/LevelAlarm";
import { AlertsModal } from "@/components/modals/AlertsModal";
import { DhanConnectModal } from "@/components/modals/DhanConnectModal";
import { IngestHistoryModal } from "@/components/modals/IngestHistoryModal";
import { LiveConfirmModal } from "@/components/modals/LiveConfirmModal";
import { OrdersPanel } from "@/components/orders/OrdersPanel";
import { PartialExitDialog } from "@/components/modals/PartialExitDialog";
import { SafetyGuardModals } from "@/components/modals/SafetyGuardModals";
import { StrategiesPanel } from "@/components/strategies/StrategiesPanel";
import { TerminalAuthGate } from "@/components/modals/TerminalAuthGate";
import { ToastViewport } from "@/components/modals/ToastViewport";
import { OptionChainFullPanel } from "@/components/option-chain/OptionChainFullPanel";
import { OptionChainTable } from "@/components/option-chain/OptionChainTable";
import { PayoffPanel } from "@/components/payoff/PayoffPanel";
import { PortfolioPanel } from "@/components/portfolio/PortfolioPanel";
import { SimulatorBar } from "@/components/simulator/SimulatorBar";
import { StockNotice } from "@/components/stocks/StockNotice";
import { StocksPanel } from "@/components/stocks/StocksPanel";
import { MarketContextStrip } from "@/components/topbar/MarketContextStrip";
import { PriceStatus } from "@/components/topbar/PriceStatus";
import { TopBar } from "@/components/topbar/TopBar";
import { getDhanStatus, getInstruments } from "@/lib/api/client";
import { installGlobalUiErrorHooks } from "@/lib/devLogger";
import { MarketStreamClient } from "@/lib/api/wsClient";
import { restWhenUnused } from "@/lib/rest";
import { restorePage } from "@/lib/navigation";
import { keepWorkspacesSaved, restoreWorkspaces } from "@/lib/workspaceStorage";
import { useBackendStore } from "@/stores/backendStore";
import { useAccountsStore } from "@/stores/accountsStore";
import { useIntradayStore } from "@/stores/intradayStore";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useStocksStore } from "@/stores/stocksStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { applyThemeToDocument, useUiStore } from "@/stores/uiStore";

export function TerminalWorkspace() {
  const symbol = useMarketStore((s) => s.symbol);
  const selectedChainExpiry = useMarketStore((s) => s.selectedChainExpiry);
  const error = useMarketStore((s) => s.error);
  const setInstruments = useMarketStore((s) => s.setInstruments);
  const setWsStatus = useMarketStore((s) => s.setWsStatus);
  const setDhanStatus = useMarketStore((s) => s.setDhanStatus);
  const applyTickFrame = useMarketStore((s) => s.applyTickFrame);
  const loadChain = useMarketStore((s) => s.loadChain);

  const legs = useStrategyStore((s) => s.legs);
  const simMode = useSimulatorStore((s) => s.mode);
  const isPlaying = useSimulatorStore((s) => s.isPlaying);
  const playbackSpeed = useSimulatorStore((s) => s.playbackSpeed);
  const autoStepSize = useSimulatorStore((s) => s.autoStepSize);
  const endOfData = useSimulatorStore((s) => s.endOfData);
  const navMode = useUiStore((s) => s.navMode);
  const optionChainHidden = useUiStore((s) => s.optionChainHidden);
  const setOptionChainHidden = useUiStore((s) => s.setOptionChainHidden);
  const leftWidthPct = useUiStore((s) => s.leftWidthPct);
  const builderHeightPct = useUiStore((s) => s.builderHeightPct);
  const setLeftWidthPct = useUiStore((s) => s.setLeftWidthPct);
  const setBuilderHeightPct = useUiStore((s) => s.setBuilderHeightPct);

  const backendPhase = useBackendStore((s) => s.phase);
  const ensureBackendAwakeAndAuthed = useBackendStore(
    (s) => s.ensureBackendAwakeAndAuthed
  );
  const startKeepAlive = useBackendStore((s) => s.startKeepAlive);
  const markLocked = useBackendStore((s) => s.markLocked);

  const wsRef = useRef<MarketStreamClient | null>(null);
  const splitContainerRef = useRef<HTMLDivElement | null>(null);
  const rightColumnRef = useRef<HTMLDivElement | null>(null);

  const handleHorizontalSplitStart = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      const container = splitContainerRef.current;
      if (!container) return;
      document.body.style.userSelect = "none";
      document.body.style.cursor = "col-resize";

      const onMove = (ev: PointerEvent) => {
        const rect = container.getBoundingClientRect();
        if (rect.width <= 0) return;
        const pct = ((ev.clientX - rect.left) / rect.width) * 100;
        setLeftWidthPct(pct);
      };

      const onUp = () => {
        document.body.style.userSelect = "";
        document.body.style.cursor = "";
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [setLeftWidthPct]
  );

  const handleVerticalSplitStart = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      const col = rightColumnRef.current;
      if (!col) return;
      document.body.style.userSelect = "none";
      document.body.style.cursor = "row-resize";

      const onMove = (ev: PointerEvent) => {
        const rect = col.getBoundingClientRect();
        if (rect.height <= 0) return;
        const pct = ((ev.clientY - rect.top) / rect.height) * 100;
        setBuilderHeightPct(pct);
      };

      const onUp = () => {
        document.body.style.userSelect = "";
        document.body.style.cursor = "";
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [setBuilderHeightPct]
  );

  const intradayChosen = useIntradayStore((s) => (navMode === "intraday" ? s.chosen : ""));
  const activeLegContractsKey = useMemo(() => {
    const wanted = new Set(legs.filter((l) => l.status === "OPEN").map((l) => l.contract_id));
    for (const id of intradayChosen.split("|")) if (id) wanted.add(id);
    return [...wanted].sort().join("|");
  }, [legs, intradayChosen]);

  // Enforce Dark Mode + backend wake-up / single-user auth check
  useEffect(() => {
    (window as { tfStarted?: boolean }).tfStarted = true; // layout.tsx offers a reload without this
    applyThemeToDocument();
    restorePage();
    useStocksStore.getState().restore();
    void ensureBackendAwakeAndAuthed();
    const stopResting = restWhenUnused();

    const onAuthReq = () => markLocked();
    window.addEventListener("tradefastly-auth-required", onAuthReq);
    return () => {
      stopResting();
      window.removeEventListener("tradefastly-auth-required", onAuthReq);
    };
  }, [ensureBackendAwakeAndAuthed, markLocked]);

  // Bootstrap stores & maintain Render free-tier keep-alive while tab is open
  useEffect(() => {
    if (backendPhase !== "ready") return;
    let mounted = true;
    installGlobalUiErrorHooks();
    const risk = useRiskStore.getState();

    void risk.loadRiskState();
    void useAccountsStore.getState().load();
    void useMarketStore.getState().loadMarketSchedule();
    void getDhanStatus()
      .then((st) => {
        if (mounted) setDhanStatus(st);
      })
      .catch(() => undefined);

    void getInstruments()
      .then((specs) => {
        if (mounted) setInstruments(specs);
      })
      .catch(() => undefined);

    const restoredSymbol = restoreWorkspaces();
    void loadChain(restoredSymbol ?? "NIFTY")
      .then((snap) => {
        const cids = useStrategyStore.getState().legs.map((l) => l.contract_id);
        void useMarketStore.getState().refreshActiveLegQuotes(cids);
        if (mounted && snap.spot > 0) {
          useStrategyStore.getState().resetWhatIf(snap.spot, snap.as_of);
        }
      })
      .catch(() => undefined);

    const stopKeepAlive = startKeepAlive();

    return () => {
      mounted = false;
      stopKeepAlive();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [backendPhase]);

  // Poll Dhan status & Risk state periodically when live or connected (skip background tabs, simulator, and frozen off-hours)
  useEffect(() => {
    if (backendPhase !== "ready" || simMode === "simulator") return;
    const timer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      const sched = useMarketStore.getState().marketSchedule;
      if (sched?.freeze_off_market_hours && !sched.is_market_open_now) return;
      void getDhanStatus()
        .then((st) => setDhanStatus(st))
        .catch(() => undefined);
    }, 30_000);
    return () => clearInterval(timer);
  }, [backendPhase, simMode, setDhanStatus]);

  // Keep both workspaces across a refresh, watch stops and limits, and follow unfinished orders.
  // This runs whatever tab is open, so protection never depends on what is on screen.
  useEffect(() => {
    if (backendPhase !== "ready") return;
    const guard = () => {
      const sim = useSimulatorStore.getState();
      const strategy = useStrategyStore.getState();
      // Mid-jump the prices and the legs can belong to two different moments.
      if (sim.isStepping || sim.mode !== strategy.workspaceMode) return;
      strategy.evaluateGuards();
    };
    const stops = [
      keepWorkspacesSaved(),
      useMarketStore.subscribe((s) => s.activeLegQuotes, guard),
      useSimulatorStore.subscribe(guard),
      useStrategyStore.subscribe((s) => s.legs, guard),
      useStrategyStore.subscribe((s) => s.dailyMaxLossLimit, guard),
      useStrategyStore.subscribe((s) => s.profitTarget, guard),
    ];
    const timer = setInterval(() => {
      void useStrategyStore.getState().syncPendingOrders();
    }, 3_000);
    return () => {
      stops.forEach((stop) => stop());
      clearInterval(timer);
    };
  }, [backendPhase]);

  // The market opens and closes while the page stays open.
  useEffect(() => {
    if (backendPhase !== "ready") return;
    const look = () => !document.hidden && void useMarketStore.getState().loadMarketSchedule();
    const timer = setInterval(look, 60_000);
    document.addEventListener("visibilitychange", look);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", look);
    };
  }, [backendPhase]);

  // Without a first answer there is no expiry to choose, so nothing on screen could ask again.
  useEffect(() => {
    if (backendPhase !== "ready" || simMode === "simulator" || !error || selectedChainExpiry) return;
    const timer = setTimeout(() => void loadChain(symbol).catch(() => undefined), 10_000);
    return () => clearTimeout(timer);
  }, [backendPhase, simMode, error, selectedChainExpiry, symbol, loadChain]);

  // The kill switch and loss protection matter in every mode and at every hour.
  useEffect(() => {
    if (backendPhase !== "ready") return;
    const timer = setInterval(() => void useRiskStore.getState().loadRiskState(), 30_000);
    return () => clearInterval(timer);
  }, [backendPhase]);

  // Simulator AutoPlay playback loop
  useEffect(() => {
    if (simMode !== "simulator" || !isPlaying || endOfData) return;
    const intervalMs = Math.max(250, Math.round(1200 / playbackSpeed));
    const timer = window.setInterval(() => {
      void useSimulatorStore.getState().stepTime(autoStepSize);
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [simMode, isPlaying, playbackSpeed, autoStepSize, endOfData]);

  // Coalesced WebSocket stream (only outside Simulator historical replay and after ready)
  useEffect(() => {
    if (backendPhase !== "ready" || simMode === "simulator") {
      if (wsRef.current) {
        wsRef.current.disconnect();
        wsRef.current = null;
      }
      setWsStatus("disconnected");
      return;
    }

    const client = new MarketStreamClient({
      onFrame: (frame) => applyTickFrame(frame),
      onStatusChange: (status) => setWsStatus(status),
      flushIntervalMs: 100,
    });
    wsRef.current = client;
    client.connect();

    return () => {
      client.disconnect();
      wsRef.current = null;
    };
  }, [backendPhase, simMode, applyTickFrame, setWsStatus]);

  // Update active WS subscriptions on symbol/expiry/leg change
  useEffect(() => {
    if (simMode === "simulator" || !wsRef.current) return;
    const contracts = activeLegContractsKey
      ? activeLegContractsKey.split("|")
      : [];
    wsRef.current.subscribe(symbol, selectedChainExpiry || null, contracts);
  }, [backendPhase, simMode, symbol, selectedChainExpiry, activeLegContractsKey]);

  // Zero-overhead Simulator keyboard shortcuts (Space = Play/Pause, Arrows = ±5m)
  useEffect(() => {
    if (simMode !== "simulator") return;
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "SELECT" ||
          target.tagName === "TEXTAREA" ||
          target.isContentEditable)
      ) {
        return;
      }
      const sim = useSimulatorStore.getState();
      if (e.code === "Space") {
        if (target?.closest("button, a, summary, [role='button']")) return; // Space presses that instead
        e.preventDefault();
        sim.togglePlay();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        void sim.stepTime("-5m");
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        void sim.stepTime("+5m");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [simMode]);

  return (
    <div className="terminal-scroll flex h-dvh flex-col overflow-y-auto overflow-x-hidden bg-[#0b0f17] text-slate-100 lg:overflow-hidden">
      <div className="shrink-0">
        <TopBar />
        <SimulatorBar />
        <MarketContextStrip />
        <PriceStatus />
        <StockNotice />
      </div>

      <main className="flex shrink-0 flex-col lg:min-h-0 lg:flex-1 lg:overflow-hidden">
        {error && (
          <div className="shrink-0 border-b border-rose-500/40 bg-rose-950/40 px-3 py-1 text-[11px] text-rose-200">
            Prices could not be loaded: {error}{" "}
            <button
              type="button"
              onClick={() =>
                simMode === "simulator"
                  ? void useSimulatorStore.getState().jumpToDateTime(useSimulatorStore.getState().simDatetimeIso)
                  : void loadChain(symbol, selectedChainExpiry || undefined).catch(() => undefined)
              }
              className="ml-2 rounded border border-rose-400/50 px-2 py-0.5 font-semibold hover:bg-rose-900/60"
            >
              Try again
            </button>
          </div>
        )}

        {navMode === "home" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            {backendPhase === "ready" && <HomePanel />}
          </div>
        )}

        {navMode === "intraday" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            {backendPhase === "ready" && <IntradayPanel />}
          </div>
        )}

        {navMode === "strategies" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            {backendPhase === "ready" && <StrategiesPanel />}
          </div>
        )}

        {navMode === "orders" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            {backendPhase === "ready" && <OrdersPanel />}
          </div>
        )}

        {navMode === "stocks" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            {backendPhase === "ready" && <StocksPanel />}
          </div>
        )}

        {navMode === "backtest" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            <BacktestPanel />
          </div>
        )}

        {navMode === "automation" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            <AutomationPanel />
          </div>
        )}

        {navMode === "journal" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            <JournalPanel />
          </div>
        )}

        {navMode === "accounts" && (
          <div className="terminal-scroll p-2 lg:min-h-0 lg:flex-1 lg:overflow-auto">
            {backendPhase === "ready" && <AccountsPanel />}
          </div>
        )}

        {navMode === "option_chain" && (
          <div className="lg:min-h-0 lg:flex-1 lg:overflow-hidden">
            <OptionChainFullPanel />
          </div>
        )}

        {navMode === "charts" && (
          <div className="h-[88dvh] overflow-hidden lg:h-auto lg:min-h-0 lg:flex-1">
            <ChartsPanel />
          </div>
        )}

        {navMode === "portfolio" && (
          <div className="h-[88dvh] overflow-hidden lg:h-auto lg:min-h-0 lg:flex-1">
            <PortfolioPanel />
          </div>
        )}

        {(navMode === "builder" || navMode === "simulator") && (
          <div
            ref={splitContainerRef}
            style={{ "--pane-left-w": `${leftWidthPct}%` } as CSSProperties}
            className="flex flex-col lg:min-h-0 lg:flex-1 lg:flex-row lg:overflow-hidden"
          >
            {!optionChainHidden && (
              <>
                <div className="split-left-pane shrink-0 overflow-hidden border-b border-slate-800 lg:border-b-0">
                  <OptionChainTable />
                </div>
                <div
                  role="separator"
                  aria-orientation="vertical"
                  aria-label="Resize option chain width"
                  title="Drag to resize Option Chain width (double-click to reset)"
                  onPointerDown={handleHorizontalSplitStart}
                  onDoubleClick={() => setLeftWidthPct(43)}
                  className="hidden h-full w-1 shrink-0 cursor-col-resize touch-none bg-slate-800 transition-colors hover:bg-teal-500/80 active:bg-teal-400 lg:block"
                />
              </>
            )}

            <div
              ref={rightColumnRef}
              style={{ "--pane-builder-h": `${builderHeightPct}%` } as CSSProperties}
              className="flex min-w-0 flex-col lg:min-h-0 lg:flex-1 lg:overflow-hidden"
            >
              {optionChainHidden && (
                <div className="flex shrink-0 items-center border-b border-slate-800 bg-[#0e1523] px-2 py-1">
                  <button
                    type="button"
                    onClick={() => setOptionChainHidden(false)}
                    className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-medium text-slate-200 hover:border-blue-500/50 hover:text-white"
                  >
                    <PanelLeftOpen className="h-3 w-3 text-blue-400" />
                    Show Option Chain
                  </button>
                </div>
              )}

              <div className="split-builder-pane shrink-0 overflow-hidden">
                <StrategyBuilderPanel />
              </div>

              <div
                role="separator"
                aria-orientation="horizontal"
                aria-label="Resize strategy builder height"
                title="Drag to resize Strategy Builder vs Payoff height (double-click to reset)"
                onPointerDown={handleVerticalSplitStart}
                onDoubleClick={() => setBuilderHeightPct(38)}
                className="hidden h-1 w-full shrink-0 cursor-row-resize touch-none bg-slate-800 transition-colors hover:bg-teal-500/80 active:bg-teal-400 lg:block"
              />

              <div className="h-[36rem] overflow-hidden lg:h-auto lg:min-h-0 lg:flex-1">
                <PayoffPanel />
              </div>
            </div>
          </div>
        )}
      </main>

      {/* Dialogs & Drawers */}
      <PartialExitDialog />
      <DhanConnectModal />
      <AdminMarketModal />
      <AlertsModal />
      <IngestHistoryModal />
      <LiveConfirmModal />
      <SafetyGuardModals />
      <ToastViewport />
      <LevelAlarm />
      <TerminalAuthGate />
    </div>
  );
}
