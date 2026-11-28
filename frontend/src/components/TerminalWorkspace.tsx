"use client";

import { PanelLeftOpen } from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import { BacktestPanel } from "@/components/backtest/BacktestPanel";
import { StrategyBuilderPanel } from "@/components/builder/StrategyBuilderPanel";
import { ChartsPanel } from "@/components/charts/ChartsPanel";
import { DhanConnectModal } from "@/components/modals/DhanConnectModal";
import { IngestHistoryModal } from "@/components/modals/IngestHistoryModal";
import { LiveConfirmModal } from "@/components/modals/LiveConfirmModal";
import { OrdersDrawer } from "@/components/modals/OrdersDrawer";
import { PartialExitDialog } from "@/components/modals/PartialExitDialog";
import { SafetyGuardModals } from "@/components/modals/SafetyGuardModals";
import { StrategiesDrawer } from "@/components/modals/StrategiesDrawer";
import { ToastViewport } from "@/components/modals/ToastViewport";
import { OptionChainFullPanel } from "@/components/option-chain/OptionChainFullPanel";
import { OptionChainTable } from "@/components/option-chain/OptionChainTable";
import { PayoffPanel } from "@/components/payoff/PayoffPanel";
import { SimulatorBar } from "@/components/simulator/SimulatorBar";
import { MarketContextStrip } from "@/components/topbar/MarketContextStrip";
import { TopBar } from "@/components/topbar/TopBar";
import { getDhanStatus, getInstruments } from "@/lib/api/client";
import { MarketStreamClient } from "@/lib/api/wsClient";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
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
  const navMode = useUiStore((s) => s.navMode);
  const optionChainHidden = useUiStore((s) => s.optionChainHidden);
  const setOptionChainHidden = useUiStore((s) => s.setOptionChainHidden);

  const wsRef = useRef<MarketStreamClient | null>(null);

  const activeLegContractsKey = useMemo(
    () =>
      legs
        .filter((l) => l.status === "OPEN")
        .map((l) => l.contract_id)
        .sort()
        .join("|"),
    [legs]
  );

  // Enforce Dark Mode + initial backend bootstrap
  useEffect(() => {
    applyThemeToDocument();
    let mounted = true;
    const risk = useRiskStore.getState();

    void risk.loadRiskState();
    void risk.loadEgressIp();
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

    void loadChain("NIFTY")
      .then((snap) => {
        if (mounted && snap.spot > 0) {
          useStrategyStore.getState().resetWhatIf(snap.spot, snap.as_of);
        }
      })
      .catch(() => undefined);

    return () => {
      mounted = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Poll Dhan status & Risk state periodically when live or connected
  useEffect(() => {
    const timer = setInterval(() => {
      void getDhanStatus()
        .then((st) => setDhanStatus(st))
        .catch(() => undefined);
      void useRiskStore.getState().loadRiskState();
    }, 30_000);
    return () => clearInterval(timer);
  }, [setDhanStatus]);

  // Coalesced WebSocket stream (only outside Simulator historical replay)
  useEffect(() => {
    if (simMode === "simulator") {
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
  }, [simMode, applyTickFrame, setWsStatus]);

  // Update active WS subscriptions on symbol/expiry/leg change
  useEffect(() => {
    if (simMode === "simulator" || !wsRef.current) return;
    const contracts = activeLegContractsKey
      ? activeLegContractsKey.split("|")
      : [];
    wsRef.current.subscribe(symbol, selectedChainExpiry || null, contracts);
  }, [simMode, symbol, selectedChainExpiry, activeLegContractsKey]);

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
    <div className="min-h-screen bg-[#0b0f17] text-slate-100">
      <TopBar />
      <SimulatorBar />
      <MarketContextStrip />

      <main className="mx-auto max-w-[1680px] space-y-3 p-3">
        {error && (
          <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-xs text-rose-200">
            Backend connection error: {error}
          </div>
        )}

        {navMode === "backtest" && <BacktestPanel />}

        {navMode === "option_chain" && <OptionChainFullPanel />}

        {navMode === "charts" && <ChartsPanel />}

        {(navMode === "builder" || navMode === "simulator") && (
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
            {!optionChainHidden && (
              <div className="lg:col-span-5">
                <OptionChainTable />
              </div>
            )}

            <div
              className={`space-y-3 ${
                optionChainHidden ? "lg:col-span-12" : "lg:col-span-7"
              }`}
            >
              {optionChainHidden && (
                <div className="flex justify-start">
                  <button
                    type="button"
                    onClick={() => setOptionChainHidden(false)}
                    className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:border-blue-500/50 hover:text-white"
                  >
                    <PanelLeftOpen className="h-3.5 w-3.5 text-blue-400" />
                    Show Option Chain
                  </button>
                </div>
              )}

              <StrategyBuilderPanel />
              <PayoffPanel />
            </div>
          </div>
        )}
      </main>

      {/* Dialogs & Drawers */}
      <PartialExitDialog />
      <StrategiesDrawer />
      <OrdersDrawer />
      <DhanConnectModal />
      <IngestHistoryModal />
      <LiveConfirmModal />
      <SafetyGuardModals />
      <ToastViewport />
    </div>
  );
}
