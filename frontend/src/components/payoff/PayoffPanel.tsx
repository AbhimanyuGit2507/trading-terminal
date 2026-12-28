"use client";

import * as echarts from "@/lib/echarts";
import {
  Activity,
  BarChart3,
  Crosshair,
  LineChart,
  PlusCircle,
  RefreshCw,
  ShieldAlert,
  Sigma,
  Table2,
  TrendingUp,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  evaluateAnalytics,
  getIntradayMtm,
  getOiProfile,
  getRollingStraddle,
} from "@/lib/api/client";
import type {
  IntradayMtmResponse,
  OiProfileResponse,
  OptionSide,
  RollingStraddleResponse,
  StrategyLeg,
} from "@/lib/api/types";
import {
  formatCompactOi,
  formatDay,
  formatPnl,
} from "@/lib/format";
import {
  buildPayoffTableRows,
  computeLegGreeksBreakdown,
  evaluatePayoff,
  greeksBlack76Scalar,
  normalizeEntryIv,
  quoteIvToDecimal,
  splitSeriesForECharts,
  timeToExpiryYears,
  type QuantLeg,
} from "@/lib/quant";
import { bookPnl } from "@/lib/orders/book";
import { NO_PRICE, showPrice } from "@/lib/prices";
import { useMarketStore } from "@/stores/marketStore";
import { getEffectiveLegs, useStrategyStore } from "@/stores/strategyStore";
import { type PayoffRightTab, useUiStore } from "@/stores/uiStore";
import { CrashDrill } from "./CrashDrill";
import { MetricsRibbon } from "./MetricsRibbon";
import { WhatIfControls } from "./WhatIfControls";

function toQuantLeg(
  leg: StrategyLeg,
  spot: number,
  activeQuote?: { iv: number; forward_price?: number | null; ltp?: number | null }
): QuantLeg {
  const safeLegIv = normalizeEntryIv(leg.entry_iv, 0.14);
  return {
    leg_id: leg.leg_id,
    symbol: leg.symbol,
    expiry: leg.expiry,
    option_type: leg.option_type,
    side: leg.side,
    lots: leg.lots,
    lot_size: leg.lot_size,
    entry_price: leg.entry_price,
    entry_iv:
      activeQuote?.iv != null && activeQuote.iv > 0
        ? quoteIvToDecimal(activeQuote.iv, safeLegIv)
        : safeLegIv,
    strike: leg.strike ?? null,
    // The curve starts from now, so use today's forward, not the one from when the leg was added.
    forward_at_base:
      activeQuote?.forward_price != null && activeQuote.forward_price > 0
        ? activeQuote.forward_price
        : leg.forward_at_base || spot,
    current_price:
      activeQuote?.ltp != null && activeQuote.ltp > 0
        ? activeQuote.ltp
        : leg.entry_price,
    enabled: leg.enabled,
    status: leg.status,
    exchange: leg.exchange ?? "NSE_FNO",
  };
}

interface ChartContextMenuState {
  x: number;
  y: number;
  spotAtCursor: number;
  nearestStrike: number | null;
}

/** One line that can be paged through, ending before the zoom buttons on the right. */
const CHART_LEGEND = { type: "scroll" as const, top: 4, left: 8, right: 72, itemWidth: 18, itemGap: 8 };
const DARK_TOOLTIP_STYLE = {
  backgroundColor: "#0f172a",
  borderColor: "#334155",
  borderWidth: 1,
  textStyle: { color: "#f8fafc", fontSize: 11 },
};

const TABS: Array<{ id: PayoffRightTab; label: string; icon: typeof LineChart }> = [
  { id: "graph", label: "Payoff Chart", icon: LineChart },
  { id: "strategy", label: "Strategy", icon: TrendingUp },
  { id: "oi", label: "OI", icon: BarChart3 },
  { id: "rolling_straddle", label: "Rolling Straddle", icon: Activity },
  { id: "table", label: "Payoff Table", icon: Table2 },
  { id: "greeks", label: "Greeks", icon: Sigma },
  { id: "drill", label: "Crash Drill", icon: ShieldAlert },
];

export function PayoffPanel() {
  const symbol = useMarketStore((s) => s.symbol);
  const exchange = useMarketStore((s) => s.exchange);
  const spot = useMarketStore((s) => s.spot);
  const asOfIso = useMarketStore((s) => s.asOfIso);
  const selectedChainExpiry = useMarketStore((s) => s.selectedChainExpiry);
  const lotSize = useMarketStore((s) => s.lotSize);
  const strikes = useMarketStore((s) => s.strikes);
  const rowsByStrike = useMarketStore((s) => s.rowsByStrike);
  const activeLegQuotes = useMarketStore((s) => s.activeLegQuotes);
  const marketPcr = useMarketStore((s) => s.pcr);
  const marketMaxPain = useMarketStore((s) => s.maxPain);
  const marketAtmIv = useMarketStore((s) => s.atmIv);

  const legs = useStrategyStore((s) => s.legs);
  const lotMultiplier = useStrategyStore((s) => s.lotMultiplier);
  const realizedPnl = useStrategyStore((s) => s.realizedPnl);
  const margin = useStrategyStore((s) => s.margin);
  const isLoadingMargin = useStrategyStore((s) => s.isLoadingMargin);
  const whatIf = useStrategyStore((s) => s.whatIf);
  const setWhatIf = useStrategyStore((s) => s.setWhatIf);
  const resetWhatIf = useStrategyStore((s) => s.resetWhatIf);
  const setMargin = useStrategyStore((s) => s.setMargin);
  const setIsLoadingMargin = useStrategyStore((s) => s.setIsLoadingMargin);
  const addLeg = useStrategyStore((s) => s.addLeg);

  const rightTab = useUiStore((s) => s.rightTab);
  const setRightTab = useUiStore((s) => s.setRightTab);
  const pnlUnit = useUiStore((s) => s.pnlUnit);
  const togglePnlUnit = useUiStore((s) => s.togglePnlUnit);
  const includeCharges = useUiStore((s) => s.includeCharges);
  const toggleIncludeCharges = useUiStore((s) => s.toggleIncludeCharges);
  const chartOverlays = useUiStore((s) => s.chartOverlays);
  const toggleChartOverlay = useUiStore((s) => s.toggleChartOverlay);
  const defaultLots = useUiStore((s) => s.defaultLots);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const openIngestPrompt = useUiStore((s) => s.openIngestPrompt);

  // Main Payoff ECharts instance
  const chartElRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const prevZoomKeyRef = useRef<string>("");
  const userZoomedRef = useRef<boolean>(false);
  const applyingZoomOptionRef = useRef<boolean>(false);
  const [zoomResetSeq, setZoomResetSeq] = useState(0);

  // Secondary chart instances (Strategy MTM, OI Profile, Rolling Straddle)
  const subChartElRef = useRef<HTMLDivElement | null>(null);
  const subChartRef = useRef<echarts.ECharts | null>(null);
  const subReqIdRef = useRef<number>(0);

  const [chartMenu, setChartMenu] = useState<ChartContextMenuState | null>(null);
  const [strategyMtm, setStrategyMtm] = useState<IntradayMtmResponse | null>(null);
  const [oiProfile, setOiProfile] = useState<OiProfileResponse | null>(null);
  const [oiMetricMode, setOiMetricMode] = useState<"oi" | "oi_change">("oi");
  const [rollingStraddle, setRollingStraddle] =
    useState<RollingStraddleResponse | null>(null);
  const [subLoading, setSubLoading] = useState(false);
  const [subError, setSubError] = useState<string | null>(null);

  const effectiveLegs = useMemo(
    // One index or stock at a time: a NIFTY leg can't be drawn against BANKNIFTY's price.
    () => getEffectiveLegs(legs, lotMultiplier).filter((l) => l.symbol === symbol),
    [legs, lotMultiplier, symbol]
  );

  const activeOpenLegs = useMemo(
    () => effectiveLegs.filter((l) => l.enabled && l.status === "OPEN"),
    [effectiveLegs]
  );

  const primaryLotSize = activeOpenLegs[0]?.lot_size ?? (lotSize > 0 ? lotSize : 65);
  const baseDtIso = asOfIso || new Date().toISOString();
  const effectiveSpot = spot;
  const tradeDateStr = useMemo(() => {
    const ms = Date.parse(baseDtIso);
    if (Number.isNaN(ms)) return baseDtIso.slice(0, 10);
    return new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Kolkata",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date(ms));
  }, [baseDtIso]);

  const forwardPrice = useMarketStore((s) => s.forwardPrice);
  const futuresPrice = useMarketStore((s) => s.futuresPrice);
  const futuresContractId = useMarketStore((s) => s.futuresContractId);

  const resolveLegQuote = useCallback(
    (l: StrategyLeg) => {
      const cached = activeLegQuotes[l.contract_id];
      if (cached) return cached;
      if (l.option_type === "FUT") {
        const now = l.contract_id === futuresContractId && futuresPrice > 0 ? futuresPrice : 0;
        return { iv: 0, ltp: now, forward_price: now };
      }
      if (l.strike != null && l.expiry === selectedChainExpiry) {
        const row = rowsByStrike[l.strike];
        if (row) {
          return {
            iv: l.option_type === "CE" ? row.ce_iv : row.pe_iv,
            ltp: l.option_type === "CE" ? row.ce_ltp : row.pe_ltp,
            forward_price: forwardPrice > 0 ? forwardPrice : spot,
          };
        }
      }
      return undefined;
    },
    [activeLegQuotes, selectedChainExpiry, rowsByStrike, forwardPrice, futuresPrice, futuresContractId, spot]
  );

  const quantLegs = useMemo(
    // Without its price there is no curve to draw.
    () => (spot > 0 ? effectiveLegs.map((l) => toQuantLeg(l, spot, resolveLegQuote(l))) : []),
    [effectiveLegs, spot, resolveLegQuote]
  );

  const nearestExpiry = useMemo(() => {
    if (activeOpenLegs.length === 0) return selectedChainExpiry || null;
    return activeOpenLegs.reduce(
      (min, l) => (l.expiry < min ? l.expiry : min),
      activeOpenLegs[0].expiry
    );
  }, [activeOpenLegs, selectedChainExpiry]);

  const effectiveTargetSpot =
    whatIf.spotPinned && whatIf.targetSpot > 0
      ? whatIf.targetSpot
      : effectiveSpot;

  const clampedTargetDtIso = useMemo(() => {
    const baseMs = Date.parse(baseDtIso);
    if (!whatIf.timePinned) {
      return Number.isNaN(baseMs) ? baseDtIso : new Date(baseMs).toISOString();
    }
    const tgtMs = Date.parse(whatIf.targetDatetimeIso || baseDtIso);
    if (Number.isNaN(baseMs) || Number.isNaN(tgtMs)) return baseDtIso;
    const maxMs = nearestExpiry
      ? Math.max(baseMs, Date.parse(`${nearestExpiry}T15:30:00+05:30`))
      : baseMs + 30 * 86_400_000;
    const clamped = Math.min(maxMs, Math.max(baseMs, tgtMs));
    return new Date(clamped).toISOString();
  }, [baseDtIso, whatIf.timePinned, whatIf.targetDatetimeIso, nearestExpiry]);

  const evaluation = useMemo(
    () =>
      evaluatePayoff({
        spot: effectiveSpot,
        legs: quantLegs,
        baseDtIso,
        targetSpot: effectiveTargetSpot,
        targetDtIso: clampedTargetDtIso,
        ivShiftPct: whatIf.ivShiftPct,
        realizedPnl,
        includeCharges,
      }),
    [effectiveSpot, quantLegs, baseDtIso, effectiveTargetSpot, clampedTargetDtIso, whatIf.ivShiftPct, realizedPnl, includeCharges]
  );

  const splitSeries = useMemo(
    () => splitSeriesForECharts(evaluation.points),
    [evaluation.points]
  );

  const payoffTableRows = useMemo(() => {
    if (
      rightTab !== "table" ||
      (activeOpenLegs.length === 0 && realizedPnl === 0) ||
      spot <= 0
    ) {
      return [];
    }
    return buildPayoffTableRows({
      spot: effectiveSpot,
      legs: quantLegs,
      baseDtIso,
      targetDtIso: clampedTargetDtIso,
      ivShiftPct: whatIf.ivShiftPct,
      realizedPnl,
      includeCharges,
      breakevens: evaluation.breakevens,
    });
  }, [
    rightTab,
    activeOpenLegs.length,
    spot,
    effectiveSpot,
    quantLegs,
    baseDtIso,
    clampedTargetDtIso,
    whatIf.ivShiftPct,
    realizedPnl,
    includeCharges,
    evaluation.breakevens,
  ]);

  const greeksBreakdown = useMemo(() => {
    if (rightTab !== "greeks" || activeOpenLegs.length === 0) return null;
    // These already carry their real size, so nothing is multiplied again.
    return computeLegGreeksBreakdown({
      spot: effectiveSpot,
      targetSpot: effectiveTargetSpot,
      legs: quantLegs,
      baseDtIso,
      targetDtIso: clampedTargetDtIso,
      ivShiftPct: whatIf.ivShiftPct,
      lotMultiplier: 1,
    });
  }, [
    rightTab,
    activeOpenLegs.length,
    quantLegs,
    effectiveSpot,
    effectiveTargetSpot,
    clampedTargetDtIso,
    whatIf.ivShiftPct,
    baseDtIso,
  ]);

  // Margin hydration from backend analytics engine (bucketed against 100ms WS tick starvation)
  const legStructureKey = useMemo(
    () =>
      activeOpenLegs
        .map(
          (l) =>
            `${l.leg_id}:${l.contract_id}:${l.side}:${l.lots}:${l.enabled}`
        )
        .join("|"),
    [activeOpenLegs]
  );

  const activeOpenLegsRef = useRef(activeOpenLegs);
  activeOpenLegsRef.current = activeOpenLegs;
  const effectiveSpotRef = useRef(effectiveSpot);
  effectiveSpotRef.current = effectiveSpot;
  const baseDtIsoRef = useRef(baseDtIso);
  baseDtIsoRef.current = baseDtIso;
  const asOfIsoRef = useRef(asOfIso);
  asOfIsoRef.current = asOfIso;
  const lastMarginStructureRef = useRef<string>("");

  const hasLiveSpot = spot > 0;
  const marginSpotBucket = Math.round(effectiveSpot / 25) * 25;
  const marginMinuteKey = baseDtIso.slice(0, 16);
  const marginIvBucket = marketAtmIv > 0 ? Math.round(marketAtmIv * 2) : 0;

  useEffect(() => {
    if (activeOpenLegsRef.current.length === 0 || !hasLiveSpot) {
      lastMarginStructureRef.current = "";
      setMargin(null);
      setIsLoadingMargin(false);
      return;
    }
    let cancelled = false;
    const structureChanged = lastMarginStructureRef.current !== legStructureKey;
    if (structureChanged) {
      setIsLoadingMargin(true);
    }
    const timer = setTimeout(() => {
      if (cancelled) return;
      evaluateAnalytics({
        symbol,
        spot: effectiveSpotRef.current,
        as_of: baseDtIsoRef.current,
        legs: activeOpenLegsRef.current,
        realized_pnl: realizedPnl,
        include_charges: includeCharges,
        atm_iv: marketAtmIv > 0 ? marketAtmIv / 100 : 0.14,
      })
        .then((res) => {
          if (!cancelled) {
            lastMarginStructureRef.current = legStructureKey;
            setMargin(res.margin);
          }
        })
        .catch(() => {
          // retain previous margin if offline
        })
        .finally(() => {
          if (!cancelled) setIsLoadingMargin(false);
        });
    }, 220);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [
    legStructureKey,
    symbol,
    hasLiveSpot,
    marginSpotBucket,
    marginMinuteKey,
    marginIvBucket,
    realizedPnl,
    includeCharges,
    marketAtmIv,
    setMargin,
    setIsLoadingMargin,
  ]);

  // Fetch data when switching to Strategy / OI / Rolling Straddle right tabs
  const loadSubTabData = useCallback(async () => {
    const reqId = ++subReqIdRef.current;
    if (rightTab === "strategy") {
      setSubLoading(true);
      setSubError(null);
      try {
        const res = await getIntradayMtm({
          symbol,
          trade_date: tradeDateStr,
          legs: activeOpenLegsRef.current,
          realized_pnl: realizedPnl,
        });
        if (subReqIdRef.current === reqId) {
          setStrategyMtm(res);
        }
      } catch (e) {
        if (subReqIdRef.current === reqId) {
          setSubError(
            e instanceof Error ? e.message : "Failed to load Strategy MTM"
          );
        }
      } finally {
        if (subReqIdRef.current === reqId) {
          setSubLoading(false);
        }
      }
    } else if (rightTab === "oi") {
      setSubLoading(true);
      setSubError(null);
      try {
        const res = await getOiProfile(
          symbol,
          selectedChainExpiry || undefined,
          asOfIsoRef.current || undefined
        );
        if (subReqIdRef.current === reqId) {
          setOiProfile(res);
        }
      } catch (e) {
        if (subReqIdRef.current === reqId) {
          setSubError(
            e instanceof Error ? e.message : "Failed to load OI profile"
          );
        }
      } finally {
        if (subReqIdRef.current === reqId) {
          setSubLoading(false);
        }
      }
    } else if (rightTab === "rolling_straddle") {
      setSubLoading(true);
      setSubError(null);
      try {
        const res = await getRollingStraddle(symbol, tradeDateStr);
        if (subReqIdRef.current === reqId) {
          setRollingStraddle(res);
        }
      } catch (e) {
        if (subReqIdRef.current === reqId) {
          setSubError(
            e instanceof Error ? e.message : "Failed to load Rolling Straddle"
          );
        }
      } finally {
        if (subReqIdRef.current === reqId) {
          setSubLoading(false);
        }
      }
    }
  }, [rightTab, symbol, tradeDateStr, realizedPnl, selectedChainExpiry]);

  useEffect(() => {
    if (
      rightTab === "strategy" ||
      rightTab === "oi" ||
      rightTab === "rolling_straddle"
    ) {
      void loadSubTabData();
    }
    const onIngested = () => {
      if (rightTab === "strategy" || rightTab === "rolling_straddle") {
        void loadSubTabData();
      }
    };
    window.addEventListener("tradefastly-history-ingested", onIngested);
    return () => {
      subReqIdRef.current += 1;
      window.removeEventListener("tradefastly-history-ingested", onIngested);
    };
  }, [
    rightTab,
    symbol,
    tradeDateStr,
    selectedChainExpiry,
    legStructureKey,
    realizedPnl,
    marginMinuteKey,
    loadSubTabData,
  ]);

  // Dismiss chart context menu on click or Escape
  useEffect(() => {
    if (!chartMenu) return;
    const onDismiss = () => setChartMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setChartMenu(null);
    };
    window.addEventListener("click", onDismiss);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", onDismiss);
      window.removeEventListener("keydown", onKey);
    };
  }, [chartMenu]);

  // Dispose ECharts instances cleanly if PayoffPanel itself unmounts
  useEffect(() => {
    return () => {
      if (chartRef.current) {
        chartRef.current.dispose();
        chartRef.current = null;
      }
      if (subChartRef.current) {
        subChartRef.current.dispose();
        subChartRef.current = null;
      }
    };
  }, []);

  // Payoff Chart lifecycle & options
  useEffect(() => {
    if (rightTab !== "graph") {
      if (chartRef.current) {
        chartRef.current.dispose();
        chartRef.current = null;
      }
      return;
    }
    if (!chartElRef.current) return;

    let chart = chartRef.current;
    if (!chart) {
      chart = echarts.init(chartElRef.current, undefined, { renderer: "canvas" });
      chartRef.current = chart;
      chart.on("datazoom", () => {
        if (!applyingZoomOptionRef.current) {
          userZoomedRef.current = true;
        }
      });
      chart.on("restore", () => {
        userZoomedRef.current = false;
        prevZoomKeyRef.current = "";
        setZoomResetSeq((n) => n + 1);
      });
    }

    const handleResize = () => chart?.resize();
    window.addEventListener("resize", handleResize);
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => chart?.resize())
        : null;
    ro?.observe(chartElRef.current);
    return () => {
      window.removeEventListener("resize", handleResize);
      ro?.disconnect();
    };
  }, [rightTab]);

  useEffect(() => {
    if (rightTab !== "graph" || !chartRef.current) return;
    if ((activeOpenLegs.length === 0 && realizedPnl === 0) || spot <= 0) {
      chartRef.current.clear();
      return;
    }

    const totalMargin = margin?.total_margin ?? 0;
    const oneSdWidth = Math.max(1, evaluation.sd_1_high - effectiveSpot);
    const unitScale = pnlUnit === "POINTS" && primaryLotSize > 0 ? 1 / primaryLotSize : 1;

    const posSeries = splitSeries.positiveExpiry.map(([x, y]) => [
      x,
      y === null ? null : Math.round(y * unitScale * 100) / 100,
    ]);
    const negSeries = splitSeries.negativeExpiry.map(([x, y]) => [
      x,
      y === null ? null : Math.round(y * unitScale * 100) / 100,
    ]);
    const tgtSeries = splitSeries.targetCurve.map(([x, y]) => [
      x,
      Math.round(y * unitScale * 100) / 100,
    ]);

    const xMin = evaluation.points[0]?.spot ?? effectiveSpot * 0.92;
    const xMax =
      evaluation.points[evaluation.points.length - 1]?.spot ?? effectiveSpot * 1.08;

    const maxStrikeDist = activeOpenLegs.reduce((acc, leg) => {
      if (leg.strike == null || leg.strike <= 0) return acc;
      return Math.max(acc, Math.abs(leg.strike - effectiveSpot));
    }, 0);
    const maxBeDist = evaluation.breakevens.reduce(
      (acc, be) => Math.max(acc, Math.abs(be - effectiveSpot)),
      0
    );
    const targetDist =
      whatIf.spotPinned && whatIf.targetSpot > 0
        ? Math.abs(whatIf.targetSpot - effectiveSpot)
        : 0;

    const desiredHalfSpan = Math.max(
      oneSdWidth * 2.6,
      maxStrikeDist + oneSdWidth * 1.2,
      maxBeDist + oneSdWidth * 0.9,
      targetDist + oneSdWidth * 0.5,
      effectiveSpot * 0.015
    );
    const fullHalfSpan = Math.max(1, (xMax - xMin) / 2);
    const clampedHalfSpan = Math.min(desiredHalfSpan, fullHalfSpan);
    const viewXMin = Math.max(xMin, effectiveSpot - clampedHalfSpan);
    const viewXMax = Math.min(xMax, effectiveSpot + clampedHalfSpan);

    let visYMin = Infinity;
    let visYMax = -Infinity;
    for (const pt of evaluation.points) {
      if (pt.spot < viewXMin || pt.spot > viewXMax) continue;
      const expY = pt.expiry_pnl * unitScale;
      const tgtY = pt.target_pnl * unitScale;
      if (expY < visYMin) visYMin = expY;
      if (expY > visYMax) visYMax = expY;
      if (tgtY < visYMin) visYMin = tgtY;
      if (tgtY > visYMax) visYMax = tgtY;
    }
    if (!Number.isFinite(visYMin) || !Number.isFinite(visYMax)) {
      visYMin = -1000;
      visYMax = 1000;
    }
    const ySpan = Math.max(100, visYMax - visYMin);
    const yPad = ySpan * 0.14;
    const viewYMin = Math.floor(Math.min(visYMin - yPad, -yPad * 0.5));
    const viewYMax = Math.ceil(Math.max(visYMax + yPad, yPad * 0.5));

    const oiData: Array<[number, number]> = [];
    if (chartOverlays.oiOverlay && strikes.length > 0) {
      for (const st of strikes) {
        if (st < xMin || st > xMax) continue;
        const r = rowsByStrike[st];
        if (!r) continue;
        oiData.push([st, r.ce_oi + r.pe_oi]);
      }
    }

    const markLines: Record<string, unknown>[] = [
      {
        xAxis: effectiveSpot,
        lineStyle: { color: "#e2e8f0", type: "solid", width: 1.5 },
        label: {
          show: true,
          position: "end",
          formatter: `Spot: ${Math.round(effectiveSpot).toLocaleString("en-IN")}`,
          color: "#f8fafc",
          backgroundColor: "#1e293b",
          borderColor: "#475569",
          borderWidth: 1,
          borderRadius: 4,
          padding: [3, 6],
          fontSize: 11,
          fontWeight: "bold",
        },
      },
    ];

    if (
      whatIf.spotPinned &&
      whatIf.targetSpot > 0 &&
      Math.abs(whatIf.targetSpot - effectiveSpot) >= 1
    ) {
      markLines.push({
        xAxis: whatIf.targetSpot,
        lineStyle: { color: "#60a5fa", type: "dotted", width: 1.5 },
        label: {
          show: true,
          position: "insideEndTop",
          formatter: `Target: ${Math.round(whatIf.targetSpot)}`,
          color: "#93c5fd",
          fontSize: 11,
        },
      });
    }

    if (chartOverlays.sdBands && evaluation.sd_1_low > 0) {
      const sdPoints: Array<{ val: number; tag: string }> = [
        { val: evaluation.sd_2_low, tag: "-2σ" },
        { val: evaluation.sd_1_low, tag: "-1σ" },
        { val: evaluation.sd_1_high, tag: "+1σ" },
        { val: evaluation.sd_2_high, tag: "+2σ" },
      ];
      for (const sd of sdPoints) {
        if (sd.val >= xMin && sd.val <= xMax) {
          markLines.push({
            xAxis: sd.val,
            lineStyle: { color: "#475569", type: "dashed", width: 1 },
            label: {
              show: true,
              position: "insideStartTop",
              formatter: sd.tag,
              color: "#94a3b8",
              fontSize: 11,
            },
          });
        }
      }
    }

    const activeQuantLegs = quantLegs.filter((l) => l.enabled && l.status === "OPEN");
    const targetDtIso = clampedTargetDtIso;
    const ivDelta = whatIf.ivShiftPct / 100.0;

    const seriesList: echarts.SeriesOption[] = [
      {
        name: "Expiry Profit",
        type: "line",
        showSymbol: false,
        smooth: false,
        lineStyle: { color: "#22c55e", width: 2 },
        areaStyle: { color: "rgba(22, 163, 74, 0.22)" },
        data: chartOverlays.expiryPayoff ? posSeries : [],
        markLine: {
          symbol: ["none", "none"],
          silent: true,
          data: markLines as never,
        },
        z: 3,
      },
      {
        name: "Expiry Loss",
        type: "line",
        showSymbol: false,
        smooth: false,
        lineStyle: { color: "#ef4444", width: 2 },
        areaStyle: { color: "rgba(220, 38, 38, 0.22)" },
        data: chartOverlays.expiryPayoff ? negSeries : [],
        z: 3,
      },
      {
        name: "Target (T+0)",
        type: "line",
        showSymbol: false,
        smooth: false,
        lineStyle: { color: "#60a5fa", width: 2, type: "dashed" },
        data: chartOverlays.targetMtm ? tgtSeries : [],
        z: 4,
      },
    ];

    if (chartOverlays.oiOverlay && oiData.length > 0) {
      seriesList.push({
        name: "Total OI",
        type: "bar",
        yAxisIndex: 1,
        barWidth: 6,
        itemStyle: { color: "rgba(148, 163, 184, 0.22)" },
        data: oiData,
        z: 1,
      });
    }

    const currentZoomKey = `${symbol}:${legStructureKey}:${pnlUnit}`;
    const shouldAutoFit =
      !userZoomedRef.current || prevZoomKeyRef.current !== currentZoomKey;

    let dzXStartVal: number | undefined = viewXMin;
    let dzXEndVal: number | undefined = viewXMax;
    let dzXStartPct: number | undefined;
    let dzXEndPct: number | undefined;
    let dzYStartVal: number | undefined = viewYMin;
    let dzYEndVal: number | undefined = viewYMax;
    let dzYStartPct: number | undefined;
    let dzYEndPct: number | undefined;

    if (!shouldAutoFit) {
      const existing = chartRef.current.getOption() as
        | {
            dataZoom?: Array<{
              id?: string;
              startValue?: number;
              endValue?: number;
              start?: number;
              end?: number;
            }>;
          }
        | undefined;
      const dzList = existing?.dataZoom ?? [];
      const xDz = dzList.find((d) => d.id === "payoff-x-inside") ?? dzList[0];
      const yDz = dzList.find((d) => d.id === "payoff-y-inside") ?? dzList[2];
      if (xDz) {
        if (xDz.startValue != null && xDz.endValue != null) {
          dzXStartVal = Number(xDz.startValue);
          dzXEndVal = Number(xDz.endValue);
        } else if (xDz.start != null && xDz.end != null) {
          dzXStartVal = undefined;
          dzXEndVal = undefined;
          dzXStartPct = Number(xDz.start);
          dzXEndPct = Number(xDz.end);
        }
      }
      if (yDz) {
        if (yDz.startValue != null && yDz.endValue != null) {
          dzYStartVal = Number(yDz.startValue);
          dzYEndVal = Number(yDz.endValue);
        } else if (yDz.start != null && yDz.end != null) {
          dzYStartVal = undefined;
          dzYEndVal = undefined;
          dzYStartPct = Number(yDz.start);
          dzYEndPct = Number(yDz.end);
        }
      }
    } else {
      prevZoomKeyRef.current = currentZoomKey;
      userZoomedRef.current = false;
    }

    applyingZoomOptionRef.current = true;
    try {
      chartRef.current.setOption(
        {
          backgroundColor: "#0b0f17",
          animation: false,
          grid: { left: 64, right: chartOverlays.oiOverlay ? 58 : 24, top: 34, bottom: 44 },
          toolbox: {
            right: chartOverlays.oiOverlay ? 62 : 12,
            top: 4,
            itemSize: 13,
            iconStyle: { borderColor: "#94a3b8" },
            emphasis: { iconStyle: { borderColor: "#2dd4bf" } },
            feature: {
              dataZoom: {
                yAxisIndex: "all",
                title: { zoom: "2D Box Zoom", back: "Undo Zoom" },
              },
              restore: { title: "Reset View" },
            },
          },
          dataZoom: [
            {
              type: "inside",
              id: "payoff-x-inside",
              xAxisIndex: 0,
              filterMode: "none",
              ...(dzXStartVal != null && dzXEndVal != null
                ? { startValue: dzXStartVal, endValue: dzXEndVal }
                : { start: dzXStartPct ?? 0, end: dzXEndPct ?? 100 }),
              zoomOnMouseWheel: true,
              moveOnMouseMove: true,
              moveOnMouseWheel: false,
            },
            {
              type: "slider",
              id: "payoff-x-slider",
              xAxisIndex: 0,
              filterMode: "none",
              ...(dzXStartVal != null && dzXEndVal != null
                ? { startValue: dzXStartVal, endValue: dzXEndVal }
                : { start: dzXStartPct ?? 0, end: dzXEndPct ?? 100 }),
              height: 14,
              bottom: 4,
              borderColor: "#1e293b",
              backgroundColor: "#0f172a",
              fillerColor: "rgba(56, 189, 248, 0.16)",
              handleStyle: { color: "#38bdf8", borderColor: "#38bdf8" },
              moveHandleStyle: { color: "#38bdf8" },
              dataBackground: {
                lineStyle: { color: "#334155" },
                areaStyle: { color: "rgba(51, 65, 85, 0.25)" },
              },
              showDetail: false,
            },
            {
              type: "inside",
              id: "payoff-y-inside",
              yAxisIndex: 0,
              filterMode: "none",
              ...(dzYStartVal != null && dzYEndVal != null
                ? { startValue: dzYStartVal, endValue: dzYEndVal }
                : { start: dzYStartPct ?? 0, end: dzYEndPct ?? 100 }),
              zoomOnMouseWheel: "shift",
              moveOnMouseMove: true,
              moveOnMouseWheel: false,
            },
          ],
        tooltip: {
          ...DARK_TOOLTIP_STYLE,
          trigger: "axis",
          axisPointer: {
            type: "cross",
            lineStyle: { color: "#64748b", type: "dashed" },
            crossStyle: { color: "#64748b" },
            label: { backgroundColor: "#1e293b", color: "#f8fafc" },
          },
          formatter: (params: unknown) => {
            const arr = Array.isArray(params) ? params : [];
            if (arr.length === 0) return "";
            const first = arr[0] as { axisValue?: number; dataIndex?: number };
            const hoverSpot = Number(first.axisValue ?? effectiveSpot);
            const pt = evaluation.points.reduce((best, p) =>
              Math.abs(p.spot - hoverSpot) < Math.abs(best.spot - hoverSpot) ? p : best
            );
            const expInr = pt?.expiry_pnl ?? 0;
            const tgtInr = pt?.target_pnl ?? 0;
            const pctMove = ((hoverSpot - effectiveSpot) / effectiveSpot) * 100;
            const sigmaDist = (hoverSpot - effectiveSpot) / oneSdWidth;

            // Exact black-76 delta at hovered spot
            let hoverDelta = 0;
            for (const leg of activeQuantLegs) {
              const sQty = leg.lots * leg.lot_size * (leg.side === "BUY" ? 1 : -1);
              if (leg.option_type === "FUT") {
                hoverDelta += sQty;
              } else {
                const tBase = timeToExpiryYears(baseDtIso, leg.expiry);
                const tEval = timeToExpiryYears(targetDtIso, leg.expiry);
                const basis = (leg.forward_at_base ?? effectiveSpot) - effectiveSpot;
                const bScale = tBase > 1e-9 ? tEval / tBase : 0;
                const fwd = Math.max(hoverSpot + basis * bScale, 0.01);
                const g = greeksBlack76Scalar(
                  fwd,
                  leg.strike ?? hoverSpot,
                  tEval,
                  Math.max(normalizeEntryIv(leg.entry_iv) + ivDelta, 0.005),
                  leg.option_type,
                  0.0
                );
                hoverDelta += sQty * g.delta;
              }
            }

            const roiExp =
              totalMargin > 0
                ? ` (${((expInr / totalMargin) * 100).toFixed(2)}%)`
                : "";
            const roiTgt =
              totalMargin > 0
                ? ` (${((tgtInr / totalMargin) * 100).toFixed(2)}%)`
                : "";

            return [
              `<div style="font-family:ui-monospace,monospace;min-width:190px">`,
              `<div style="display:flex;justify-content:space-between;font-weight:700;margin-bottom:4px;border-bottom:1px solid #334155;padding-bottom:3px">`,
              `<span>Spot: ${Math.round(hoverSpot).toLocaleString("en-IN")}</span>`,
              `<span style="color:${pctMove >= 0 ? "#4ade80" : "#f87171"}">${pctMove >= 0 ? "+" : ""}${pctMove.toFixed(2)}% (${sigmaDist >= 0 ? "+" : ""}${sigmaDist.toFixed(2)}σ)</span>`,
              `</div>`,
              `<div style="display:flex;justify-content:space-between;margin:2px 0">`,
              `<span style="color:#94a3b8">On Expiry:</span>`,
              `<span style="font-weight:700;color:${expInr >= 0 ? "#4ade80" : "#f87171"}">${formatPnl(expInr, pnlUnit, primaryLotSize, { signed: true })}${roiExp}</span>`,
              `</div>`,
              `<div style="display:flex;justify-content:space-between;margin:2px 0">`,
              `<span style="color:#94a3b8">Target MTM:</span>`,
              `<span style="font-weight:700;color:#60a5fa">${formatPnl(tgtInr, pnlUnit, primaryLotSize, { signed: true })}${roiTgt}</span>`,
              `</div>`,
              `<div style="display:flex;justify-content:space-between;margin-top:3px;border-top:1px solid #1e293b;padding-top:3px">`,
              `<span style="color:#94a3b8">Projected Δ:</span>`,
              `<span style="color:#e2e8f0">${hoverDelta.toFixed(1)}</span>`,
              `</div>`,
              `<div style="margin-top:4px;font-size:10px;color:#64748b">Right-click chart to pin Target Spot or add strike</div>`,
              `</div>`,
            ].join("");
          },
        },
        xAxis: {
          type: "value",
          min: xMin,
          max: xMax,
          axisLine: { lineStyle: { color: "#334155" } },
          axisLabel: {
            color: "#94a3b8",
            fontSize: 11,
            formatter: (v: number) => Math.round(v).toString(),
          },
          splitLine: { lineStyle: { color: "#1e293b", type: "dashed" } },
        },
        yAxis: [
          {
            type: "value",
            axisLine: { lineStyle: { color: "#334155" } },
            axisLabel: {
              color: "#94a3b8",
              fontSize: 11,
              formatter: (v: number) =>
                pnlUnit === "POINTS"
                  ? `${Math.round(v)}p`
                  : Math.abs(v) >= 1000
                  ? `${(v / 1000).toFixed(0)}k`
                  : `${Math.round(v)}`,
            },
            splitLine: { lineStyle: { color: "#1e293b" } },
          },
          {
            type: "value",
            show: chartOverlays.oiOverlay,
            splitLine: { show: false },
            axisLabel: {
              color: "#64748b",
              fontSize: 11,
              formatter: (v: number) => formatCompactOi(v),
            },
          },
        ],
          series: seriesList,
        },
        true
      );
    } finally {
      applyingZoomOptionRef.current = false;
    }
  }, [
    rightTab,
    symbol,
    legStructureKey,
    activeOpenLegs.length,
    realizedPnl,
    spot,
    effectiveSpot,
    evaluation,
    splitSeries,
    chartOverlays,
    whatIf,
    pnlUnit,
    primaryLotSize,
    margin,
    strikes,
    rowsByStrike,
    quantLegs,
    baseDtIso,
    clampedTargetDtIso,
    zoomResetSeq,
  ]);

  // Sub-tab ECharts lifecycle & rendering (Strategy MTM, OI Profile, Rolling Straddle)
  useEffect(() => {
    const isSubChart =
      rightTab === "strategy" ||
      rightTab === "oi" ||
      rightTab === "rolling_straddle";
    if (!isSubChart) {
      if (subChartRef.current) {
        subChartRef.current.dispose();
        subChartRef.current = null;
      }
      return;
    }
    if (!subChartElRef.current) return;
    const chart =
      subChartRef.current ??
      echarts.init(subChartElRef.current, undefined, { renderer: "canvas" });
    subChartRef.current = chart;
    const onResize = () => chart.resize();
    window.addEventListener("resize", onResize);
    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => chart.resize())
        : null;
    ro?.observe(subChartElRef.current);
    return () => {
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
    };
  }, [rightTab]);

  useEffect(() => {
    if (!subChartRef.current) return;

    if (rightTab === "strategy") {
      const pts = strategyMtm?.points ?? [];
      if (pts.length === 0) {
        subChartRef.current.clear();
        return;
      }
      const xTimes = pts.map((p) => p.timestamp_ist.slice(11, 16));
      const unitScale =
        pnlUnit === "POINTS" && primaryLotSize > 0 ? 1 / primaryLotSize : 1;
      subChartRef.current.setOption(
        {
          backgroundColor: "#0b0f17",
          animation: false,
          grid: { left: 58, right: 54, top: 56, bottom: 42 },
          toolbox: {
            right: 8,
            top: 2,
            itemSize: 12,
            iconStyle: { borderColor: "#94a3b8" },
            emphasis: { iconStyle: { borderColor: "#2dd4bf" } },
            feature: {
              dataZoom: { yAxisIndex: "all", title: { zoom: "2D Box Zoom", back: "Undo Zoom" } },
              restore: { title: "Reset View" },
            },
          },
          dataZoom: [
            { type: "inside", xAxisIndex: 0, filterMode: "none", zoomOnMouseWheel: true, moveOnMouseMove: true },
            {
              type: "slider",
              xAxisIndex: 0,
              filterMode: "none",
              height: 12,
              bottom: 4,
              borderColor: "#1e293b",
              backgroundColor: "#0f172a",
              fillerColor: "rgba(56, 189, 248, 0.16)",
              showDetail: false,
            },
            { type: "inside", yAxisIndex: [0, 1], filterMode: "none", zoomOnMouseWheel: "shift", moveOnMouseMove: true },
          ],
          tooltip: { ...DARK_TOOLTIP_STYLE, trigger: "axis" },
          legend: {
            ...CHART_LEGEND,
            textStyle: { color: "#94a3b8", fontSize: 11 },
          },
          xAxis: {
            type: "category",
            data: xTimes,
            axisLabel: { color: "#94a3b8", fontSize: 11 },
            axisLine: { lineStyle: { color: "#334155" } },
          },
          yAxis: [
            {
              type: "value",
              name: pnlUnit === "POINTS" ? "MTM (Pts)" : "MTM ₹",
              nameTextStyle: { color: "#94a3b8", fontSize: 11 },
              axisLabel: { color: "#94a3b8", fontSize: 11 },
              splitLine: { lineStyle: { color: "#1e293b" } },
            },
            {
              type: "value",
              name: "Spot",
              scale: true,
              nameTextStyle: { color: "#64748b", fontSize: 11 },
              axisLabel: { color: "#64748b", fontSize: 11 },
              splitLine: { show: false },
            },
          ],
          series: [
            {
              name: pnlUnit === "POINTS" ? "Intraday MTM (Pts)" : "Intraday MTM",
              type: "line",
              showSymbol: false,
              itemStyle: { color: "#22c55e" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#22c55e", width: 2 },
              areaStyle: { color: "rgba(34, 197, 94, 0.16)" },
              data: pts.map((p) => Math.round(p.mtm_pnl * unitScale * 100) / 100),
            },
            {
              name: `${symbol} Spot`,
              type: "line",
              yAxisIndex: 1,
              showSymbol: false,
              itemStyle: { color: "#94a3b8" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#94a3b8", width: 1.5, type: "dashed" },
              data: pts.map((p) => p.spot),
            },
          ],
        },
        true
      );
    } else if (rightTab === "oi") {
      const pts = oiProfile?.points ?? [];
      if (pts.length === 0) {
        subChartRef.current.clear();
        return;
      }
      const refSpot = oiProfile?.spot && oiProfile.spot > 0 ? oiProfile.spot : effectiveSpot;
      const atmLabel =
        refSpot > 0
          ? String(
              pts.reduce((best, p) =>
                Math.abs(p.strike - refSpot) < Math.abs(best.strike - refSpot) ? p : best
              ).strike
            )
          : null;
      subChartRef.current.setOption(
        {
          backgroundColor: "#0b0f17",
          animation: false,
          grid: { left: 56, right: 20, top: 56, bottom: 38 },
          toolbox: {
            right: 8,
            top: 2,
            itemSize: 12,
            iconStyle: { borderColor: "#94a3b8" },
            emphasis: { iconStyle: { borderColor: "#2dd4bf" } },
            feature: {
              dataZoom: { yAxisIndex: "all", title: { zoom: "2D Box Zoom", back: "Undo Zoom" } },
              restore: { title: "Reset View" },
            },
          },
          dataZoom: [
            { type: "inside", xAxisIndex: 0, filterMode: "none", zoomOnMouseWheel: true, moveOnMouseMove: true },
            {
              type: "slider",
              xAxisIndex: 0,
              filterMode: "none",
              height: 12,
              bottom: 4,
              borderColor: "#1e293b",
              backgroundColor: "#0f172a",
              fillerColor: "rgba(56, 189, 248, 0.16)",
              showDetail: false,
            },
            { type: "inside", yAxisIndex: 0, filterMode: "none", zoomOnMouseWheel: "shift", moveOnMouseMove: true },
          ],
          tooltip: { ...DARK_TOOLTIP_STYLE, trigger: "axis" },
          legend: {
            ...CHART_LEGEND,
            textStyle: { color: "#94a3b8", fontSize: 11 },
          },
          xAxis: {
            type: "category",
            data: pts.map((p) => String(p.strike)),
            axisLabel: { color: "#94a3b8", fontSize: 11 },
            axisLine: { lineStyle: { color: "#334155" } },
          },
          yAxis: {
            type: "value",
            axisLabel: {
              color: "#94a3b8",
              fontSize: 11,
              formatter: (v: number) => formatCompactOi(v),
            },
            splitLine: { lineStyle: { color: "#1e293b" } },
          },
          series: [
            {
              name: oiMetricMode === "oi" ? "Call OI" : "Call OI Chg",
              type: "bar",
              itemStyle: { color: "#ef4444" },
              data: pts.map((p) =>
                oiMetricMode === "oi" ? p.ce_oi : p.ce_oi_change
              ),
              ...(atmLabel
                ? {
                    markLine: {
                      symbol: ["none", "none"],
                      silent: true,
                      data: [
                        {
                          xAxis: atmLabel,
                          lineStyle: { color: "#e2e8f0", type: "dashed", width: 1.2 },
                          label: {
                            show: true,
                            position: "insideEndTop",
                            formatter: `Spot ${Math.round(refSpot)}`,
                            color: "#f8fafc",
                            fontSize: 11,
                          },
                        },
                      ],
                    },
                  }
                : {}),
            },
            {
              name: oiMetricMode === "oi" ? "Put OI" : "Put OI Chg",
              type: "bar",
              itemStyle: { color: "#22c55e" },
              data: pts.map((p) =>
                oiMetricMode === "oi" ? p.pe_oi : p.pe_oi_change
              ),
            },
          ],
        },
        true
      );
    } else if (rightTab === "rolling_straddle") {
      const pts = rollingStraddle?.points ?? [];
      if (pts.length === 0) {
        subChartRef.current.clear();
        return;
      }
      subChartRef.current.setOption(
        {
          backgroundColor: "#0b0f17",
          animation: false,
          grid: { left: 54, right: 56, top: 56, bottom: 42 },
          toolbox: {
            right: 8,
            top: 2,
            itemSize: 12,
            iconStyle: { borderColor: "#94a3b8" },
            emphasis: { iconStyle: { borderColor: "#2dd4bf" } },
            feature: {
              dataZoom: { yAxisIndex: "all", title: { zoom: "2D Box Zoom", back: "Undo Zoom" } },
              restore: { title: "Reset View" },
            },
          },
          dataZoom: [
            { type: "inside", xAxisIndex: 0, filterMode: "none", zoomOnMouseWheel: true, moveOnMouseMove: true },
            {
              type: "slider",
              xAxisIndex: 0,
              filterMode: "none",
              height: 12,
              bottom: 4,
              borderColor: "#1e293b",
              backgroundColor: "#0f172a",
              fillerColor: "rgba(56, 189, 248, 0.16)",
              showDetail: false,
            },
            { type: "inside", yAxisIndex: [0, 1], filterMode: "none", zoomOnMouseWheel: "shift", moveOnMouseMove: true },
          ],
          tooltip: { ...DARK_TOOLTIP_STYLE, trigger: "axis" },
          legend: {
            ...CHART_LEGEND,
            textStyle: { color: "#94a3b8", fontSize: 11 },
          },
          xAxis: {
            type: "category",
            data: pts.map((p) => p.timestamp_ist.slice(11, 16)),
            axisLabel: { color: "#94a3b8", fontSize: 11 },
            axisLine: { lineStyle: { color: "#334155" } },
          },
          yAxis: [
            {
              type: "value",
              name: "Straddle Prem",
              scale: true,
              nameTextStyle: { color: "#60a5fa", fontSize: 11 },
              axisLabel: { color: "#94a3b8", fontSize: 11 },
              splitLine: { lineStyle: { color: "#1e293b" } },
            },
            {
              type: "value",
              name: "Spot",
              scale: true,
              nameTextStyle: { color: "#94a3b8", fontSize: 11 },
              axisLabel: { color: "#64748b", fontSize: 11 },
              splitLine: { show: false },
            },
          ],
          series: [
            {
              name: "Combined Straddle",
              type: "line",
              showSymbol: false,
              itemStyle: { color: "#3b82f6" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#3b82f6", width: 2 },
              data: pts.map((p) => p.straddle_premium),
            },
            {
              name: "VWAP",
              type: "line",
              showSymbol: false,
              itemStyle: { color: "#f59e0b" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#f59e0b", width: 1.5, type: "dotted" },
              data: pts.map((p) => p.vwap),
            },
            {
              name: `${symbol} Spot`,
              type: "line",
              yAxisIndex: 1,
              showSymbol: false,
              itemStyle: { color: "#94a3b8" }, // the dot in the legend and the tooltip
              lineStyle: { color: "#94a3b8", width: 1.3, type: "dashed" },
              data: pts.map((p) => p.spot),
            },
          ],
        },
        true
      );
    }
  }, [
    rightTab,
    strategyMtm,
    oiProfile,
    oiMetricMode,
    rollingStraddle,
    symbol,
    pnlUnit,
    primaryLotSize,
  ]);

  const handleChartContextMenu = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!chartRef.current || !chartElRef.current || spot <= 0) return;
    e.preventDefault();
    const rect = chartElRef.current.getBoundingClientRect();
    const px = e.clientX - rect.left;
    const py = e.clientY - rect.top;
    const coord = chartRef.current.convertFromPixel({ seriesIndex: 0 }, [px, py]);
    if (!Array.isArray(coord) || !Number.isFinite(coord[0])) return;
    const spotAtCursor = Math.round(coord[0]);
    const nearestStrike =
      strikes.length > 0
        ? strikes.reduce(
            (best, s) =>
              Math.abs(s - spotAtCursor) < Math.abs(best - spotAtCursor) ? s : best,
            strikes[0]
          )
        : null;
    setChartMenu({
      x: Math.min(window.innerWidth - 250, Math.max(12, e.clientX)),
      y: Math.min(window.innerHeight - 255, Math.max(12, e.clientY)),
      spotAtCursor,
      nearestStrike,
    });
  };

  const handleQuickAddFromChart = (
    optionType: "CE" | "PE",
    side: OptionSide,
    strike: number
  ) => {
    const row = rowsByStrike[strike];
    const expiry = selectedChainExpiry;
    if (!row || !expiry) return;
    const price = optionType === "CE" ? row.ce_ltp : row.pe_ltp;
    const iv = optionType === "CE" ? row.ce_iv : row.pe_iv;
    addLeg({
      leg_id: crypto.randomUUID(),
      contract_id: `${exchange}:${symbol}:${expiry}:${strike}:${optionType}`,
      symbol,
      exchange,
      expiry,
      strike,
      option_type: optionType,
      side,
      lots: defaultLots,
      lot_size: lotSize || 65,
      entry_price: price,
      entry_iv: quoteIvToDecimal(iv, 0.14),
      enabled: true,
      status: "OPEN",
      target_price: null,
      stop_loss_price: null,
      trailing_jump: null,
    });
    setChartMenu(null);
  };

  const pnlNow = bookPnl(effectiveLegs, realizedPnl, activeLegQuotes);

  return (
    <section className="flex h-full min-h-0 flex-col overflow-hidden bg-[#111827]">
      {/* StockMock Right Panel Header Tabs + Overlays */}
      <div className="terminal-scroll flex shrink-0 flex-nowrap items-center justify-between gap-1.5 overflow-x-auto whitespace-nowrap border-b border-slate-800 bg-[#0e1523] px-2 py-1">
        <div className="flex shrink-0 flex-nowrap items-center gap-0.5 rounded border border-slate-800 bg-slate-950/80 p-0.5 text-[11px]">
          {TABS.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              onClick={() => setRightTab(id)}
              className={`inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium transition-colors ${
                rightTab === id
                  ? "bg-blue-600/25 text-blue-200 shadow-sm ring-1 ring-blue-500/40"
                  : "text-slate-400 hover:bg-slate-800/80 hover:text-slate-200"
              }`}
            >
              <Icon className="h-3 w-3" />
              {label}
            </button>
          ))}
        </div>

        <div className="flex shrink-0 flex-nowrap items-center gap-1 text-[11px]">
          {rightTab === "graph" && (
            <>
              <button
                type="button"
                onClick={() => toggleChartOverlay("targetMtm")}
                className={`shrink-0 rounded border px-1.5 py-0.5 font-medium ${
                  chartOverlays.targetMtm
                    ? "border-blue-500/50 bg-blue-500/15 text-blue-300"
                    : "border-slate-700 bg-slate-900 text-slate-400"
                }`}
              >
                T+0
              </button>
              <button
                type="button"
                onClick={() => toggleChartOverlay("sdBands")}
                className={`shrink-0 rounded border px-1.5 py-0.5 font-medium ${
                  chartOverlays.sdBands
                    ? "border-indigo-500/50 bg-indigo-500/15 text-indigo-300"
                    : "border-slate-700 bg-slate-900 text-slate-400"
                }`}
              >
                ±1σ/2σ
              </button>
              <button
                type="button"
                onClick={() => toggleChartOverlay("oiOverlay")}
                className={`shrink-0 rounded border px-1.5 py-0.5 font-medium ${
                  chartOverlays.oiOverlay
                    ? "border-slate-500 bg-slate-700/60 text-slate-100"
                    : "border-slate-700 bg-slate-900 text-slate-400"
                }`}
              >
                OI Bars
              </button>
            </>
          )}

          {rightTab === "oi" && (
            <div className="flex shrink-0 items-center rounded border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => setOiMetricMode("oi")}
                className={`rounded px-1.5 py-0.5 font-semibold ${
                  oiMetricMode === "oi"
                    ? "bg-slate-700 text-white"
                    : "text-slate-400"
                }`}
              >
                Total OI
              </button>
              <button
                type="button"
                onClick={() => setOiMetricMode("oi_change")}
                className={`rounded px-1.5 py-0.5 font-semibold ${
                  oiMetricMode === "oi_change"
                    ? "bg-slate-700 text-white"
                    : "text-slate-400"
                }`}
              >
                OI Chg
              </button>
            </div>
          )}

          <button
            type="button"
            onClick={togglePnlUnit}
            className="shrink-0 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-slate-200 hover:border-slate-600 hover:text-white"
            title="Switch payoff units between ₹ INR and points"
          >
            {pnlUnit === "INR" ? "₹ INR" : "Pts"}
          </button>
        </div>
      </div>

      {/* Metrics Summary Ribbon */}
      <MetricsRibbon
        evaluation={evaluation}
        margin={margin}
        isLoadingMargin={isLoadingMargin}
        includeCharges={includeCharges}
        onToggleCharges={toggleIncludeCharges}
        realizedPnl={realizedPnl}
        pnlUnit={pnlUnit}
        primaryLotSize={primaryLotSize}
        hasOpenLegs={activeOpenLegs.length > 0 && spot > 0}
        livePnl={pnlNow.total}
        unpriced={pnlNow.unpriced}
        isWhatIf={whatIf.spotPinned || whatIf.timePinned || whatIf.ivShiftPct !== 0}
      />
      {effectiveLegs.length < legs.length && (
        <p className="shrink-0 border-b border-slate-800 bg-amber-950/40 px-2.5 py-1 text-[11px] text-amber-200">
          Only {symbol} legs are drawn here. {legs.length - effectiveLegs.length} leg(s) of another
          index or stock are left out.
        </p>
      )}

      {/* Main Content Area */}
      {rightTab === "graph" && (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <div
            className="relative min-h-[120px] w-full flex-1 bg-[#0b0f17]"
            onContextMenu={handleChartContextMenu}
          >
            <div ref={chartElRef} className="h-full w-full" />
            {((activeOpenLegs.length === 0 && realizedPnl === 0) || spot <= 0) && (
              <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-[#0b0f17]/90 px-6 text-center">
                <LineChart className="h-7 w-7 text-slate-600" />
                <p className="max-w-md text-xs text-slate-300">
                  {spot <= 0
                    ? `There is no ${symbol} price right now, so there is nothing to draw.`
                    : "Add an option or futures leg from the Option Chain or choose a Strategy Preset above to view your live payoff diagram."}
                </p>
                {spot <= 0 && (
                  <div className="mt-1 flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setActiveDrawer("dhan")}
                      className="rounded border border-blue-500/40 bg-blue-600/20 px-2.5 py-1 text-[11px] font-semibold text-blue-200 hover:bg-blue-600/30"
                    >
                      Connect Dhan API
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>

          {spot > 0 && <WhatIfControls
            spot={effectiveSpot}
            targetSpot={effectiveTargetSpot}
            targetDatetimeIso={clampedTargetDtIso}
            baseDatetimeIso={asOfIso}
            nearestExpiry={nearestExpiry}
            ivShiftPct={whatIf.ivShiftPct}
            onChangeTargetSpot={(nextSpot) => setWhatIf({ targetSpot: nextSpot })}
            onChangeTargetDatetime={(nextIso) =>
              setWhatIf({ targetDatetimeIso: nextIso })
            }
            onChangeIvShift={(nextIvPct) => setWhatIf({ ivShiftPct: nextIvPct })}
            onReset={() => resetWhatIf(effectiveSpot, baseDtIso)}
          />}
        </div>
      )}

      {(rightTab === "strategy" ||
        rightTab === "oi" ||
        rightTab === "rolling_straddle") && (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-[#0b0f17]">
          <div className="flex items-center justify-between border-b border-slate-800/80 px-3 py-1.5 text-[11px] text-slate-400">
            <div className="flex items-center gap-3">
              {rightTab === "strategy" && (
                <span>
                  Intraday Strategy MTM ({formatDay(tradeDateStr)}) · recorded 1-minute prices
                </span>
              )}
              {rightTab === "oi" && (
                <span>
                  OI Distribution · PCR:{" "}
                  <strong className="text-slate-200">
                    {showPrice(oiProfile?.pcr ?? marketPcr)}
                  </strong>{" "}
                  · Max Pain:{" "}
                  <strong className="text-slate-200">
                    {(oiProfile?.max_pain ?? marketMaxPain) || NO_PRICE}
                  </strong>
                </span>
              )}
              {rightTab === "rolling_straddle" && (
                <span>
                  ATM Rolling Straddle + VWAP ({formatDay(tradeDateStr)}) · recorded 1-minute prices
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={() => void loadSubTabData()}
              disabled={subLoading}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-medium text-slate-300 hover:text-white disabled:opacity-50"
            >
              <RefreshCw
                className={`h-3 w-3 ${subLoading ? "animate-spin" : ""}`}
              />
              Refresh
            </button>
          </div>

          <div className="relative min-h-[160px] w-full flex-1">
            <div ref={subChartElRef} className="h-full w-full" />
            {subError && (
              <div className="absolute inset-0 flex items-center justify-center bg-[#0b0f17]/90 px-4 text-xs text-rose-300">
                {subError}
              </div>
            )}
            {!subError &&
              ((rightTab === "strategy" && (strategyMtm?.points.length ?? 0) === 0) ||
                (rightTab === "oi" && (oiProfile?.points.length ?? 0) === 0) ||
                (rightTab === "rolling_straddle" &&
                  (rollingStraddle?.points.length ?? 0) === 0)) && (
                <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-[#0b0f17]/90 px-6 text-center text-xs text-slate-400">
                  <p>
                    {subLoading
                      ? "Loading chart data…"
                      : rightTab === "oi"
                      ? "No open interest is available for this expiry right now."
                      : rightTab === "strategy" && activeOpenLegs.length === 0
                      ? "Add active legs in Strategy Builder to view intraday MTM curve."
                      : "No 1-minute prices are stored for these contracts on this day. Download them from Dhan to draw this chart."}
                  </p>
                  {!subLoading &&
                    rightTab !== "oi" &&
                    !(rightTab === "strategy" && activeOpenLegs.length === 0) && (
                    <button
                      type="button"
                      onClick={() =>
                        openIngestPrompt({
                          symbol,
                          fromDate: tradeDateStr,
                          toDate: tradeDateStr,
                          reason: `No 1-minute data cached for ${symbol} on ${tradeDateStr}. Download historical candles from DhanHQ?`,
                        })
                      }
                      className="rounded border border-blue-500/40 bg-blue-600/20 px-2.5 py-1 text-[11px] font-semibold text-blue-200 hover:bg-blue-600/30"
                    >
                      Download {tradeDateStr} History
                    </button>
                  )}
                </div>
              )}
          </div>
        </div>
      )}

      {rightTab === "table" && (
        <div className="terminal-scroll min-h-0 flex-1 overflow-auto bg-[#0b0f17]">
          {payoffTableRows.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-400">
              Add active legs on a live/historical chain to generate the Spot vs
              Expiry/Target P&amp;L grid.
            </div>
          ) : (
            <table className="w-full border-collapse text-xs">
              <thead className="sticky top-0 bg-[#0e1523] text-[11px] uppercase tracking-wider text-slate-400">
                <tr className="border-b border-slate-800">
                  <th className="px-3 py-2 text-left">Spot Level</th>
                  <th className="px-3 py-2 text-right">% Move</th>
                  <th className="px-3 py-2 text-right">Target MTM</th>
                  <th className="px-3 py-2 text-right">Expiry P&amp;L</th>
                  <th className="px-3 py-2 text-right">Target Δ</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70 whitespace-nowrap font-mono">
                {payoffTableRows.map((row) => (
                  <tr
                    key={row.spot}
                    className={
                      row.isCurrentSpot
                        ? "bg-amber-500/15 font-semibold"
                        : row.isBreakeven
                        ? "bg-blue-500/10"
                        : "hover:bg-slate-800/40"
                    }
                  >
                    <td className="px-3 py-1.5 text-slate-100">
                      {row.spot.toLocaleString("en-IN")}
                      {row.isCurrentSpot && (
                        <span className="ml-1.5 rounded bg-amber-500/25 px-1 text-[11px] text-amber-300">
                          SPOT
                        </span>
                      )}
                      {row.isBreakeven && (
                        <span className="ml-1.5 rounded bg-blue-500/25 px-1 text-[11px] text-blue-300">
                          BE
                        </span>
                      )}
                    </td>
                    <td
                      className={`px-3 py-1.5 text-right ${
                        row.pctChange > 0
                          ? "text-emerald-400"
                          : row.pctChange < 0
                          ? "text-rose-400"
                          : "text-slate-400"
                      }`}
                    >
                      {row.pctChange >= 0 ? "+" : ""}
                      {row.pctChange.toFixed(2)}%
                    </td>
                    <td
                      className={`px-3 py-1.5 text-right ${
                        row.targetPnl >= 0 ? "text-blue-300" : "text-rose-300"
                      }`}
                    >
                      {formatPnl(row.targetPnl, pnlUnit, primaryLotSize, {
                        signed: true,
                      })}
                    </td>
                    <td
                      className={`px-3 py-1.5 text-right font-semibold ${
                        row.expiryPnl >= 0
                          ? "text-emerald-400"
                          : "text-rose-400"
                      }`}
                    >
                      {formatPnl(row.expiryPnl, pnlUnit, primaryLotSize, {
                        signed: true,
                      })}
                    </td>
                    <td className="px-3 py-1.5 text-right text-slate-300">
                      {row.targetDelta.toFixed(1)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {rightTab === "drill" && (
        <CrashDrill legs={spot > 0 ? activeOpenLegs : []} spot={effectiveSpot} asOf={baseDtIso} symbol={symbol} />
      )}

      {rightTab === "greeks" && (
        <div className="terminal-scroll min-h-0 flex-1 overflow-auto bg-[#0b0f17]">
          {!greeksBreakdown || greeksBreakdown.rows.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-400">
              No active open legs to compute per-leg Black-76 Greeks.
            </div>
          ) : (
            <table className="w-full border-collapse text-xs">
              <thead className="sticky top-0 bg-[#0e1523] text-[11px] uppercase tracking-wider text-slate-400">
                <tr className="border-b border-slate-800">
                  <th className="px-3 py-2 text-left">Leg</th>
                  <th className="px-2 py-2 text-right">Qty</th>
                  <th className="px-2 py-2 text-right">IV%</th>
                  <th className="px-2 py-2 text-right">Unit Δ</th>
                  <th className="px-2 py-2 text-right">Pos Δ</th>
                  <th className="px-2 py-2 text-right">Pos Θ</th>
                  <th className="px-2 py-2 text-right">Pos Γ</th>
                  <th className="px-3 py-2 text-right">Pos ν</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70 font-mono">
                {greeksBreakdown.rows.map((r) => (
                  <tr key={r.legId} className="hover:bg-slate-800/40">
                    <td className="whitespace-nowrap px-3 py-1.5 font-sans">
                      <span
                        className={`mr-1.5 inline-block rounded px-1 text-[11px] font-bold ${
                          r.side === "BUY"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : "bg-rose-500/20 text-rose-300"
                        }`}
                      >
                        {r.side[0]}
                      </span>
                      <span className="font-medium text-slate-100">{r.label}</span>
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-300">
                      {r.effectiveQty}
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-300">
                      {r.ivPct.toFixed(1)}%
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-400">
                      {r.unitDelta.toFixed(2)}
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-100">
                      {r.posDelta.toFixed(1)}
                    </td>
                    <td
                      className={`px-2 py-1.5 text-right ${
                        r.posTheta >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {r.posTheta >= 0 ? "+" : ""}
                      {r.posTheta.toFixed(0)}
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-300">
                      {r.posGamma.toFixed(4)}
                    </td>
                    <td className="px-3 py-1.5 text-right text-slate-300">
                      {r.posVega.toFixed(0)}
                    </td>
                  </tr>
                ))}
                <tr className="border-t-2 border-slate-700 bg-[#0e1523] font-bold">
                  <td className="px-3 py-2 font-sans text-slate-200" colSpan={4}>
                    Portfolio Net Greeks
                  </td>
                  <td className="px-2 py-2 text-right text-slate-100">
                    {greeksBreakdown.totals.delta.toFixed(1)}
                  </td>
                  <td
                    className={`px-2 py-2 text-right ${
                      greeksBreakdown.totals.theta >= 0
                        ? "text-emerald-400"
                        : "text-rose-400"
                    }`}
                  >
                    {greeksBreakdown.totals.theta >= 0 ? "+" : ""}
                    {greeksBreakdown.totals.theta.toFixed(0)}
                  </td>
                  <td className="px-2 py-2 text-right text-slate-100">
                    {greeksBreakdown.totals.gamma.toFixed(4)}
                  </td>
                  <td className="px-3 py-2 text-right text-slate-100">
                    {greeksBreakdown.totals.vega.toFixed(0)}
                  </td>
                </tr>
              </tbody>
            </table>
          )}
        </div>
      )}

      {/* Right-Click Chart Context Modal */}
      {chartMenu && (
        <div
          className="pop-enter fixed z-50 w-60 rounded-lg border border-slate-700 bg-[#0f172a] p-1.5 text-xs text-slate-200 shadow-2xl"
          style={{ left: chartMenu.x, top: chartMenu.y }}
          onClick={(e) => e.stopPropagation()}
        >
          <div className="border-b border-slate-800 px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Chart Action @ {chartMenu.spotAtCursor.toLocaleString("en-IN")}
          </div>
          <button
            type="button"
            onClick={() => {
              setWhatIf({ targetSpot: chartMenu.spotAtCursor });
              setChartMenu(null);
            }}
            className="mt-1 flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-slate-800 hover:text-white"
          >
            <Crosshair className="h-3.5 w-3.5 text-blue-400" />
            Pin Target Spot = {chartMenu.spotAtCursor.toLocaleString("en-IN")}
          </button>

          {chartMenu.nearestStrike !== null &&
            rowsByStrike[chartMenu.nearestStrike] && (
              <div className="mt-1 border-t border-slate-800 pt-1">
                <div className="px-2 py-0.5 text-[11px] text-slate-400">
                  Nearest Strike: {chartMenu.nearestStrike} ({selectedChainExpiry})
                </div>
                {(
                  [
                    { ot: "CE" as const, side: "BUY" as const },
                    { ot: "CE" as const, side: "SELL" as const },
                    { ot: "PE" as const, side: "BUY" as const },
                    { ot: "PE" as const, side: "SELL" as const },
                  ] as const
                ).map((item) => (
                  <button
                    key={`${item.ot}-${item.side}`}
                    type="button"
                    onClick={() =>
                      handleQuickAddFromChart(
                        item.ot,
                        item.side,
                        chartMenu.nearestStrike!
                      )
                    }
                    className="flex w-full items-center justify-between rounded px-2 py-1 text-left hover:bg-slate-800"
                  >
                    <span className="inline-flex items-center gap-1.5">
                      <PlusCircle className="h-3 w-3 text-slate-400" />
                      <span
                        className={
                          item.side === "BUY"
                            ? "font-semibold text-emerald-400"
                            : "font-semibold text-rose-400"
                        }
                      >
                        {item.side}
                      </span>{" "}
                      {chartMenu.nearestStrike} {item.ot}
                    </span>
                    <span className="font-mono text-[11px] text-slate-400">
                      ₹
                      {(item.ot === "CE"
                        ? rowsByStrike[chartMenu.nearestStrike!]!.ce_ltp
                        : rowsByStrike[chartMenu.nearestStrike!]!.pe_ltp
                      ).toFixed(1)}
                    </span>
                  </button>
                ))}
              </div>
            )}
        </div>
      )}
    </section>
  );
}
