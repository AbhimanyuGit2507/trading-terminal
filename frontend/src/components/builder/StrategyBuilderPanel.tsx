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
  getBatchQuotes,
  getOptionChain,
  listStrategies,
  updateStrategy,
} from "@/lib/api/client";
import type { StrategyLeg, StrategyResponse } from "@/lib/api/types";
import { accountSizes, copyingAccounts } from "@/lib/accounts";
import { formatInr, formatIstShort, formatPnl, formatShortExpiry } from "@/lib/format";
import { normalizeEntryIv, quoteIvToDecimal } from "@/lib/quant";
import {
  buildPresetLegs,
  type PresetKey,
  STRATEGY_PRESETS,
} from "@/lib/presets";
import { useBackendStore } from "@/stores/backendStore";
import { useAccountsStore } from "@/stores/accountsStore";
import { chosenAtmStrike } from "@/stores/atm";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { CommitNumberInput } from "@/components/ui/CommitNumberInput";
import {
  asPlan,
  dropWarning,
  bookPnl,
  guardsAreBlind,
  holdsDhanWork,
  isDhanMode,
  isPlan,
  isRealMoney,
  legLabel,
  legPnl,
  legsToSquareOff,
} from "@/lib/orders/book";
import { NO_PRICE, isPriced, noPriceText, showPrice } from "@/lib/prices";
import { getEffectiveLegs, paperModeFor, useStrategyStore } from "@/stores/strategyStore";
import { useUiStore } from "@/stores/uiStore";

interface LegContextMenuState {
  legId: string;
  x: number;
  y: number;
}

function LegStatus({ leg }: { leg: StrategyLeg }) {
  const [text, tone] = leg.pending_action
    ? [leg.pending_action === "EXIT" ? "Exiting…" : "Sending…", "text-amber-300"]
    : isRealMoney(leg.placed_mode)
      ? ["Live at Dhan", "font-semibold text-rose-300"]
      : isDhanMode(leg.placed_mode)
        ? ["Dhan sandbox", "text-amber-300"]
        : leg.placed_mode
          ? ["Paper trade", "text-emerald-400"]
          : ["Not placed", "text-slate-500"];
  return <div className={`text-[10px] ${tone}`}>{text}</div>;
}

function StrikeButton({
  direction,
  disabled,
  title,
  onClick,
}: {
  direction: 1 | -1;
  disabled: boolean;
  title: string;
  onClick: () => void;
}) {
  const Icon = direction > 0 ? Plus : Minus;
  return (
    <button
      type="button"
      aria-label={direction > 0 ? "One strike up" : "One strike down"}
      title={title}
      disabled={disabled}
      onClick={onClick}
      className="flex h-5 w-5 shrink-0 items-center justify-center rounded border border-slate-700 bg-slate-900 text-slate-300 hover:border-blue-500/60 hover:text-white disabled:opacity-30"
    >
      <Icon className="h-3 w-3" />
    </button>
  );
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
  const getCurrentSnapshot = useMarketStore((s) => s.getCurrentSnapshot);

  const strategyId = useStrategyStore((s) => s.strategyId);
  const workspaceMode = useStrategyStore((s) => s.workspaceMode);
  const feedStatus = useMarketStore((s) => s.feedStatus);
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
  const profitTarget = useStrategyStore((s) => s.profitTarget);
  const setProfitTarget = useStrategyStore((s) => s.setProfitTarget);
  const placePlans = useStrategyStore((s) => s.placePlans);
  const shiftLegStrike = useStrategyStore((s) => s.shiftLegStrike);
  const requotingLegId = useStrategyStore((s) => s.requotingLegId);
  const addLeg = useStrategyStore((s) => s.addLeg);
  const replaceWithLegs = useStrategyStore((s) => s.replaceWithLegs);
  const toggleLegEnabled = useStrategyStore((s) => s.toggleLegEnabled);
  const flipLegSide = useStrategyStore((s) => s.flipLegSide);
  const updateLegLots = useStrategyStore((s) => s.updateLegLots);
  const updateLegRisk = useStrategyStore((s) => s.updateLegRisk);
  const removeLeg = useStrategyStore((s) => s.removeLeg);
  const squareOffAll = useStrategyStore((s) => s.squareOffAll);
  const exitLegs = useStrategyStore((s) => s.exitLegs);
  const clearStrategy = useStrategyStore((s) => s.clearStrategy);
  const openSavedStrategy = useStrategyStore((s) => s.openSavedStrategy);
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
  const buttonMode = isSim ? "PAPER" : executionMode;
  const copyTo = copyingAccounts(
    useAccountsStore((s) => s.accounts),
    isDhanMode(executionMode) && !isSim ? executionMode : paperModeFor(isSim ? "simulator" : "builder", feedStatus)
  );

  const effectiveLegs = useMemo(
    () => getEffectiveLegs(legs, lotMultiplier),
    [legs, lotMultiplier]
  );
  const openLegs = useMemo(
    () => effectiveLegs.filter((l) => l.status === "OPEN"),
    [effectiveLegs]
  );

  const { total: netCombinedPnl, unpriced } = useMemo(
    () => bookPnl(openLegs, realizedPnl, activeLegQuotes),
    [openLegs, realizedPnl, activeLegQuotes]
  );
  const planCount = openLegs.filter((l) => isPlan(l) && l.enabled).length;
  const closable = legsToSquareOff(openLegs);
  const guardsBlind =
    (dailyMaxLossLimit !== null || profitTarget !== null) &&
    guardsAreBlind(openLegs, activeLegQuotes);
  const hasChain = useMarketStore((s) => s.spot > 0 && s.strikes.length > 0);
  const watchedHere =
    (openLegs.some((l) => l.placed_mode) && (dailyMaxLossLimit !== null || profitTarget !== null)) ||
    openLegs.some(
      (l) => l.placed_mode && !isDhanMode(l.placed_mode) && (l.stop_loss_price != null || l.target_price != null)
    );
  const primaryLotSize = openLegs[0]?.lot_size ?? (lotSize || 65);
  const totalOpenLots = openLegs
    .filter((l) => l.enabled || l.placed_mode)
    .reduce((acc, l) => acc + l.lots, 0);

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
        "There are no option prices right now, so a preset can't be built.",
        "err"
      );
      return;
    }
    // With real trades on screen a preset is added beside them, so nothing is lost.
    if (!holdsDhanWork(legs) && !confirmDrop(legs)) return;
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
      const generated = buildPresetLegs(presetKey, { ...snap, atm_strike: chosenAtmStrike() }, farSnap, 1);
      if (generated.length > 0) {
        replaceWithLegs(generated, `${symbol} ${label}`);
      } else {
        setLastExecutionNotice(
          `${label} can't be built: at least one of its strikes has no price right now.`,
          "err"
        );
      }
    } catch (err) {
      setLastExecutionNotice(
        `${label} failed: ${err instanceof Error ? err.message : "no prices"}`,
        "err"
      );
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
        symbol: legs[0]?.symbol ?? closedLegs[0]?.symbol ?? symbol,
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
      useStrategyStore.setState({ strategyId: saved.id, savedOriginName: saved.name });
      setSavedStrategies((prev) => [saved, ...prev.filter((s) => s.id !== saved.id)]);
      setLastExecutionNotice(`Saved "${saved.name}" — load anytime from Presets`, "ok");
    } catch (err) {
      setLastExecutionNotice(
        err instanceof Error ? `Save failed: ${err.message}` : "Save failed",
        "err"
      );
    } finally {
      setIsSaving(false);
    }
  };

  const handleLoadSavedPreset = async (saved: StrategyResponse) => {
    if (saved.id !== strategyId && !holdsDhanWork(legs) && !confirmDrop(legs)) return;
    if (await openSavedStrategy(saved.id)) setSavedOriginName(saved.name);
  };

  const handleDeleteSavedPreset = async (id: string, name: string) => {
    const saved = savedStrategies.find((s) => s.id === id);
    if (saved && holdsDhanWork(saved.legs)) {
      setLastExecutionNotice(`"${name}" holds a position at Dhan. Exit it before deleting.`, "err");
      return;
    }
    if (!window.confirm(`Delete the saved strategy "${name}"? This can't be undone.`)) return;
    try {
      await deleteStrategy(id);
      setSavedStrategies((prev) => prev.filter((s) => s.id !== id));
      if (strategyId === id) {
        setSavedOriginName("");
        useStrategyStore.setState({ strategyId: null });
      }
      setLastExecutionNotice(`Deleted saved preset "${name}"`);
    } catch (err) {
      setLastExecutionNotice(
        err instanceof Error ? `Delete failed: ${err.message}` : "Delete failed",
        "err"
      );
    }
  };

  const handlePlaceOrders = () => {
    if (isExecuting) return;
    if (isRealBrokerMode) {
      setLiveOrderTicketOpen(true);
      return;
    }
    void placePlans();
  };

  const confirmDrop = (dropped: StrategyLeg[]) => {
    const warning = dropWarning(dropped);
    return warning === null || window.confirm(warning);
  };

  const handleDuplicateLeg = (leg: StrategyLeg) => {
    const baseLeg = legs.find((l) => l.leg_id === leg.leg_id);
    if (!baseLeg) return;
    setLegMenu(null);
    const price = activeLegQuotes[baseLeg.contract_id]?.ltp;
    if (!isPriced(price)) {
      setLastExecutionNotice(`${noPriceText(legLabel(baseLeg))} It was not duplicated.`, "err");
      return;
    }
    addLeg({ ...asPlan(baseLeg), entry_price: price });
    setLastExecutionNotice(`Duplicated ${legLabel(baseLeg)}`);
  };

  const handleRolloverLeg = async (leg: StrategyLeg) => {
    // Index futures expire monthly only.
    const nextExpObj = expiries.find(
      (e) => e.expiry_date > leg.expiry && (leg.option_type !== "FUT" || e.is_monthly)
    );
    if (!nextExpObj) {
      setLastExecutionNotice("No later expiry available to rollover.");
      setLegMenu(null);
      return;
    }
    const baseLeg = legs.find((l) => l.leg_id === leg.leg_id);
    if (!baseLeg || baseLeg.pending_action) return;
    if (isDhanMode(baseLeg.placed_mode)) {
      setLastExecutionNotice(
        "This position is at Dhan. Exit it first, then add and place the next expiry.",
        "info"
      );
      setLegMenu(null);
      return;
    }

    const newContractId =
      baseLeg.option_type === "FUT"
        ? `${baseLeg.exchange ?? exchange}:${baseLeg.symbol}:${nextExpObj.expiry_date}:FUT`
        : `${baseLeg.exchange ?? exchange}:${baseLeg.symbol}:${nextExpObj.expiry_date}:${baseLeg.strike}:${baseLeg.option_type}`;

    setLegMenu(null);
    let nextPrice = 0;
    let nextIv = baseLeg.entry_iv;
    let nextForward = baseLeg.forward_at_base;
    try {
      const quotes = await getBatchQuotes([newContractId], isSim ? asOfIso : undefined);
      const q = quotes[newContractId];
      if (q) {
        nextPrice = q.ltp;
        nextIv = quoteIvToDecimal(q.iv, normalizeEntryIv(nextIv, 0.14));
        nextForward = q.forward_price;
      }
    } catch {
      // handled below: no price means no rollover
    }
    if (!(nextPrice > 0)) {
      setLastExecutionNotice("No price is available for the next expiry, so nothing was rolled.", "err");
      return;
    }

    if (baseLeg.placed_mode) {
      // An executed paper leg is really exited first, so its profit or loss is booked.
      const exit = await exitLegs([{ legId: baseLeg.leg_id }], { reason: "Rollover" });
      if (!exit.ok || exit.pending) return;
    } else {
      removeLeg(baseLeg.leg_id);
    }
    addLeg({
      ...asPlan(baseLeg),
      forward_at_base: nextForward,
      expiry: nextExpObj.expiry_date,
      contract_id: newContractId,
      entry_price: nextPrice,
      entry_iv: nextIv,
    });
    setLastExecutionNotice(
      `Rolled ${baseLeg.strike ?? "FUT"} ${baseLeg.option_type} to ${formatShortExpiry(nextExpObj.expiry_date)} @ ₹${nextPrice.toFixed(1)}`,
      "ok"
    );
  };

  const legForMenu = legMenu
    ? openLegs.find((l) => l.leg_id === legMenu.legId) ?? null
    : null;

  return (
    <section className="flex h-full min-h-0 flex-col overflow-hidden bg-[#111827]">
      {/* 1. Compact Single-Line Toolbar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-1.5 whitespace-nowrap border-b border-slate-800 px-2 py-1.5">
        <div className="flex flex-wrap items-center gap-1">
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
              <CommitNumberInput
                label="Custom lot multiplier"
                step={1}
                value={lotMultiplier}
                onCommit={(v) => setLotMultiplier(Math.min(100, v ?? lotMultiplier))}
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
            <CommitNumberInput
              id="daily-max-loss-input"
              label="Maximum loss in rupees for this strategy"
              title="Close everything when the loss reaches this amount. Press Enter to set it."
              step={500}
              placeholder="Off"
              value={dailyMaxLossLimit}
              onCommit={setDailyMaxLossLimit}
              className="w-14 bg-transparent font-mono text-[10px] font-semibold text-white focus:outline-none"
            />
            <label
              htmlFor="profit-target-input"
              className="border-l border-slate-700 pl-1 text-[9px] font-semibold uppercase text-slate-400"
            >
              Tgt₹
            </label>
            <CommitNumberInput
              id="profit-target-input"
              label="Profit target in rupees for this strategy"
              title="Close everything when the profit reaches this amount. Press Enter to set it."
              step={500}
              placeholder="Off"
              value={profitTarget}
              onCommit={setProfitTarget}
              className="w-14 bg-transparent font-mono text-[10px] font-semibold text-white focus:outline-none"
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
        <div className="touch-targets ml-auto flex shrink-0 flex-nowrap items-center gap-1">
          {riskState?.daily_kill_switch_active && !isSim ? (
            <span className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-950/60 px-2 py-0.5 text-[11px] font-bold text-rose-300">
              <AlertTriangle className="h-3 w-3" />
              Halted
            </span>
          ) : (
            <button
              type="button"
              onClick={handlePlaceOrders}
              disabled={isExecuting || planCount === 0}
              title={
                openLegs.length === 0
                  ? "Add a leg first: press B or S beside a strike"
                  : planCount === 0
                  ? openLegs.some(isPlan)
                    ? "Tick the legs you want to place"
                    : "Every leg is already placed"
                  : `Place ${planCount} planned leg(s)`
              }
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-semibold text-white disabled:opacity-40 ${
                buttonMode === "DHAN_LIVE"
                  ? "bg-rose-600 hover:bg-rose-500"
                  : buttonMode === "DHAN_SANDBOX"
                  ? "bg-amber-600 hover:bg-amber-500"
                  : "bg-emerald-600 hover:bg-emerald-500"
              }`}
            >
              {isRealBrokerMode ? (
                <Zap className="h-2.5 w-2.5" />
              ) : (
                <Play className="h-2.5 w-2.5" />
              )}
              {isExecuting
                ? "Sending…"
                : buttonMode === "DHAN_LIVE"
                ? "Place LIVE"
                : buttonMode === "DHAN_SANDBOX"
                ? "Place SANDBOX"
                : "Execute"}
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              if (
                closable.some((l) => isRealMoney(l.placed_mode)) &&
                !window.confirm(
                  `REAL MONEY: close ${closable.map(legLabel).join(", ")} on Dhan now?`
                )
              ) {
                return;
              }
              void squareOffAll();
            }}
            disabled={isExecuting || closable.length === 0}
            title="Close every open leg of this strategy"
            className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-200 hover:bg-amber-500/25 disabled:opacity-40"
          >
            <Square className="h-2.5 w-2.5" />
            Sq Off
          </button>
          <button
            type="button"
            onClick={() => {
              if (confirmDrop(openLegs)) clearStrategy();
            }}
            disabled={legs.length === 0 && closedLegs.length === 0}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[11px] font-medium text-slate-300 hover:bg-slate-800 disabled:opacity-40"
          >
            <Eraser className="h-2.5 w-2.5" />
            Clear
          </button>
        </div>
      </div>

      {copyTo.length > 0 && planCount > 0 && (
        <p className="shrink-0 border-b border-slate-800 bg-blue-950/30 px-2 py-1 text-[11px] text-blue-200">
          New trades are also placed in: {accountSizes(copyTo)}
        </p>
      )}

      {workspaceMode === "builder" && watchedHere && (
        <p className="shrink-0 border-b border-slate-800 bg-amber-950/30 px-2 py-1 text-[11px] text-amber-200">
          These limits and paper stops are watched by this page, so they stop working when you close it. For an exit that
          works without it, use Intraday.
        </p>
      )}

      {/* 2. Collapsible Ready-Made & Saved Presets Bar */}
      {presetsOpen && (
        <div className="pop-enter shrink-0 space-y-1.5 border-b border-slate-800 bg-[#0e1523] px-2 py-1.5">
          <div className="flex flex-wrap items-center gap-1">
            <span className="mr-1 text-[9px] font-semibold uppercase tracking-wider text-slate-500">
              Presets:
            </span>
            {!hasChain && (
              <span className="text-[10px] text-amber-300">These need option prices, and there are none right now.</span>
            )}
            {STRATEGY_PRESETS.map((preset) => (
              <button
                key={preset.key}
                type="button"
                disabled={isLoadingPreset || !hasChain}
                title={hasChain ? undefined : "There are no option prices right now"}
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
      <div className="touch-targets terminal-scroll min-h-0 flex-1 overflow-auto">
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
                <th className="whitespace-nowrap px-2 py-1.5 text-left">Date &amp; Time</th>
                <th className="px-2 py-1.5 text-left">Strike</th>
                <th className="px-2 py-1.5 text-center">
                  {displayQtyMode === "lots" ? "Lots" : "Qty"}
                </th>
                <th className="px-2 py-1.5 text-right">Entry ₹</th>
                <th className="px-2 py-1.5 text-right">LTP ₹</th>
                <th className="px-2 py-1.5 text-center">SL / Target ₹</th>
                <th className="px-2 py-1.5 text-right">MTM P&amp;L</th>
                <th className="px-2 py-1.5 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {openLegs.map((leg) => {
                const ltp = activeLegQuotes[leg.contract_id]?.ltp ?? 0;
                const qty = leg.lots * leg.lot_size;
                const mtm = isPriced(ltp) ? legPnl(leg, ltp) : 0;
                const plan = isPlan(leg);
                const atDhan = isDhanMode(leg.placed_mode);
                const lockedNote = leg.pending_action
                  ? "An order for this leg is still being confirmed"
                  : "Already executed. Use Exit to close it.";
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
                      !leg.enabled && !leg.placed_mode ? "opacity-45" : ""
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
                        disabled={!plan}
                        title={plan ? "Click to flip Buy / Sell" : lockedNote}
                        className={`h-5 w-5 rounded text-[10px] font-bold ${
                          leg.side === "BUY"
                            ? "border border-emerald-500/40 bg-emerald-500/20 text-emerald-300"
                            : "border border-rose-500/40 bg-rose-500/20 text-rose-300"
                        }`}
                      >
                        {leg.side === "BUY" ? "B" : "S"}
                      </button>
                    </td>
                    <td className="whitespace-nowrap px-2 py-1.5">
                      <div className="font-mono text-slate-200">
                        {formatIstShort(leg.entry_time)}
                      </div>
                      <LegStatus leg={leg} />
                    </td>
                    <td className="whitespace-nowrap px-2 py-1.5">
                      <div className="flex items-center gap-1 font-mono font-semibold text-slate-100">
                        {leg.option_type === "FUT" ? (
                          legLabel(leg)
                        ) : (
                          <>
                            <StrikeButton
                              direction={-1}
                              disabled={!plan || requotingLegId !== null}
                              title={plan ? "One strike down" : lockedNote}
                              onClick={() => void shiftLegStrike(leg.leg_id, -1)}
                            />
                            <span
                              className={requotingLegId === leg.leg_id ? "animate-pulse" : ""}
                            >
                              {legLabel(leg)}
                            </span>
                            <StrikeButton
                              direction={1}
                              disabled={!plan || requotingLegId !== null}
                              title={plan ? "One strike up" : lockedNote}
                              onClick={() => void shiftLegStrike(leg.leg_id, 1)}
                            />
                          </>
                        )}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {leg.symbol} · {formatShortExpiry(leg.expiry)}
                      </div>
                    </td>
                    <td className="px-2 py-1.5 text-center">
                      <div className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1 py-0.5 font-mono text-[11px]">
                        <button
                          type="button"
                          aria-label="One lot less"
                          disabled={!plan}
                          title={plan ? "One lot less" : lockedNote}
                          onClick={() => updateLegLots(leg.leg_id, baseLots - 1)}
                          className="px-0.5 text-slate-400 hover:text-white disabled:opacity-30"
                        >
                          -
                        </button>
                        <span className="min-w-[2.2rem] text-center font-semibold text-slate-100">
                          {displayQtyMode === "lots" ? leg.lots : qty}
                        </span>
                        <button
                          type="button"
                          aria-label="One lot more"
                          disabled={!plan}
                          title={plan ? "One lot more" : lockedNote}
                          onClick={() => updateLegLots(leg.leg_id, baseLots + 1)}
                          className="px-0.5 text-slate-400 hover:text-white disabled:opacity-30"
                        >
                          +
                        </button>
                      </div>
                    </td>
                    <td className="px-2 py-1.5 text-right font-mono text-slate-300">
                      {leg.entry_price.toFixed(2)}
                    </td>
                    <td className="px-2 py-1.5 text-right font-mono font-semibold text-slate-100">
                      <span title={isPriced(ltp) ? undefined : "No price is available right now"}>
                        {showPrice(ltp)}
                      </span>
                    </td>
                    <td className="px-2 py-1.5 text-center">
                      <div className="inline-flex items-center gap-1">
                        <CommitNumberInput
                          label="Leg stop loss price"
                          placeholder="SL"
                          value={leg.stop_loss_price ?? null}
                          disabled={atDhan || Boolean(leg.pending_action)}
                          title={
                            atDhan
                              ? "Change this leg's stop in the Dhan app"
                              : "Option price at which to exit with a loss. Press Enter to set."
                          }
                          onCommit={(v) => updateLegRisk(leg.leg_id, { stop_loss_price: v })}
                          className="w-14 rounded border border-slate-700 bg-slate-900 px-1 py-0.5 text-center font-mono text-[10px] text-rose-300 placeholder:text-slate-600 focus:border-rose-500 focus:outline-none disabled:opacity-40"
                        />
                        <CommitNumberInput
                          label="Leg target price"
                          placeholder="Tgt"
                          value={leg.target_price ?? null}
                          disabled={atDhan || Boolean(leg.pending_action)}
                          title={
                            atDhan
                              ? "Change this leg's target in the Dhan app"
                              : "Option price at which to take profit. Press Enter to set."
                          }
                          onCommit={(v) => updateLegRisk(leg.leg_id, { target_price: v })}
                          className="w-14 rounded border border-slate-700 bg-slate-900 px-1 py-0.5 text-center font-mono text-[10px] text-emerald-300 placeholder:text-slate-600 focus:border-emerald-500 focus:outline-none disabled:opacity-40"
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
                      {isPriced(ltp) ? formatPnl(mtm, pnlUnit, primaryLotSize, { signed: true }) : NO_PRICE}
                    </td>
                    <td className="px-2 py-1.5 text-right">
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          disabled={Boolean(leg.pending_action)}
                          onClick={() => openPartialExitModal(leg.leg_id)}
                          className="disabled:opacity-40 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-200 hover:bg-amber-500/25"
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

        {guardsBlind && (
          <span className="text-[11px] font-semibold text-amber-300">
            Loss limit and target are paused: some legs have no current price
          </span>
        )}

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
            {unpriced > 0 && (
              <span className="ml-1 font-sans text-[11px] text-amber-300">
                without {unpriced} {unpriced === 1 ? "leg that has" : "legs that have"} no price
              </span>
            )}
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
                  <span className="text-slate-500">
                    {" "}
                    · {formatIstShort(c.entry_time)} → {formatIstShort(c.closed_at)}
                  </span>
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
            disabled={!isPlan(legForMenu)}
            onClick={() => {
              flipLegSide(legForMenu.leg_id);
              setLegMenu(null);
            }}
            className="disabled:opacity-40 flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-slate-800"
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
              setLegMenu(null);
              if (confirmDrop([legForMenu])) removeLeg(legForMenu.leg_id);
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
