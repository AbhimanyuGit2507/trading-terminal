import { describe, expect, it } from "vitest";
import { formatCompactOi, formatSignedCompactOi } from "@/lib/format";
import { useMarketStore } from "@/stores/marketStore";
import { applyThemeToDocument, useUiStore } from "@/stores/uiStore";

describe("Phase 5: Dark-Mode Lock, StockMock 5-Mode Navigation & Clean Offline State", () => {
  it("enforces pure dark mode and exposes all 5 StockMock navigation tabs + right payoff tabs", () => {
    applyThemeToDocument();
    const ui = useUiStore.getState();
    expect(ui.theme).toBe("dark");
    expect(ui.navMode).toBe("builder");

    ui.setNavMode("backtest");
    expect(useUiStore.getState().navMode).toBe("backtest");

    ui.setNavMode("option_chain");
    expect(useUiStore.getState().navMode).toBe("option_chain");

    ui.setNavMode("charts");
    ui.setChartsSubTab("oi_profile");
    expect(useUiStore.getState().chartsSubTab).toBe("oi_profile");

    ui.setRightTab("rolling_straddle");
    expect(useUiStore.getState().rightTab).toBe("rolling_straddle");

    ui.setAtmBasis("synth");
    expect(useUiStore.getState().atmBasis).toBe("synth");

    ui.setOptionChainHidden(true);
    expect(useUiStore.getState().optionChainHidden).toBe(true);

    // Reset back to defaults so other tests see clean state
    ui.setNavMode("builder");
    ui.setRightTab("graph");
    ui.setAtmBasis("spot");
    ui.setOptionChainHidden(false);
  });

  it("formats signed/unsigned OI in Indian Cr / L units cleanly", () => {
    expect(formatCompactOi(91_000_000)).toBe("9.10Cr");
    expect(formatSignedCompactOi(51_000_000)).toBe("+5.10Cr");
    expect(formatSignedCompactOi(-2_450_000)).toBe("-24.50L");
  });

  it("hydrates honest DISCONNECTED empty state with zero randomized data, and populates full StockMock summary fields", () => {
    const m = useMarketStore.getState();
    m.setSnapshot({
      feed_status: "DISCONNECTED",
      symbol: "NIFTY",
      exchange: "NSE_FNO",
      expiry: "2026-11-26",
      as_of: "2026-11-20T10:00:00+05:30",
      spot: 0,
      day_open: 0,
      spot_change: 0,
      spot_change_pct: 0,
      futures_price: 0,
      forward_price: 0,
      india_vix: 0,
      atm_strike: 0,
      atm_strike_fut: 0,
      atm_strike_synth: 0,
      atm_iv: 0,
      straddle_premium: 0,
      pcr: 0,
      total_call_oi: 0,
      total_put_oi: 0,
      total_call_oi_change: 0,
      total_put_oi_change: 0,
      max_pain: 0,
      lot_size: 65,
      strike_step: 50,
      futures_contract_id: "NSE_FNO:NIFTY:2026-11-26:FUT",
      expiries: [],
      rows: [],
    });

    let cur = useMarketStore.getState();
    expect(cur.feedStatus).toBe("DISCONNECTED");
    expect(cur.spot).toBe(0);
    expect(cur.strikes).toHaveLength(0);

    m.setSnapshot({
      feed_status: "LIVE_DHAN",
      symbol: "BANKNIFTY",
      exchange: "NSE_FNO",
      expiry: "2026-11-25",
      as_of: "2026-11-20T10:31:00+05:30",
      spot: 52480.8,
      day_open: 52466.7,
      spot_change: 14.1,
      spot_change_pct: 0.03,
      futures_price: 52574.2,
      forward_price: 52477.9,
      india_vix: 14.2,
      atm_strike: 52500,
      atm_strike_fut: 52600,
      atm_strike_synth: 52500,
      atm_iv: 21.1,
      straddle_premium: 211.1,
      pcr: 0.76,
      total_call_oi: 91_000_000,
      total_put_oi: 69_000_000,
      total_call_oi_change: 51_000_000,
      total_put_oi_change: 24_000_000,
      max_pain: 52400,
      lot_size: 30,
      strike_step: 100,
      futures_contract_id: "NSE_FNO:BANKNIFTY:2026-11-25:FUT",
      expiries: [
        {
          expiry_date: "2026-11-25",
          label: "25 Nov 26 (M)",
          is_weekly: false,
          is_monthly: true,
          dte: 5,
          lot_size: 30,
        },
      ],
      rows: [
        {
          strike: 52500,
          ce_contract_id: "NSE_FNO:BANKNIFTY:2026-11-25:52500:CE",
          pe_contract_id: "NSE_FNO:BANKNIFTY:2026-11-25:52500:PE",
          ce_ltp: 100.1, ce_bid: 100, ce_ask: 100.2, ce_iv: 21, ce_oi: 1, ce_oi_change: 0,
          ce_delta: 0.5, ce_gamma: 0, ce_theta: 0, ce_vega: 0,
          pe_ltp: 111, pe_bid: 110.9, pe_ask: 111.1, pe_iv: 21.2, pe_oi: 1, pe_oi_change: 0,
          pe_delta: -0.5, pe_gamma: 0, pe_theta: 0, pe_vega: 0,
        },
      ],
    });

    cur = useMarketStore.getState();
    expect(cur.spot).toBe(52480.8);
    expect(cur.dayOpen).toBe(52466.7);
    expect(cur.atmIv).toBe(21.1);
    expect(cur.straddlePremium).toBe(211.1);
    expect(cur.pcr).toBe(0.76);
    expect(cur.maxPain).toBe(52400);
  });

  it("opens Historical Data download modal ONLY with contextual prompt when requested dates go beyond local cache", () => {
    const ui = useUiStore.getState();
    ui.setActiveDrawer(null);
    expect(useUiStore.getState().ingestPrompt).toBeNull();

    ui.openIngestPrompt({
      symbol: "NIFTY",
      fromDate: "2026-10-18",
      toDate: "2026-11-17",
      reason: "Requested historical replay beyond cached NIFTY window (2026-11-18 to 2026-11-27).",
    });

    const opened = useUiStore.getState();
    expect(opened.activeDrawer).toBe("ingest");
    expect(opened.ingestPrompt?.fromDate).toBe("2026-10-18");
    expect(opened.ingestPrompt?.toDate).toBe("2026-11-17");

    opened.setActiveDrawer(null);
    expect(useUiStore.getState().activeDrawer).toBeNull();
    expect(useUiStore.getState().ingestPrompt).toBeNull();
  });

  it("manages collapsible presets and bounded resizable split pane sizes", () => {
    const ui = useUiStore.getState();
    expect(ui.presetsOpen).toBe(false);
    expect(ui.leftWidthPct).toBe(43);
    expect(ui.builderHeightPct).toBe(38);

    ui.togglePresetsOpen();
    expect(useUiStore.getState().presetsOpen).toBe(true);
    ui.togglePresetsOpen();
    expect(useUiStore.getState().presetsOpen).toBe(false);

    ui.setLeftWidthPct(10);
    expect(useUiStore.getState().leftWidthPct).toBe(24);
    ui.setLeftWidthPct(90);
    expect(useUiStore.getState().leftWidthPct).toBe(68);
    ui.setLeftWidthPct(52.5);
    expect(useUiStore.getState().leftWidthPct).toBe(52.5);

    ui.setBuilderHeightPct(5);
    expect(useUiStore.getState().builderHeightPct).toBe(18);
    ui.setBuilderHeightPct(95);
    expect(useUiStore.getState().builderHeightPct).toBe(70);
    ui.setBuilderHeightPct(40);
    expect(useUiStore.getState().builderHeightPct).toBe(40);

    // Restore defaults
    ui.setLeftWidthPct(43);
    ui.setBuilderHeightPct(34);
  });
});
