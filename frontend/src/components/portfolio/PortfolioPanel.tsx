"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Briefcase,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Layers,
  RefreshCw,
  Search,
  SquareCheck,
  Trash2,
  XCircle,
} from "lucide-react";
import {
  createStrategy,
  deleteStrategy,
  getBatchQuotes,
  listStrategies,
} from "@/lib/api/client";
import { goTo } from "@/lib/navigation";
import type {
  MarketSymbol,
  LegQuote,
  StrategyResponse,
} from "@/lib/api/types";
import { formatIstDateTime, formatSignedInr } from "@/lib/format";
import { asPlan, getEffectiveLegs, holdsDhanWork } from "@/lib/orders/book";
import { squareOffSaved } from "@/lib/orders/portfolioExit";
import {
  evaluateStrategyPortfolio,
  type MoneyKind,
  moneyKind,
  summarizePortfolio,
} from "@/lib/portfolio/portfolioCalc";
import { NO_PRICE, showWith } from "@/lib/prices";
import { inUse } from "@/lib/rest";
import { isIndex } from "@/lib/stocks";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { useUiStore } from "@/stores/uiStore";

const KINDS: Array<{ kind: MoneyKind; label: string }> = [
  { kind: "REAL", label: "Real" },
  { kind: "PAPER", label: "Paper" },
  { kind: "PRACTICE", label: "Practice" },
];

const SYMBOL_FILTERS = [
  "ALL",
  "NIFTY",
  "BANKNIFTY",
  "FINNIFTY",
  "SENSEX",
  "STOCKS",
] as const;

function formatContractLabel(
  optionType: "CE" | "PE" | "FUT",
  strike: number | null | undefined,
  expiry: string
): string {
  const expShort = expiry.slice(5);
  if (optionType === "FUT" || strike == null) {
    return `${expShort} FUT`;
  }
  return `${strike} ${optionType} (${expShort})`;
}

export function PortfolioPanel() {
  const activeLegQuotes = useMarketStore((s) => s.activeLegQuotes);
  const replaceLegQuotes = useMarketStore((s) => s.replaceLegQuotes);
  const currentSymbol = useMarketStore((s) => s.symbol);
  const loadChain = useMarketStore((s) => s.loadChain);

  const simMode = useSimulatorStore((s) => s.mode);
  const simDatetimeIso = useSimulatorStore((s) => s.simDatetimeIso);

  const openSavedStrategy = useStrategyStore((s) => s.openSavedStrategy);

  const [strategies, setStrategies] = useState<StrategyResponse[]>([]);
  const [quotesMap, setQuotesMap] = useState<Record<string, LegQuote>>({});
  const [loading, setLoading] = useState(true);
  const [refreshingQuotes, setRefreshingQuotes] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdatedIso, setLastUpdatedIso] = useState<string | null>(null);

  const [symbolFilter, setSymbolFilter] = useState<(typeof SYMBOL_FILTERS)[number]>("ALL");
  const [statusFilter, setStatusFilter] = useState<"ALL" | "OPEN" | "CLOSED">("ALL");
  const [kindFilter, setKindFilter] = useState<"ALL" | MoneyKind>("ALL");
  const [searchQuery, setSearchQuery] = useState("");
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());
  const [excludedIds, setExcludedIds] = useState<Set<string>>(() => new Set());
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [confirmSquareOffId, setConfirmSquareOffId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const isFetchingQuotesRef = useRef(false);

  const fetchQuotesForStrategies = useCallback(
    async (items: StrategyResponse[]) => {
      if (isFetchingQuotesRef.current) return;
      const contractIds = Array.from(
        new Set(
          items.flatMap((s) =>
            s.legs
              .filter((l) => l.enabled && l.status === "OPEN" && l.contract_id)
              .map((l) => l.contract_id)
          )
        )
      );
      if (contractIds.length === 0) {
        setLastUpdatedIso(new Date().toISOString());
        return;
      }
      isFetchingQuotesRef.current = true;
      setRefreshingQuotes(true);
      try {
        const asOf = simMode === "simulator" ? simDatetimeIso : undefined;
        const mergedBatch: Record<string, LegQuote> = {};
        for (let i = 0; i < contractIds.length; i += 100) {
          const chunk = contractIds.slice(i, i + 100);
          const batch = await getBatchQuotes(chunk, asOf);
          Object.assign(mergedBatch, batch);
        }
        // One the server no longer prices must not keep showing its old price.
        setQuotesMap(mergedBatch);
        replaceLegQuotes(contractIds, mergedBatch);
        setLastUpdatedIso(new Date().toISOString());
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to refresh live quotes");
      } finally {
        isFetchingQuotesRef.current = false;
        setRefreshingQuotes(false);
      }
    },
    [replaceLegQuotes, simDatetimeIso, simMode]
  );

  const loadPortfolio = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const rows = await listStrategies();
      setStrategies(rows);
      setExpandedIds((prev) => {
        if (prev.size > 0) return prev;
        const next = new Set<string>();
        for (const r of rows.slice(0, 3)) {
          if (r.legs.some((l) => l.enabled && l.status === "OPEN")) {
            next.add(r.id);
          }
        }
        return next;
      });
      await fetchQuotesForStrategies(rows);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load portfolio");
    } finally {
      setLoading(false);
    }
  }, [fetchQuotesForStrategies]);

  useEffect(() => {
    void loadPortfolio();
  }, [loadPortfolio]);

  // Keep live quotes fresh every 3 seconds when viewing Portfolio during active sessions
  useEffect(() => {
    const hasAnyOpen = strategies.some((s) => s.legs.some((l) => l.enabled && l.status === "OPEN"));
    if (!hasAnyOpen) return;
    const timer = window.setInterval(() => {
      if (document.hidden || !inUse()) return;
      const sched = useMarketStore.getState().marketSchedule;
      if (simMode !== "simulator" && sched?.freeze_off_market_hours && !sched.is_market_open_now) {
        return;
      }
      void fetchQuotesForStrategies(strategies);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [fetchQuotesForStrategies, strategies, simMode]);

  const mergedQuotes = useMemo(
    () => ({ ...quotesMap, ...activeLegQuotes }),
    [activeLegQuotes, quotesMap]
  );

  const evaluatedRows = useMemo(
    () => strategies.map((s) => evaluateStrategyPortfolio(s, mergedQuotes)),
    [strategies, mergedQuotes]
  );

  const filteredRows = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return evaluatedRows.filter((row) => {
      if (symbolFilter !== "ALL" && (isIndex(row.strategy.symbol) ? row.strategy.symbol : "STOCKS") !== symbolFilter) return false;
      if (kindFilter !== "ALL" && moneyKind(row.strategy) !== kindFilter) return false;
      if (statusFilter === "OPEN" && !row.isActive) return false;
      if (statusFilter === "CLOSED" && row.isActive) return false;
      if (q) {
        const hay = `${row.strategy.name} ${row.strategy.symbol} ${row.strategy.notes ?? ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [evaluatedRows, kindFilter, searchQuery, statusFilter, symbolFilter]);

  const includedSet = useMemo(() => {
    const set = new Set<string>();
    for (const row of filteredRows) {
      if (!excludedIds.has(row.strategy.id)) {
        set.add(row.strategy.id);
      }
    }
    return set;
  }, [excludedIds, filteredRows]);

  const summary = useMemo(
    () => summarizePortfolio(filteredRows, includedSet),
    [filteredRows, includedSet]
  );

  // Real and pretend money must never look like one result.
  const byKind = useMemo(
    () =>
      KINDS.map(({ kind, label }) => {
        const rows = filteredRows.filter((r) => includedSet.has(r.strategy.id) && moneyKind(r.strategy) === kind);
        return { label, count: rows.length, total: rows.reduce((sum, r) => sum + r.totalPnl, 0) };
      }).filter((k) => k.count > 0),
    [filteredRows, includedSet]
  );

  const toggleExpand = (id: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleInclude = (id: string) => {
    setExcludedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleOpenInBuilder = async (strat: StrategyResponse) => {
    setBusyId(strat.id);
    try {
      if (strat.symbol !== currentSymbol) {
        await loadChain(strat.symbol);
      }
      if (await openSavedStrategy(strat.id)) void goTo("builder");
    } finally {
      setBusyId(null);
    }
  };

  const handleDuplicate = async (strat: StrategyResponse) => {
    setBusyId(strat.id);
    setError(null);
    try {
      const created = await createStrategy({
        name: `${strat.name} (Copy)`,
        symbol: strat.symbol,
        mode:
          strat.mode === "simulator" || strat.mode === "paper" || strat.mode === "live"
            ? strat.mode
            : "builder",
        // A copy is a new plan: it holds no positions and no booked profit of its own.
        legs: getEffectiveLegs(strat.legs, Number(strat.metadata?.lot_multiplier ?? 1) || 1).map(
          asPlan
        ),
        closed_legs: [],
        realized_pnl: 0,
        metadata: { ...(strat.metadata ?? {}), lot_multiplier: 1 },
        notes: strat.notes,
      });
      setStrategies((prev) => [created, ...prev]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to duplicate strategy");
    } finally {
      setBusyId(null);
    }
  };

  const handleSquareOffStrategy = async (strat: StrategyResponse) => {
    if (strat.mode === "simulator") {
      setError("This is a replay strategy. Open the Simulator to exit it at the replay time.");
      return;
    }
    const market = useMarketStore.getState();
    const risk = useRiskStore.getState();
    setBusyId(strat.id);
    setError(null);
    try {
      let problems: string[];
      if (useStrategyStore.getState().strategyId === strat.id) {
        // It is open on screen: exit it there so both copies stay the same.
        const res = await useStrategyStore.getState().squareOffAll();
        problems = res.ok && !res.pending ? [] : [res.message];
        setStrategies(await listStrategies());
      } else {
        const res = await squareOffSaved(strat, {
          quotes: mergedQuotes,
          paperMode: market.feedStatus === "LIVE_DHAN" ? "PAPER_LIVE" : "SIMULATOR",
          asOf: market.asOfIso || null,
          orderType: risk.orderType,
          productType: risk.productType,
        });
        problems = res.problems;
        setStrategies((prev) => prev.map((s) => (s.id === strat.id ? res.strategy : s)));
      }
      if (problems.length > 0) setError(problems.join(" "));
      else setConfirmSquareOffId(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to square off strategy");
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (id: string) => {
    const strat = strategies.find((s) => s.id === id);
    if (strat && holdsDhanWork(strat.legs)) {
      setError(`"${strat.name}" holds a position at Dhan. Exit it before deleting.`);
      setConfirmDeleteId(null);
      return;
    }
    setBusyId(id);
    setError(null);
    try {
      await deleteStrategy(id);
      setStrategies((prev) => prev.filter((s) => s.id !== id));
      setConfirmDeleteId(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete strategy");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="flex h-full flex-col overflow-hidden bg-[#0b0f17] text-slate-100">
      {/* Portfolio KPI Summary Header */}
      <div className="shrink-0 border-b border-slate-800 bg-[#0e1523] px-4 py-3">
        <div className="mx-auto flex max-w-[1680px] flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-amber-500/35 bg-amber-500/10 text-amber-400">
              <Briefcase className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-sm font-bold tracking-tight text-white">
                  Strategy Portfolio
                </h1>
                <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] font-medium text-slate-300">
                  {summary.includedStrategies}/{summary.totalStrategies} selected
                </span>
                {lastUpdatedIso && (
                  <span className="text-[10px] text-slate-500 tabular-nums">
                    Synced {formatIstDateTime(lastUpdatedIso).split(",")[1]?.trim() ?? ""}
                  </span>
                )}
              </div>
              <p className="text-[11px] text-slate-400">
                All Builder &amp; Simulator saved strategies with live multi-symbol MTM P&amp;L and Greeks
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            {/* Total MTM */}
            <div className="rounded-lg border border-slate-800 bg-[#0b0f17] px-3 py-1.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">
                Total Portfolio P&amp;L
              </div>
              <div
                className={`text-base font-bold tabular-nums ${
                  summary.totalPnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {formatSignedInr(summary.totalPnl, 0)}
              </div>
              {byKind.length > 1 && (
                <div className="text-[11px] tabular-nums text-slate-300">
                  {byKind.map((k) => `${k.label} ${formatSignedInr(k.total, 0)}`).join(" · ")}
                </div>
              )}
            </div>

            {/* Unrealized */}
            <div className="rounded-lg border border-slate-800 bg-[#0b0f17] px-3 py-1.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">
                Unrealized MTM
              </div>
              <div
                className={`text-sm font-semibold tabular-nums ${
                  summary.unrealizedPnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {summary.openLegCount > 0 && summary.unpricedCount === summary.openLegCount
                  ? NO_PRICE
                  : formatSignedInr(summary.unrealizedPnl, 0)}
              </div>
              {summary.unpricedCount > 0 && (
                <div className="text-[10px] text-amber-300">
                  {summary.unpricedCount} {summary.unpricedCount === 1 ? "leg has" : "legs have"} no price
                </div>
              )}
            </div>

            {/* Realized */}
            <div className="rounded-lg border border-slate-800 bg-[#0b0f17] px-3 py-1.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">
                Realized P&amp;L
              </div>
              <div
                className={`text-sm font-semibold tabular-nums ${
                  summary.realizedPnl >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {formatSignedInr(summary.realizedPnl, 0)}
              </div>
            </div>

            {/* Net Portfolio Greeks */}
            <div className="rounded-lg border border-slate-800 bg-[#0b0f17] px-3 py-1.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">
                Net Portfolio Greeks
              </div>
              <div className="flex items-center gap-2.5 text-xs font-medium tabular-nums">
                <span className="text-slate-200">
                  Δ <strong className="text-white">{summary.netDelta.toFixed(1)}</strong>
                </span>
                <span className={summary.netTheta >= 0 ? "text-emerald-400" : "text-rose-400"}>
                  θ/d <strong>{summary.netTheta >= 0 ? "+" : ""}{summary.netTheta.toFixed(0)}</strong>
                </span>
                <span className="text-slate-300">
                  Γ <strong>{summary.netGamma.toFixed(3)}</strong>
                </span>
                <span className="text-slate-300">
                  ν <strong>{summary.netVega.toFixed(0)}</strong>
                </span>
              </div>
            </div>

            <button
              type="button"
              onClick={() => void loadPortfolio()}
              disabled={loading || refreshingQuotes}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-200 hover:border-teal-500/50 hover:text-white disabled:opacity-50"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 text-teal-400 ${refreshingQuotes || loading ? "animate-spin" : ""}`}
              />
              Refresh
            </button>
          </div>
        </div>
      </div>

      {/* Filter & Bulk Controls */}
      <div className="shrink-0 border-b border-slate-800/80 bg-[#0c121e] px-4 py-2">
        <div className="mx-auto flex max-w-[1680px] flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            {/* Symbol Filter */}
            <div className="flex items-center rounded-md border border-slate-800 bg-slate-950 p-0.5">
              {SYMBOL_FILTERS.map((sym) => (
                <button
                  key={sym}
                  type="button"
                  onClick={() => setSymbolFilter(sym)}
                  className={`rounded px-2 py-1 text-[11px] font-medium transition ${
                    symbolFilter === sym
                      ? "bg-blue-600/25 text-blue-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {sym}
                </button>
              ))}
            </div>

            {/* Real, paper or practice */}
            <div role="group" aria-label="Kind of money" className="flex items-center rounded-md border border-slate-800 bg-slate-950 p-0.5">
              {[{ kind: "ALL" as const, label: "All money" }, ...KINDS].map(({ kind, label }) => (
                <button
                  key={kind}
                  type="button"
                  aria-pressed={kindFilter === kind}
                  onClick={() => setKindFilter(kind)}
                  className={`rounded px-2 py-1 text-[11px] font-medium transition ${
                    kindFilter === kind ? "bg-teal-500/20 text-teal-300" : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            {/* Status Filter */}
            <div className="flex items-center rounded-md border border-slate-800 bg-slate-950 p-0.5">
              {(["ALL", "OPEN", "CLOSED"] as const).map((st) => (
                <button
                  key={st}
                  type="button"
                  onClick={() => setStatusFilter(st)}
                  className={`rounded px-2 py-1 text-[11px] font-medium transition ${
                    statusFilter === st
                      ? "bg-teal-500/20 text-teal-300"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {st === "ALL" ? "All" : st === "OPEN" ? "Active" : "Closed"}
                </button>
              ))}
            </div>

            {/* Search */}
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search strategy name…"
                className="w-52 rounded-md border border-slate-800 bg-slate-950 py-1 pr-2.5 pl-8 text-xs text-slate-200 placeholder:text-slate-500 focus:border-blue-500 focus:outline-none"
              />
            </div>
          </div>

          <div className="flex items-center gap-2 text-[11px]">
            <button
              type="button"
              onClick={() => setExcludedIds(new Set())}
              className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-2 py-1 text-slate-300 hover:border-slate-700 hover:text-white"
            >
              <SquareCheck className="h-3 w-3 text-teal-400" />
              Select All
            </button>
            <button
              type="button"
              onClick={() =>
                setExcludedIds(new Set(filteredRows.map((r) => r.strategy.id)))
              }
              className="rounded border border-slate-800 bg-slate-900 px-2 py-1 text-slate-400 hover:border-slate-700 hover:text-slate-200"
            >
              Clear Selection
            </button>
          </div>
        </div>
      </div>

      {/* Main Scrollable Strategy List */}
      <div className="terminal-scroll min-h-0 flex-1 overflow-auto px-4 py-3">
        <div className="mx-auto max-w-[1680px] space-y-2.5">
          {error && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-xs text-rose-300">
              {error}
            </div>
          )}

          {loading && (
            <div className="rounded-xl border border-slate-800 bg-[#0e1523] py-12 text-center text-xs text-slate-400">
              Loading saved strategies and live quotes…
            </div>
          )}

          {!loading && filteredRows.length === 0 && (
            <div className="rounded-xl border border-slate-800 bg-[#0e1523] py-14 text-center">
              <Layers className="mx-auto mb-2 h-8 w-8 text-slate-600" />
              <p className="text-sm font-medium text-slate-200">
                {strategies.length === 0
                  ? "No saved strategies in your Portfolio yet"
                  : "No strategies match your current filter"}
              </p>
              <p className="mt-1 text-xs text-slate-400">
                Build a strategy in the Strategy Builder and click Save to track live MTM P&amp;L here.
              </p>
              <button
                type="button"
                onClick={() => void goTo("builder")}
                className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-blue-500"
              >
                Go to Strategy Builder
              </button>
            </div>
          )}

          {filteredRows.map((row) => {
            const { strategy } = row;
            const isExpanded = expandedIds.has(strategy.id);
            const isIncluded = !excludedIds.has(strategy.id);
            const isBusy = busyId === strategy.id;

            return (
              <div
                key={strategy.id}
                className={`rounded-xl border transition ${
                  isIncluded
                    ? "border-slate-800 bg-[#0e1523]"
                    : "border-slate-800/50 bg-[#0b101b] opacity-70"
                }`}
              >
                {/* Strategy Summary Row */}
                <div className="flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5">
                  <div className="flex min-w-0 items-center gap-2.5">
                    <button
                      type="button"
                      aria-label={`Include ${strategy.name} in portfolio`}
                      onClick={() => toggleInclude(strategy.id)}
                      className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border transition ${
                        isIncluded
                          ? "border-teal-500 bg-teal-500/20 text-teal-300"
                          : "border-slate-700 bg-slate-900 text-transparent"
                      }`}
                    >
                      <Check className="h-3 w-3" />
                    </button>

                    <button
                      type="button"
                      onClick={() => toggleExpand(strategy.id)}
                      className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-white"
                      aria-label={isExpanded ? "Collapse legs" : "Expand legs"}
                    >
                      {isExpanded ? (
                        <ChevronDown className="h-4 w-4" />
                      ) : (
                        <ChevronRight className="h-4 w-4" />
                      )}
                    </button>

                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => toggleExpand(strategy.id)}
                          className="truncate text-left text-sm font-semibold text-white hover:text-teal-300"
                        >
                          {strategy.name}
                        </button>
                        <span className="rounded bg-blue-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-blue-300">
                          {strategy.symbol}
                        </span>
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                            moneyKind(strategy) === "REAL"
                              ? "border-rose-500/50 bg-rose-950/60 text-rose-200"
                              : "border-slate-700 bg-slate-900 text-slate-300"
                          }`}
                        >
                          {KINDS.find((k) => k.kind === moneyKind(strategy))?.label}
                        </span>
                        {row.isActive ? (
                          <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                            {row.openLegs.length} Open
                          </span>
                        ) : (
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-400">
                            Closed
                          </span>
                        )}
                        {row.closedCount > 0 && (
                          <span className="text-[10px] text-slate-500">
                            ({row.closedCount} settled)
                          </span>
                        )}
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-3 text-[11px] text-slate-400 tabular-nums">
                        <span>Updated: {formatIstDateTime(strategy.updated_at)}</span>
                        {row.isActive && (
                          <span>
                            Prices:{" "}
                            <strong
                              className={
                                row.pricedCount === row.openLegs.length
                                  ? "text-teal-400"
                                  : "text-amber-400"
                              }
                            >
                              {row.pricedCount}/{row.openLegs.length}
                            </strong>
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  {/* Right Metrics + Actions */}
                  <div className="flex flex-wrap items-center gap-4">
                    <div className="flex items-center gap-4 text-right tabular-nums">
                      <div>
                        <div className="text-[10px] text-slate-500">Unrealized</div>
                        <div
                          className={`text-xs font-semibold ${
                            row.unrealizedPnl >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {row.isActive && row.pricedCount === 0 ? NO_PRICE : formatSignedInr(row.unrealizedPnl, 0)}
                        </div>
                      </div>
                      <div>
                        <div className="text-[10px] text-slate-500">Realized</div>
                        <div
                          className={`text-xs font-semibold ${
                            row.realizedPnl >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {formatSignedInr(row.realizedPnl, 0)}
                        </div>
                      </div>
                      <div>
                        <div className="text-[10px] text-slate-500">Total P&amp;L</div>
                        <div
                          className={`text-sm font-bold ${
                            row.totalPnl >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {formatSignedInr(row.totalPnl, 0)}
                        </div>
                      </div>
                      <div className="hidden sm:block">
                        <div className="text-[10px] text-slate-500">Δ / θ</div>
                        <div className="text-xs text-slate-300">
                          {row.netDelta.toFixed(1)} /{" "}
                          <span className={row.netTheta >= 0 ? "text-emerald-400" : "text-rose-400"}>
                            {row.netTheta >= 0 ? "+" : ""}
                            {row.netTheta.toFixed(0)}
                          </span>
                        </div>
                      </div>
                    </div>

                    <div className="flex items-center gap-1.5 border-l border-slate-800 pl-3">
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleOpenInBuilder(strategy)}
                        className="inline-flex items-center gap-1 rounded border border-blue-500/40 bg-blue-600/15 px-2.5 py-1 text-[11px] font-medium text-blue-300 hover:bg-blue-600/30 disabled:opacity-50"
                        title="Load this strategy into Strategy Builder"
                      >
                        <ExternalLink className="h-3 w-3" />
                        Builder
                      </button>

                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleDuplicate(strategy)}
                        className="rounded border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:border-slate-600 hover:text-white disabled:opacity-50"
                        title="Duplicate strategy"
                      >
                        <Copy className="h-3.5 w-3.5" />
                      </button>

                      {row.isActive &&
                        (confirmSquareOffId === strategy.id ? (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleSquareOffStrategy(strategy)}
                            className="inline-flex items-center gap-1 rounded border border-amber-500/50 bg-amber-500/20 px-2 py-1 text-[11px] font-semibold text-amber-300 hover:bg-amber-500/30"
                          >
                            Confirm Exit
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => setConfirmSquareOffId(strategy.id)}
                            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] font-medium text-amber-300 hover:border-amber-500/40 hover:bg-amber-500/10"
                            title="Square off all open legs at live LTP"
                          >
                            <XCircle className="h-3 w-3" />
                            Exit All
                          </button>
                        ))}

                      {confirmDeleteId === strategy.id ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleDelete(strategy.id)}
                          className="rounded border border-rose-500/50 bg-rose-500/20 px-2 py-1 text-[11px] font-semibold text-rose-300 hover:bg-rose-500/30"
                        >
                          Confirm
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => setConfirmDeleteId(strategy.id)}
                          className="rounded border border-slate-700 bg-slate-900 p-1.5 text-slate-400 hover:border-rose-500/40 hover:text-rose-400 disabled:opacity-50"
                          title="Delete strategy"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                </div>

                {/* Expanded Leg-Level Table */}
                {isExpanded && (
                  <div className="border-t border-slate-800/80 bg-[#090d15] px-3.5 py-2.5">
                    {row.openLegs.length > 0 && (
                      <div className="overflow-x-auto">
                        <table className="w-full text-left text-[11px] tabular-nums">
                          <thead>
                            <tr className="border-b border-slate-800 text-[10px] uppercase tracking-wider text-slate-500">
                              <th className="py-1.5 pr-2">Side</th>
                              <th className="py-1.5 pr-2">Lots (Qty)</th>
                              <th className="py-1.5 pr-2">Contract</th>
                              <th className="py-1.5 pr-2 text-right">Entry</th>
                              <th className="py-1.5 pr-2 text-right">LTP</th>
                              <th className="py-1.5 pr-2 text-right">Chg %</th>
                              <th className="py-1.5 pr-2 text-right">IV %</th>
                              <th className="py-1.5 pr-2 text-right">MTM P&amp;L</th>
                              <th className="py-1.5 pr-2 text-right">Δ</th>
                              <th className="py-1.5 text-right">θ/day</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-slate-800/50">
                            {row.openLegs.map((lm) => (
                              <tr key={lm.leg.leg_id} className="hover:bg-slate-900/40">
                                <td className="py-1.5 pr-2">
                                  <span
                                    className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-bold ${
                                      lm.leg.side === "BUY"
                                        ? "bg-emerald-500/15 text-emerald-300"
                                        : "bg-rose-500/15 text-rose-300"
                                    }`}
                                  >
                                    {lm.leg.side}
                                  </span>
                                </td>
                                <td className="py-1.5 pr-2 text-slate-300">
                                  {lm.leg.lots}L ({Math.abs(lm.signedQty)})
                                </td>
                                <td className="py-1.5 pr-2 font-medium text-slate-100">
                                  {formatContractLabel(
                                    lm.leg.option_type,
                                    lm.leg.strike,
                                    lm.leg.expiry
                                  )}
                                </td>
                                <td className="py-1.5 pr-2 text-right text-slate-300">
                                  ₹{lm.leg.entry_price.toFixed(2)}
                                </td>
                                <td className="py-1.5 pr-2 text-right font-medium text-white">
                                  <span title={lm.hasPrice ? undefined : "No price is available right now"}>
                                    {lm.hasPrice ? `₹${lm.ltp.toFixed(2)}` : NO_PRICE}
                                  </span>
                                </td>
                                <td
                                  className={`py-1.5 pr-2 text-right ${
                                    lm.priceChangePct >= 0
                                      ? "text-emerald-400"
                                      : "text-rose-400"
                                  }`}
                                >
                                  {lm.hasPrice
                                    ? `${lm.priceChangePct >= 0 ? "+" : ""}${lm.priceChangePct.toFixed(1)}%`
                                    : NO_PRICE}
                                </td>
                                <td className="py-1.5 pr-2 text-right text-slate-400">
                                  {lm.leg.option_type === "FUT"
                                    ? "—"
                                    : lm.ivPct > 0
                                      ? `${lm.ivPct.toFixed(1)}%`
                                      : NO_PRICE}
                                </td>
                                <td
                                  className={`py-1.5 pr-2 text-right font-semibold ${
                                    lm.unrealizedPnl >= 0
                                      ? "text-emerald-400"
                                      : "text-rose-400"
                                  }`}
                                >
                                  {lm.hasPrice ? formatSignedInr(lm.unrealizedPnl, 0) : NO_PRICE}
                                </td>
                                <td className="py-1.5 pr-2 text-right text-slate-300">
                                  {showWith(lm.ltp, lm.delta, 1)}
                                </td>
                                <td
                                  className={`py-1.5 text-right ${
                                    lm.theta >= 0 ? "text-emerald-400" : "text-rose-400"
                                  }`}
                                >
                                  {lm.hasPrice && lm.theta >= 0 ? "+" : ""}
                                  {showWith(lm.ltp, lm.theta, 0)}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}

                    {strategy.closed_legs.length > 0 && (
                      <div className="mt-2.5 border-t border-slate-800/70 pt-2">
                        <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                          Settled / Closed Legs ({strategy.closed_legs.length})
                        </div>
                        <div className="grid grid-cols-1 gap-1 sm:grid-cols-2 lg:grid-cols-3">
                          {strategy.closed_legs.map((cl, idx) => (
                            <div
                              key={`${cl.leg_id}-${idx}`}
                              className="flex items-center justify-between rounded border border-slate-800/80 bg-[#0d1422] px-2.5 py-1 text-[11px] tabular-nums"
                            >
                              <span className="text-slate-300">
                                <strong
                                  className={
                                    cl.side === "BUY" ? "text-emerald-400" : "text-rose-400"
                                  }
                                >
                                  {cl.side}
                                </strong>{" "}
                                {cl.lots_closed}L{" "}
                                {formatContractLabel(cl.option_type, cl.strike, cl.expiry)}
                              </span>
                              <span
                                className={`font-semibold ${
                                  cl.realized_pnl >= 0
                                    ? "text-emerald-400"
                                    : "text-rose-400"
                                }`}
                              >
                                {formatSignedInr(cl.realized_pnl, 0)}
                              </span>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
