"use client";

import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Copy,
  Eraser,
  FastForward,
  FolderOpen,
  Minus,
  MoreVertical,
  Play,
  Plus,
  RefreshCw,
  Save,
  ShieldAlert,
  Sparkles,
  Square,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createStrategy,
  deleteStrategy,
  executeOrders,
  getBatchQuotes,
  getOptionChain,
  listStrategies,
  updateStrategy,
} from "@/lib/api/client";
import type { OptionSide, StrategyLeg, StrategyResponse } from "@/lib/api/types";
import { formatInr, formatPnl, formatShortExpiry } from "@/lib/format";
import { normalizeEntryIv, quoteIvToDecimal } from "@/lib/quant";
import {
  buildPresetLegs,
  type PresetKey,
  STRATEGY_PRESETS,
} from "@/lib/presets";
import { useBackendStore } from "@/stores/backendStore";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { getEffectiveLegs, useStrategyStore } from "@/stores/strategyStore";
import { useUiStore } from "@/stores/uiStore";

interface LegContextMenuState {
  legId: string;
  x: number;
  y: number;
}

export function StrategyBuilderPanel() {
  const symbol = useMarketStore((s) => s.symbol);
  const exchange = useMarketStore((s) => s.exchange);
  const asOfIso = useMarketStore((s) => s.asOfIso);
  const spot = useMarketStore((s) => s.spot);
  const lotSize = useMarketStore((s) => s.lotSize);
  const expiries = useMarketStore((s) => s.expiries);
  const selectedChainExpiry = useMarketStore((s) => s.selectedChainExpiry);
  const activeLegQuotes = useMarketStore((s) => s.activeLegQuotes);
  const feedStatus = useMarketStore((s) => s.feedStatus);
  const getCurrentSnapshot = useMarketStore((s) => s.getCurrentSnapshot);

  const strategyId = useStrategyStore((s) => s.strategyId);
  const workspaceMode = useStrategyStore((s) => s.workspaceMode);
  const strategyName = useStrategyStore((s) => s.strategyName);
  const legs = useStrategyStore((s) => s.legs);
  const closedLegs = useStrategyStore((s) => s.closedLegs);
  const realizedPnl = useStrategyStore((s) => s.realizedPnl);
  const lotMultiplier = useStrategyStore((s) => s.lotMultiplier);
  const isExecuting = useStrategyStore((s) => s.isExecuting);
  const dailyMaxLossLimit = useStrategyStore((s) => s.dailyMaxLossLimit);
  const autoSquareOffOnMaxLoss = useStrategyStore(
    (s) => s.autoSquareOffOnMaxLoss
  );
  const maxLossTriggered = useStrategyStore((s) => s.maxLossTriggered);

  const savedOriginName = useStrategyStore((s) => s.savedOriginName);
  const setSavedOriginName = useStrategyStore((s) => s.setSavedOriginName);
  const setStrategyName = useStrategyStore((s) => s.setStrategyName);
  const setLotMultiplier = useStrategyStore((s) => s.setLotMultiplier);
  const setDailyMaxLossLimit = useStrategyStore((s) => s.setDailyMaxLossLimit);
  const setAutoSquareOffOnMaxLoss = useStrategyStore(
    (s) => s.setAutoSquareOffOnMaxLoss
  );
  const checkMaxLossCircuitBreaker = useStrategyStore(
    (s) => s.checkMaxLossCircuitBreaker
  );
  const addLeg = useStrategyStore((s) => s.addLeg);
  const replaceWithLegs = useStrategyStore((s) => s.replaceWithLegs);
  const toggleLegEnabled = useStrategyStore((s) => s.toggleLegEnabled);
  const flipLegSide = useStrategyStore((s) => s.flipLegSide);
  const updateLegLots = useStrategyStore((s) => s.updateLegLots);
  const updateLegRisk = useStrategyStore((s) => s.updateLegRisk);
  const removeLeg = useStrategyStore((s) => s.removeLeg);
  const squareOffAll = useStrategyStore((s) => s.squareOffAll);
  const clearStrategy = useStrategyStore((s) => s.clearStrategy);
  const loadSavedStrategy = useStrategyStore((s) => s.loadSavedStrategy);
  const setLastExecutionNotice = useStrategyStore(
    (s) => s.setLastExecutionNotice
  );

  const executionMode = useRiskStore((s) => s.executionMode);
  const riskState = useRiskStore((s) => s.riskState);

  const navMode = useUiStore((s) => s.navMode);
  const pnlUnit = useUiStore((s) => s.pnlUnit);
  const togglePnlUnit = useUiStore((s) => s.togglePnlUnit);
  const displayQtyMode = useUiStore((s) => s.displayQtyMode);
  const setDisplayQtyMode = useUiStore((s) => s.setDisplayQtyMode);
  const openPartialExitModal = useUiStore((s) => s.openPartialExitModal);
  const setLiveOrderTicketOpen = useUiStore((s) => s.setLiveOrderTicketOpen);
  const presetsOpen = useUiStore((s) => s.presetsOpen);
  const togglePresetsOpen = useUiStore((s) => s.togglePresetsOpen);

  const backendPhase = useBackendStore((s) => s.phase);

  const [isSaving, setIsSaving] = useState(false);
  const [isLoadingPreset, setIsLoadingPreset] = useState(false);
  const [savedStrategies, setSavedStrategies] = useState<StrategyResponse[]>([]);
  const [loadingSaved, setLoadingSaved] = useState(false);
  const [showClosed, setShowClosed] = useState(false);
  const [legMenu, setLegMenu] = useState<LegContextMenuState | null>(null);

  const fetchSavedStrategies = useCallback(async () => {
    if (backendPhase !== "ready") return;
    setLoadingSaved(true);
    try {
      const rows = await listStrategies();
      setSavedStrategies(rows);
    } catch {
      // ignore background fetch errors; user can retry via Refresh button
    } finally {
      setLoadingSaved(false);
    }
  }, [backendPhase]);

  useEffect(() => {
    if (backendPhase === "ready") {
      void fetchSavedStrategies();
    }
  }, [backendPhase, presetsOpen, fetchSavedStrategies]);

  const isSim = workspaceMode === "simulator" || navMode === "simulator";
  const isRealBrokerMode =
    !isSim && (executionMode === "DHAN_SANDBOX" || executionMode === "DHAN_LIVE");
  const tradingMode = isSim
    ? "SIMULATOR"
    : executionMode === "DHAN_LIVE"
      ? "DHAN_LIVE"
      : executionMode === "DHAN_SANDBOX"
        ? "DHAN_SANDBOX"
        : feedStatus === "LIVE_DHAN"
          ? "PAPER_LIVE"
          : "SIMULATOR";

  const effectiveLegs = useMemo(
    () => getEffectiveLegs(legs, lotMultiplier),
    [legs, lotMultiplier]
  );
  const openLegs = useMemo(
    () => effectiveLegs.filter((l) => l.status === "OPEN"),
    [effectiveLegs]
  );

  const totalUnrealizedPnl = useMemo(() => {
    let sum = 0;
    for (const leg of openLegs) {
      if (!leg.enabled) continue;
      const q = activeLegQuotes[leg.contract_id];
      const ltp = q?.ltp ?? leg.entry_price;
      const qty = leg.lots * leg.lot_size;
      sum +=
        leg.side === "BUY"
          ? (ltp - leg.entry_price) * qty
          : (leg.entry_price - ltp) * qty;
    }
    return Math.round(sum * 100) / 100;
  }, [openLegs, activeLegQuotes]);

  const netCombinedPnl = Math.round((totalUnrealizedPnl + realizedPnl) * 100) / 100;
  const primaryLotSize = openLegs[0]?.lot_size ?? (lotSize || 65);
  const totalOpenLots = openLegs
    .filter((l) => l.enabled)
    .reduce((acc, l) => acc + l.lots, 0);

  useEffect(() => {
    checkMaxLossCircuitBreaker(netCombinedPnl);
  }, [netCombinedPnl, checkMaxLossCircuitBreaker]);

  useEffect(() => {
    if (!legMenu) return;
    const dismiss = () => setLegMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setLegMenu(null);
    };
    window.addEventListener("click", dismiss);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", dismiss);
      window.removeEventListener("keydown", onKey);
    };
  }, [legMenu]);

  const handleApplyPreset = async (presetKey: PresetKey, label: string) => {
    const snap = getCurrentSnapshot();
    if (!snap || snap.rows.length === 0) {
      setLastExecutionNotice(
        "Connect DhanHQ or select a historical date before loading a preset."
      );
      return;
    }
    setIsLoadingPreset(true);
    try {
      let farSnap = null;
      if (presetKey === "calendar_spread" && expiries.length > 1) {
        const nextExp = expiries.find(
          (e) => e.expiry_date > selectedChainExpiry
        );
        if (nextExp) {
          farSnap = await getOptionChain(
            symbol,
            nextExp.expiry_date,
            asOfIso || undefined
          );
        }
      }
      const generated = buildPresetLegs(presetKey, snap, farSnap, 1);
      if (generated.length > 0) {
        replaceWithLegs(generated, `${symbol} ${label}`);
      }
    } finally {
      setIsLoadingPreset(false);
    }
  };

  const handleSaveStrategy = async () => {
    if (legs.length === 0 && closedLegs.length === 0) return;
    setIsSaving(true);
    try {
      const trimmedName = strategyName.trim() || `${symbol} Strategy`;
      const payload = {
        name: trimmedName,
        symbol,
        mode: (navMode === "simulator" ? "simulator" : "builder") as
          | "builder"
          | "simulator",
        legs,
        closed_legs: closedLegs,
        realized_pnl: realizedPnl,
        metadata: { saved_from: navMode, lot_multiplier: lotMultiplier },
      };
      const isUpdatingSame = Boolean(strategyId && trimmedName === savedOriginName);
      const saved = isUpdatingSame && strategyId
        ? await updateStrategy(strategyId, payload)
        : await createStrategy(payload);
      setSavedOriginName(saved.name);
      loadSavedStrategy(saved);
      setSavedStrategies((prev) => [saved, ...prev.filter((s) => s.id !== saved.id)]);
      setLastExecutionNotice(`Saved "${saved.name}" — load anytime from Presets`);
    } catch (err) {
      setLastExecutionNotice(
        err instanceof Error ? `Save failed: ${err.message}` : "Save failed"
      );
    } finally {
      setIsSaving(false);
    }
  };

  const handleLoadSavedPreset = (saved: StrategyResponse) => {
    setSavedOriginName(saved.name);
    loadSavedStrategy(saved);
  };

  const handleDeleteSavedPreset = async (id: string, name: string) => {
    try {
      await deleteStrategy(id);
      setSavedStrategies((prev) => prev.filter((s) => s.id !== id));
      if (strategyId === id) {
        setSavedOriginName("");
      }
      setLastExecutionNotice(`Deleted saved preset "${name}"`);
    } catch (err) {
      setLastExecutionNotice(
        err instanceof Error ? `Delete failed: ${err.message}` : "Delete failed"
      );
    }
  };

  const handlePlacePaperOrders = async () => {
    const active = openLegs.filter((l) => l.enabled);
    if (active.length === 0 || isExecuting) return;

    if (isRealBrokerMode) {
      setLiveOrderTicketOpen(true);
      return;
    }

    useStrategyStore.setState({ isExecuting: true });
    try {
      const risk = useRiskStore.getState();
      const res = await executeOrders({
        strategy_id: strategyId,
        trading_mode: tradingMode,
        action: "OPEN_LEGS",
        product_type: risk.productType,
        order_type: risk.orderType,
        slice_if_frozen: true,
        as_of: asOfIso || null,
        legs: active.map((l) => ({
          leg_id: l.leg_id,
          contract_id: l.contract_id,
          side: l.side,
          lots: l.lots,
          lot_size: l.lot_size,
          product_type: l.product_type ?? risk.productType,
          order_type: risk.orderType,
          limit_price:
            risk.orderType === "MARKET"
              ? null
              : String(activeLegQuotes[l.contract_id]?.ltp ?? l.entry_price),
          entry_price: String(l.entry_price),
          target_price: l.target_price != null ? String(l.target_price) : null,
          stop_loss_price: l.stop_loss_price != null ? String(l.stop_loss_price) : null,
          trailing_jump: l.trailing_jump != null ? String(l.trailing_jump) : null,
        })),
      });
      const rejected = res.fills.filter((f) => f.status === "REJECTED" || f.status === "CANCELLED");
      const accepted = res.fills.filter((f) => f.status !== "REJECTED" && f.status !== "CANCELLED");
      if (accepted.length > 0) {
        useStrategyStore
          .getState()
          .updateOpenLegEntriesFromFills(accepted, lotMultiplier, rejected.length > 0);
      }
      if (rejected.length > 0 && accepted.length === 0) {
        setLastExecutionNotice(
          `Order rejected: ${rejected[0]?.oms_error || rejected[0]?.status || "Rejected"}`
        );
      } else {
        const suffix = rejected.length > 0 ? ` (${rejected.length} rejected)` : "";
        setLastExecutionNotice(
          `Executed ${accepted.length || res.fills.length} slice fill(s)${suffix} [${res.trading_mode}]`
        );
      }
    } catch (err) {
      setLastExecutionNotice(
        err instanceof Error ? `Execution error: ${err.message}` : "Execution failed"
      );
    } finally {
      useStrategyStore.setState({ isExecuting: false });
    }
  };

  const handleDuplicateLeg = (leg: StrategyLeg) => {
    const baseLeg = legs.find((l) => l.leg_id === leg.leg_id);
    if (!baseLeg) return;
    addLeg({
      ...baseLeg,
      leg_id: crypto.randomUUID(),
    });
    setLastExecutionNotice(`Duplicated ${baseLeg.strike ?? "FUT"} ${baseLeg.option_type}`);
    setLegMenu(null);
  };

  const handleRolloverLeg = async (leg: StrategyLeg) => {
    const nextExpObj = expiries.find((e) => e.expiry_date > leg.expiry);
    if (!nextExpObj) {
      setLastExecutionNotice("No later expiry available to rollover.");
      setLegMenu(null);
      return;
    }
    const baseLeg = legs.find((l) => l.leg_id === leg.leg_id);
    if (!baseLeg) return;

    const newContractId =
      baseLeg.option_type === "FUT"
        ? `${baseLeg.exchange ?? exchange}:${baseLeg.symbol}:${nextExpObj.expiry_date}:FUT`
        : `${baseLeg.exchange ?? exchange}:${baseLeg.symbol}:${nextExpObj.expiry_date}:${baseLeg.strike}:${baseLeg.option_type}`;

    let nextPrice = baseLeg.entry_price;
    let nextIv = baseLeg.entry_iv;
    try {
      const quotes = await getBatchQuotes([newContractId], asOfIso || undefined);
      const q = quotes[newContractId];
      if (q) {
        nextPrice = q.ltp > 0 ? q.ltp : nextPrice;
        nextIv = quoteIvToDecimal(q.iv, normalizeEntryIv(nextIv, 0.14));
      }
    } catch {
      // fallback to existing premium if offline
    }

    removeLeg(baseLeg.leg_id);
    addLeg({
      ...baseLeg,
      leg_id: crypto.randomUUID(),
      expiry: nextExpObj.expiry_date,
      contract_id: newContractId,
      entry_price: nextPrice,
      entry_iv: nextIv,
    });
    setLastExecutionNotice(
      `Rolled ${baseLeg.strike ?? "FUT"} ${baseLeg.option_type} to ${formatShortExpiry(nextExpObj.expiry_date)} @ ₹${nextPrice.toFixed(1)}`
    );
    setLegMenu(null);
  };

  const legForMenu = legMenu
    ? openLegs.find((l) => l.leg_id === legMenu.legId) ?? null
    : null;

  return (
    <section className="flex h-full min-h-0 flex-col overflow-hidden bg-[#111827]">
      {/* 1. Compact Single-Line Toolbar */}
      <div className="terminal-scroll flex shrink-0 flex-nowrap items-center justify-between gap-1.5 overflow-x-auto whitespace-nowrap border-b border-slate-800 px-2 py-1.5">
        <div className="flex flex-nowrap items-center gap-1">
          <button
            type="button"
            onClick={togglePresetsOpen}
            aria-expanded={presetsOpen}
            title="Toggle Ready-Made & Saved Presets"
            className={`inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold transition-colors ${
              presetsOpen
                ? "border-blue-500/50 bg-blue-600/20 text-blue-200"
                : "border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-600 hover:text-white"
            }`}
          >
            <Sparkles className="h-2.5 w-2.5 text-amber-400" />
            <span>Presets</span>
            {savedStrategies.length > 0 && (
              <span className="rounded bg-blue-500/20 px-1 font-mono text-[9px] text-blue-300">
                {savedStrategies.length}
              </span>
            )}
            {presetsOpen ? (
              <ChevronDown className="h-2.5 w-2.5" />
            ) : (
              <ChevronRight className="h-2.5 w-2.5" />
            )}
          </button>

          <input
            type="text"
            aria-label="Strategy Name"
            value={strategyName}
            onChange={(e) => setStrategyName(e.target.value)}
            className="w-28 shrink-0 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-medium text-slate-100 transition-all focus:w-36 focus:border-blue-500 focus:outline-none"
          />

          <button
            type="button"
            onClick={() => void handleSaveStrategy()}
            disabled={isSaving || (legs.length === 0 && closedLegs.length === 0)}
            className="inline-flex shrink-0 items-center gap-1 rounded border border-blue-500/40 bg-blue-600/20 px-2 py-0.5 text-[11px] font-medium text-blue-200 hover:bg-blue-600/35 disabled:opacity-40"
          >
            <Save className="h-2.5 w-2.5" />
            {isSaving ? "Saving…" : "Save"}
          </button>

          {/* Lot Multiplier */}
          <div
            className="flex shrink-0 items-center gap-0.5 rounded border border-slate-700 bg-slate-900 px-1 py-0.5 text-[10px]"
            title="Scale all open leg lots proportionally"
          >
            <span className="px-0.5 text-[9px] font-semibold uppercase text-slate-400">
              Mult
            </span>
            {[1, 2, 3, 5, 10].map((factor) => (
              <button
                key={factor}
                type="button"
                onClick={() => setLotMultiplier(factor)}
                className={`rounded px-1 py-0.5 font-mono text-[10px] font-semibold leading-none transition-colors ${
                  lotMultiplier === factor
                    ? "bg-blue-600 text-white"
                    : "text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                }`}
              >
                {factor}x
              </button>
            ))}
            <div className="ml-0.5 flex items-center border-l border-slate-700 pl-0.5">
              <button
                type="button"
                aria-label="Decrease multiplier"
                onClick={() => setLotMultiplier(lotMultiplier - 1)}
                className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-white"
              >
                <Minus className="h-2.5 w-2.5" />
              </button>
              <input
                type="number"
                aria-label="Custom lot multiplier"
                min={1}
                max={100}
                value={lotMultiplier}
                onChange={(e) => setLotMultiplier(Number(e.target.value) || 1)}
                className="w-6 bg-transparent text-center font-mono text-[10px] font-semibold text-white focus:outline-none"
              />
              <button
                type="button"
                aria-label="Increase multiplier"
                onClick={() => setLotMultiplier(lotMultiplier + 1)}
                className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-white"
              >
                <Plus className="h-2.5 w-2.5" />
              </button>
            </div>
          </div>

          {/* Lots | Qty */}
          <div className="flex shrink-0 items-center rounded border border-slate-700 bg-slate-900 p-0.5 text-[10px] font-semibold">
            <button
              type="button"
              onClick={() => setDisplayQtyMode("lots")}
              className={`rounded px-1 py-0.5 leading-none ${
                displayQtyMode === "lots"
                  ? "bg-slate-700 text-white"
                  : "text-slate-400"
              }`}
            >
              Lots
            </button>
            <button
              type="button"
              onClick={() => setDisplayQtyMode("qty")}
              className={`rounded px-1 py-0.5 leading-none ${
                displayQtyMode === "qty"
                  ? "bg-slate-700 text-white"
                  : "text-slate-400"
              }`}
            >
              Qty
            </button>
          </div>

          {/* ₹ | Pts */}
          <button
            type="button"
            onClick={togglePnlUnit}
            className="shrink-0 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-200 hover:bg-slate-800"
          >
            {pnlUnit === "INR" ? "₹" : "Pts"}
          </button>

          {/* Daily Max Loss Alert */}
          <div
            className={`flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] ${
              maxLossTriggered
                ? "border-rose-500/60 bg-rose-950/40 text-rose-200"
                : "border-slate-700 bg-slate-900 text-slate-300"
            }`}
          >
            <ShieldAlert className="h-2.5 w-2.5 text-amber-400" />
            <label
              htmlFor="daily-max-loss-input"
              className="text-[9px] font-semibold uppercase text-slate-400"
            >
              MaxL₹
            </label>
            <input
              id="daily-max-loss-input"
              type="number"
              min={0}
              step={500}
              placeholder="Off"
              value={dailyMaxLossLimit ?? ""}
              onChange={(e) => {
                const val = Number(e.target.value);
                setDailyMaxLossLimit(val > 0 ? val : null);
              }}
              className="w-11 bg-transparent font-mono text-[10px] font-semibold text-white focus:outline-none"
            />
            <label
              className="inline-flex cursor-pointer items-center gap-0.5 border-l border-slate-700 pl-1 text-[9px] text-slate-300"
              title="Auto-square-off all legs on Max Loss breach"
            >
              <input
                type="checkbox"
                checked={autoSquareOffOnMaxLoss}
                onChange={(e) => setAutoSquareOffOnMaxLoss(e.target.checked)}
                className="accent-blue-500"
              />
              Auto
            </label>
          </div>
        </div>

        {/* Execution Buttons */}
        <div className="flex shrink-0 flex-nowrap items-center gap-1">
          {riskState?.daily_kill_switch_active ? (
            <span className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-950/60 px-2 py-0.5 text-[11px] font-bold text-rose-300">
              <AlertTriangle className="h-3 w-3" />
              Halted
            </span>
          ) : (
            <button
              type="button"
              onClick={() => void handlePlacePaperOrders()}
              disabled={isExecuting || openLegs.length === 0}
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-semibold text-white disabled:opacity-40 ${
                executionMode === "DHAN_LIVE"
                  ? "bg-rose-600 hover:bg-rose-500"
                  : executionMode === "DHAN_SANDBOX"
                  ? "bg-amber-600 hover:bg-amber-500"
                  : "bg-emerald-600 hover:bg-emerald-500"
              }`}
            >
              {isRealBrokerMode ? (
                <Zap className="h-2.5 w-2.5" />
              ) : (
                <Play className="h-2.5 w-2.5" />
              )}
              {executionMode === "DHAN_LIVE"
                ? "Place LIVE"
                : executionMode === "DHAN_SANDBOX"
                ? "Place SANDBOX"
                : "Execute"}
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              if (
                isRealBrokerMode &&
                executionMode === "DHAN_LIVE" &&
                typeof window !== "undefined" &&
                !window.confirm(
                  "REAL-MONEY SQUARE OFF: Close ALL active open positions on DhanHQ LIVE?"
                )
              ) {
                return;
              }
              void squareOffAll();
            }}
            disabled={isExecuting || openLegs.length === 0}
            title="Square Off All open legs"
            className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-200 hover:bg-amber-500/25 disabled:opacity-40"
          >
            <Square className="h-2.5 w-2.5" />
            Sq Off
          </button>
          <button
            type="button"
            onClick={clearStrategy}
            disabled={legs.length === 0 && closedLegs.length === 0}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[11px] font-medium text-slate-300 hover:bg-slate-800 disabled:opacity-40"
          >
            <Eraser className="h-2.5 w-2.5" />
            Clear
          </button>
        </div>
      </div>

      {/* 2. Collapsible Ready-Made & Saved Presets Bar */}
      {presetsOpen && (
        <div className="pop-enter shrink-0 space-y-1.5 border-b border-slate-800 bg-[#0e1523] px-2 py-1.5">
          <div className="flex flex-wrap items-center gap-1">
            <span className="mr-1 text-[9px] font-semibold uppercase tracking-wider text-slate-500">
              Presets:
            </span>
            {STRATEGY_PRESETS.map((preset) => (
              <button
                key={preset.key}
                type="button"
                disabled={isLoadingPreset || spot <= 0}
                onClick={() => void handleApplyPreset(preset.key, preset.label)}
                className="rounded border border-slate-700/80 bg-slate-900 px-2 py-0.5 text-[10px] font-medium text-slate-200 transition-colors hover:border-blue-500/50 hover:bg-blue-600/15 hover:text-blue-200 disabled:opacity-40"
              >
                {preset.label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-1 border-t border-slate-800/80 pt-1">
            <span className="mr-1 inline-flex items-center gap-1 text-[9px] font-semibold uppercase tracking-wider text-emerald-400">
              <FolderOpen className="h-2.5 w-2.5" />
              Saved:
            </span>
            {loadingSaved && savedStrategies.length === 0 ? (
              <span className="text-[10px] text-slate-500">Loading saved presets…</span>
            ) : savedStrategies.length === 0 ? (
              <span className="text-[10px] text-slate-500">
                No saved presets yet — enter a name and click Save.
              </span>
            ) : (
              savedStrategies.map((saved) => {
                const isActive = saved.id === strategyId;
                const openCount = saved.legs.filter((l) => l.status === "OPEN").length;
                return (
                  <div
                    key={saved.id}
                    className={`inline-flex items-center rounded border text-[10px] transition-colors ${
                      isActive
                        ? "border-emerald-500/60 bg-emerald-600/20 text-emerald-200"
                        : "border-slate-700/80 bg-slate-900 text-slate-200 hover:border-emerald-500/40 hover:bg-emerald-600/10"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => handleLoadSavedPreset(saved)}
                      title={`Load "${saved.name}" (${saved.symbol} · ${openCount} open leg(s))`}
                      className="inline-flex items-center gap-1 px-2 py-0.5 font-medium"
                    >
                      <span>{saved.name}</span>
                      <span className="rounded bg-slate-800 px-1 font-mono text-[9px] text-slate-400">
                        {saved.symbol} · {openCount}L
                      </span>
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleDeleteSavedPreset(saved.id, saved.name)}
                      title={`Delete "${saved.name}"`}
                      aria-label={`Delete ${saved.name}`}
                      className="border-l border-slate-700/60 px-1 py-0.5 text-slate-500 hover:text-rose-400"
                    >
                      <X className="h-2.5 w-2.5" />
                    </button>
                  </div>
                );
              })
            )}
            <button
              type="button"
              onClick={() => void fetchSavedStrategies()}
              disabled={loadingSaved}
              title="Refresh saved presets"
              className="ml-auto inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[10px] text-slate-400 hover:bg-slate-800 hover:text-slate-200 disabled:opacity-40"
            >
              <RefreshCw className={`h-2.5 w-2.5 ${loadingSaved ? "animate-spin" : ""}`} />
            </button>
          </div>
        </div>
      )}

      {/* 3. Open Positions Table */}
      <div className="terminal-scroll min-h-0 flex-1 overflow-auto">
        {openLegs.length === 0 ? (
          <div className="px-4 py-6 text-center text-xs text-slate-400">
            No active legs yet. Click <span className="font-semibold text-emerald-400">B</span> /{" "}
            <span className="font-semibold text-rose-400">S</span> on any strike in the
            Option Chain, click <span className="font-semibold text-slate-200">+ Add Futures</span>,
            or toggle{" "}
            <button
              type="button"
              onClick={togglePresetsOpen}
              className="font-semibold text-blue-400 hover:underline"
            >
              Presets
            </button>
            .
          </div>
        ) : (
          <table className="w-full border-collapse text-xs">
            <thead className="sticky top-0 z-10 bg-[#0e1523] text-[10px] uppercase tracking-wider text-slate-400">
              <tr className="border-b border-slate-800">
                <th className="w-7 px-2 py-1.5 text-center">On</th>
                <th className="w-10 px-1 py-1.5 text-center">B/S</th>
                <th className="px-2 py-1.5 text-left">Instrument</th>
                <th className="px-2 py-1.5 text-center">
                  {displayQtyMode === "lots" ? "Lots" : "Qty"}
                </th>
                <th className="px-2 py-1.5 text-right">Entry ₹</th>
                <th className="px-2 py-1.5 text-right">LTP ₹</th>
                <th className="px-2 py-1.5 text-center">Super SL / Tgt</th>
                <th className="px-2 py-1.5 text-right">MTM P&amp;L</th>
                <th className="px-2 py-1.5 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {openLegs.map((leg) => {
                const quote = activeLegQuotes[leg.contract_id];
                const ltp = quote?.ltp ?? leg.entry_price;
                const qty = leg.lots * leg.lot_size;
                const mtm =
                  leg.side === "BUY"
                    ? (ltp - leg.entry_price) * qty
                    : (leg.entry_price - ltp) * qty;
                const baseLots =
                  legs.find((l) => l.leg_id === leg.leg_id)?.lots ?? 1;

                return (
                  <tr
                    key={leg.leg_id}
                    onContextMenu={(e) => {
                      e.preventDefault();
                      setLegMenu({
                        legId: leg.leg_id,
                        x: Math.min(window.innerWidth - 220, Math.max(12, e.clientX)),
                        y: Math.min(window.innerHeight - 210, Math.max(12, e.clientY)),
                      });
                    }}
                    className={`transition-colors hover:bg-slate-800/40 ${
                      !leg.enabled ? "opacity-45" : ""
                    }`}
                  >
                    <td className="px-2 py-1.5 text-center">
                      <input
                        type="checkbox"
                        checked={leg.enabled}
                        onChange={() => toggleLegEnabled(leg.leg_id)}
                        className="accent-blue-500"
                      />
                    </td>
                    <td className="px-1 py-1.5 text-center">
                      <button
                        type="button"
                        onClick={() => flipLegSide(leg.leg_id)}
                        title="Click to flip Buy / Sell"
                        className={`h-5 w-5 rounded text-[10px] font-bold ${
                          leg.side === "BUY"
                            ? "border border-emerald-500/40 bg-emerald-500/20 text-emerald-300"
                            : "border border-rose-500/40 bg-rose-500/20 text-rose-300"
                        }`}
                      >
                        {leg.side === "BUY" ? "B" : "S"}
                      </button>
                    </td>
                    <td className="px-2 py-1.5">
                      <div className="font-mono font-semibold text-slate-100">
                        {leg.option_type === "FUT"
                          ? `${leg.symbol} FUT`
                          : `${leg.strike} ${leg.option_type}`}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {formatShortExpiry(leg.expiry)} ·{" "}
                        {(normalizeEntryIv(leg.entry_iv, 0.14) * 100).toFixed(1)}% IV
                      </div>
                    </td>
                    <td className="px-2 py-1.5 text-center">
                      <div className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1 py-0.5 font-mono text-[11px]">
                        <button
                          type="button"
                          onClick={() => updateLegLots(leg.leg_id, baseLots - 1)}
                          className="px-0.5 text-slate-400 hover:text-white"
                        >
                          -
                        </button>
                        <span className="min-w-[2.2rem] text-center font-semibold text-slate-100">
                          {displayQtyMode === "lots" ? leg.lots : qty}
                        </span>
                        <button
                          type="button"
                          onClick={() => updateLegLots(leg.leg_id, baseLots + 1)}
                          className="px-0.5 text-slate-400 hover:text-white"
                        >
                          +
                        </button>
                      </div>
                    </td>
                    <td className="px-2 py-1.5 text-right font-mono text-slate-300">
                      {leg.entry_price.toFixed(2)}
                    </td>
                    <td className="px-2 py-1.5 text-right font-mono font-semibold text-slate-100">
                      {ltp.toFixed(2)}
                    </td>
                    <td className="px-2 py-1.5 text-center">
                      <div className="inline-flex items-center gap-1">
                        <input
                          type="number"
                          min="0.05"
                          step="0.05"
                          placeholder="SL"
                          aria-label="Leg Stop Loss Price"
                          value={leg.stop_loss_price ?? ""}
                          onChange={(e) => {
                            const raw = e.target.value;
                            const num = Number(raw);
                            updateLegRisk(leg.leg_id, {
                              stop_loss_price:
                                raw !== "" && Number.isFinite(num) && num > 0 ? num : null,
                            });
                          }}
                          className="w-14 rounded border border-slate-700 bg-slate-900 px-1 py-0.5 text-center font-mono text-[10px] text-rose-300 placeholder:text-slate-600 focus:border-rose-500 focus:outline-none"
                        />
                        <input
                          type="number"
                          min="0.05"
                          step="0.05"
                          placeholder="Tgt"
                          aria-label="Leg Target Price"
                          value={leg.target_price ?? ""}
                          onChange={(e) => {
                            const raw = e.target.value;
                            const num = Number(raw);
                            updateLegRisk(leg.leg_id, {
                              target_price:
                                raw !== "" && Number.isFinite(num) && num > 0 ? num : null,
                            });
                          }}
                          className="w-14 rounded border border-slate-700 bg-slate-900 px-1 py-0.5 text-center font-mono text-[10px] text-emerald-300 placeholder:text-slate-600 focus:border-emerald-500 focus:outline-none"
                        />
                      </div>
                    </td>
                    <td
                      className={`px-2 py-1.5 text-right font-mono font-semibold ${
                        mtm > 0
                          ? "text-emerald-400"
                          : mtm < 0
                          ? "text-rose-400"
                          : "text-slate-300"
                      }`}
                    >
                      {formatPnl(mtm, pnlUnit, primaryLotSize, { signed: true })}
                    </td>
                    <td className="px-2 py-1.5 text-right">
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => openPartialExitModal(leg.leg_id)}
                          className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-200 hover:bg-amber-500/25"
                        >
                          Exit
                        </button>
                        <button
                          type="button"
                          aria-label="Leg actions menu"
                          onClick={(e) => {
                            e.stopPropagation();
                            const r = e.currentTarget.getBoundingClientRect();
                            setLegMenu({
                              legId: leg.leg_id,
                              x: Math.min(window.innerWidth - 220, Math.max(8, r.left - 140)),
                              y: Math.min(window.innerHeight - 165, Math.max(8, r.bottom + 4)),
                            });
                          }}
                          className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-white"
                        >
                          <MoreVertical className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {/* 4. StockMock Footer Summary Bar + Closed Realized Toggle */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 bg-[#0e1523] px-3 py-1.5 text-xs">
        <div className="flex flex-wrap items-center gap-4 text-[11px] text-slate-400">
          <span>
            Lot Size:{" "}
            <strong className="font-mono text-slate-200">
              {primaryLotSize}
            </strong>
          </span>
          <span>
            Active Lots:{" "}
            <strong className="font-mono text-slate-200">
              {totalOpenLots}
            </strong>
          </span>
          {closedLegs.length > 0 && (
            <button
              type="button"
              onClick={() => setShowClosed((v) => !v)}
              className="text-blue-400 hover:underline"
            >
              {showClosed ? "Hide" : "Show"} Closed ({closedLegs.length}) ·{" "}
              {formatInr(realizedPnl, 0)}
            </button>
          )}
        </div>

        <div className="flex items-center gap-3 font-mono text-xs">
          {realizedPnl !== 0 && (
            <span className="text-slate-400">
              Realized:{" "}
              <strong
                className={
                  realizedPnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }
              >
                {formatPnl(realizedPnl, pnlUnit, primaryLotSize, {
                  signed: true,
                })}
              </strong>
            </span>
          )}
          <span className="text-slate-400">
            Total MTM:{" "}
            <strong
              className={
                netCombinedPnl >= 0 ? "text-emerald-400" : "text-rose-400"
              }
            >
              {formatPnl(netCombinedPnl, pnlUnit, primaryLotSize, {
                signed: true,
              })}
            </strong>
          </span>
        </div>
      </div>

      {showClosed && closedLegs.length > 0 && (
        <div className="max-h-36 overflow-auto border-t border-slate-800 bg-[#0b0f17] px-3 py-2 text-[11px]">
          <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Closed / Settled Trades
          </div>
          <div className="space-y-1 font-mono">
            {closedLegs.map((c, idx) => (
              <div
                key={`${c.leg_id}-${idx}`}
                className="flex items-center justify-between text-slate-300"
              >
                <span>
                  {c.side} {c.strike ?? "FUT"} {c.option_type} (
                  {c.lots_closed} lots) · {c.entry_price.toFixed(1)} →{" "}
                  {c.exit_price.toFixed(1)}
                </span>
                <span
                  className={
                    c.realized_pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                  }
                >
                  {formatPnl(c.realized_pnl, pnlUnit, primaryLotSize, {
                    signed: true,
                  })}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Per-Leg Action / Right-Click Context Modal */}
      {legMenu && legForMenu && (
        <div
          className="pop-enter fixed z-50 w-52 rounded-lg border border-slate-700 bg-[#0f172a] p-1 text-xs text-slate-200 shadow-2xl"
          style={{ left: legMenu.x, top: legMenu.y }}
          onClick={(e) => e.stopPropagation()}
        >
          <div className="border-b border-slate-800 px-2 py-1 text-[10px] font-semibold text-slate-400">
            {legForMenu.strike ?? "FUT"} {legForMenu.option_type} ·{" "}
            {formatShortExpiry(legForMenu.expiry)}
          </div>
          <button
            type="button"
            onClick={() => handleDuplicateLeg(legForMenu)}
            className="mt-0.5 flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-slate-800"
          >
            <Copy className="h-3.5 w-3.5 text-blue-400" />
            Duplicate Leg (+{legForMenu.lots} lot)
          </button>
          <button
            type="button"
            onClick={() => {
              flipLegSide(legForMenu.leg_id);
              setLegMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-slate-800"
          >
            <RefreshCw className="h-3.5 w-3.5 text-amber-400" />
            Flip {legForMenu.side === "BUY" ? "BUY → SELL" : "SELL → BUY"}
          </button>
          <button
            type="button"
            onClick={() => void handleRolloverLeg(legForMenu)}
            className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-slate-800"
          >
            <FastForward className="h-3.5 w-3.5 text-emerald-400" />
            Rollover to Next Expiry
          </button>
          <button
            type="button"
            onClick={() => {
              openPartialExitModal(legForMenu.leg_id);
              setLegMenu(null);
            }}
            className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-slate-800"
          >
            <Square className="h-3.5 w-3.5 text-amber-300" />
            Partial Exit…
          </button>
          <button
            type="button"
            onClick={() => {
              removeLeg(legForMenu.leg_id);
              setLegMenu(null);
            }}
            className="mt-0.5 flex w-full items-center gap-2 rounded border-t border-slate-800 px-2 py-1.5 text-left text-rose-400 hover:bg-rose-950/40"
          >
            <Trash2 className="h-3.5 w-3.5" />
            Remove Leg
          </button>
        </div>
      )}
    </section>
  );
}
