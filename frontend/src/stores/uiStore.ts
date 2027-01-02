import { create } from "zustand";
import type { AtmBasis } from "@/lib/atm";
import type { MarketSymbol } from "@/lib/api/types";

export type ThemeMode = "dark";
export type PnlUnit = "INR" | "POINTS";
export type DisplayQtyMode = "lots" | "qty";
export type StrikeWindow = 15 | 25 | 999;
export type ActiveDrawer = null | "dhan" | "ingest" | "admin" | "alerts";
export type NavMode = "home" | "intraday" | "strategies" | "stocks" | "backtest" | "simulator" | "builder" | "portfolio" | "option_chain" | "charts" | "automation" | "journal" | "accounts";
export type PayoffRightTab =
  | "graph"
  | "strategy"
  | "oi"
  | "rolling_straddle"
  | "table"
  | "greeks"
  | "drill";
export type ChartsSubTab = "rolling_straddle" | "oi_profile" | "iv_skew";

/** Portfolio shows the saved strategies, or every order in the order it was given. */
export type PortfolioView = "strategies" | "orders";

/** What the order view of Portfolio shows. Other pages set it before they open it. */
export interface OrdersView {
  tab: "orders" | "dhan";
  /** A saved strategy, or "intraday", "dhan" or "none". */
  strategy: string | null;
}

export interface IngestPromptContext {
  symbol: MarketSymbol;
  fromDate: string;
  toDate: string;
  reason: string;
}

export interface ChartOverlaysState {
  expiryPayoff: boolean;
  targetMtm: boolean;
  sdBands: boolean;
  oiOverlay: boolean;
}

export type ChartOverlayKey = keyof ChartOverlaysState;

export interface OptionChainAddonsState {
  showDelta: boolean;
  showIv: boolean;
  showOiBars: boolean;
  showGreeksTooltip: boolean;
}

export type OptionChainAddonKey = keyof OptionChainAddonsState;

export function applyThemeToDocument(): void {
  if (typeof document === "undefined") return;
  document.documentElement.classList.add("dark");
  document.documentElement.dataset.theme = "dark";
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (meta) {
    meta.setAttribute("content", "dark");
  }
}

export interface UiState {
  theme: ThemeMode;
  navMode: NavMode;
  portfolioView: PortfolioView;
  ordersView: OrdersView;
  chartsSubTab: ChartsSubTab;
  atmBasis: AtmBasis;
  optionChainHidden: boolean;
  addons: OptionChainAddonsState;
  pnlUnit: PnlUnit;
  rightTab: PayoffRightTab;
  chartOverlays: ChartOverlaysState;
  includeCharges: boolean;
  displayQtyMode: DisplayQtyMode;
  strikeWindow: StrikeWindow;
  defaultLots: number;
  activeDrawer: ActiveDrawer;
  ingestPrompt: IngestPromptContext | null;
  partialExitLegId: string | null;
  liveOrderTicketOpen: boolean;
  liveModeConfirmOpen: boolean;
  killUnlockModalOpen: boolean;
  presetsOpen: boolean;
  leftWidthPct: number;
  builderHeightPct: number;

  hydrateThemeFromStorage: () => void;
  setNavMode: (mode: NavMode) => void;
  setPortfolioView: (view: PortfolioView) => void;
  setOrdersView: (view: Partial<OrdersView>) => void;
  setChartsSubTab: (tab: ChartsSubTab) => void;
  setAtmBasis: (basis: AtmBasis) => void;
  setOptionChainHidden: (hidden: boolean) => void;
  toggleAddon: (key: OptionChainAddonKey) => void;
  setPnlUnit: (unit: PnlUnit) => void;
  togglePnlUnit: () => void;
  setRightTab: (tab: PayoffRightTab) => void;
  toggleChartOverlay: (key: ChartOverlayKey) => void;
  toggleIncludeCharges: () => void;
  setDisplayQtyMode: (mode: DisplayQtyMode) => void;
  setStrikeWindow: (win: StrikeWindow) => void;
  setDefaultLots: (lots: number) => void;
  setActiveDrawer: (drawer: ActiveDrawer) => void;
  openIngestPrompt: (prompt: IngestPromptContext) => void;
  openPartialExitModal: (legId: string | null) => void;
  setLiveOrderTicketOpen: (open: boolean) => void;
  setLiveModeConfirmOpen: (open: boolean) => void;
  setKillUnlockModalOpen: (open: boolean) => void;
  togglePresetsOpen: () => void;
  setLeftWidthPct: (pct: number) => void;
  setBuilderHeightPct: (pct: number) => void;
}

export const useUiStore = create<UiState>((set) => ({
  theme: "dark",
  navMode: "builder",
  portfolioView: "strategies",
  ordersView: { tab: "orders", strategy: null },
  chartsSubTab: "rolling_straddle",
  atmBasis: "spot",
  optionChainHidden: false,
  addons: {
    showDelta: true,
    showIv: true,
    showOiBars: true,
    showGreeksTooltip: true,
  },
  pnlUnit: "INR",
  rightTab: "graph",
  chartOverlays: {
    expiryPayoff: true,
    targetMtm: true,
    sdBands: true,
    oiOverlay: false,
  },
  includeCharges: false,
  displayQtyMode: "lots",
  strikeWindow: 15,
  defaultLots: 1,
  activeDrawer: null,
  ingestPrompt: null,
  partialExitLegId: null,
  liveOrderTicketOpen: false,
  liveModeConfirmOpen: false,
  killUnlockModalOpen: false,
  presetsOpen: false,
  leftWidthPct: 43,
  builderHeightPct: 38, // three legs without scrolling on a laptop

  hydrateThemeFromStorage: () => {
    applyThemeToDocument();
    set({ theme: "dark" });
  },

  setNavMode: (navMode) => set({ navMode }),
  setPortfolioView: (portfolioView) => set({ portfolioView }),
  setOrdersView: (view) => set((s) => ({ ordersView: { ...s.ordersView, ...view } })),
  setChartsSubTab: (chartsSubTab) => set({ chartsSubTab }),
  setAtmBasis: (atmBasis) => set({ atmBasis }),
  setOptionChainHidden: (optionChainHidden) => set({ optionChainHidden }),
  toggleAddon: (key) =>
    set((s) => ({
      addons: { ...s.addons, [key]: !s.addons[key] },
    })),

  setPnlUnit: (pnlUnit) => set({ pnlUnit }),
  togglePnlUnit: () =>
    set((s) => ({ pnlUnit: s.pnlUnit === "INR" ? "POINTS" : "INR" })),
  setRightTab: (rightTab) => set({ rightTab }),
  toggleChartOverlay: (key) =>
    set((s) => ({
      chartOverlays: {
        ...s.chartOverlays,
        [key]: !s.chartOverlays[key],
      },
    })),

  toggleIncludeCharges: () => set((s) => ({ includeCharges: !s.includeCharges })),
  setDisplayQtyMode: (displayQtyMode) => set({ displayQtyMode }),
  setStrikeWindow: (strikeWindow) => set({ strikeWindow }),
  setDefaultLots: (lots) => set({ defaultLots: Math.max(1, Math.floor(lots)) }),
  setActiveDrawer: (activeDrawer) =>
    set((s) => ({
      activeDrawer,
      ingestPrompt: activeDrawer === null ? null : s.ingestPrompt,
    })),
  openIngestPrompt: (ingestPrompt) =>
    set({ ingestPrompt, activeDrawer: "ingest" }),
  openPartialExitModal: (partialExitLegId) => set({ partialExitLegId }),
  setLiveOrderTicketOpen: (liveOrderTicketOpen) => set({ liveOrderTicketOpen }),
  setLiveModeConfirmOpen: (liveModeConfirmOpen) => set({ liveModeConfirmOpen }),
  setKillUnlockModalOpen: (killUnlockModalOpen) => set({ killUnlockModalOpen }),
  togglePresetsOpen: () => set((s) => ({ presetsOpen: !s.presetsOpen })),
  setLeftWidthPct: (pct) =>
    set({ leftWidthPct: Math.min(68, Math.max(24, Number(pct.toFixed(2)))) }),
  setBuilderHeightPct: (pct) =>
    set({ builderHeightPct: Math.min(70, Math.max(18, Number(pct.toFixed(2)))) }),
}));
