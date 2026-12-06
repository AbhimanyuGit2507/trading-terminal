import { create } from "zustand";
import { subscribeWithSelector } from "zustand/middleware";
import { getBatchQuotes, getMarketSchedule, getOptionChain } from "@/lib/api/client";
import type { WsConnectionStatus } from "@/lib/api/wsClient";
import type {
  DhanStatusResponse,
  ExchangeSegment,
  ExpiryInfo,
  FeedStatus,
  IndexSymbol,
  InstrumentSpec,
  LegQuote,
  MarketScheduleResponse,
  OptionChainRow,
  OptionChainSnapshot,
  WsTickFrame,
} from "@/lib/api/types";

export interface MarketState {
  instruments: InstrumentSpec[];
  symbol: IndexSymbol;
  exchange: ExchangeSegment;
  selectedChainExpiry: string;
  expiries: ExpiryInfo[];
  asOfIso: string;
  spot: number;
  dayOpen: number;
  spotChange: number;
  spotChangePct: number;
  futuresPrice: number;
  forwardPrice: number;
  indiaVix: number;
  atmStrike: number;
  atmStrikeFut: number;
  atmStrikeSynth: number;
  atmIv: number;
  straddlePremium: number;
  pcr: number;
  totalCallOi: number;
  totalPutOi: number;
  totalCallOiChange: number;
  totalPutOiChange: number;
  maxPain: number;
  lotSize: number;
  strikeStep: number;
  futuresContractId: string;
  strikes: number[];
  rowsByStrike: Record<number, OptionChainRow>;
  maxOi: number;
  /** Multi-expiry quote cache so Calendar/Diagonal legs stay live across expiry switches */
  activeLegQuotes: Record<string, LegQuote>;
  feedStatus: FeedStatus;
  dhanStatus: DhanStatusResponse | null;
  marketSchedule: MarketScheduleResponse | null;
  wsStatus: WsConnectionStatus;
  isLoadingChain: boolean;
  error: string | null;

  setInstruments: (specs: InstrumentSpec[]) => void;
  setWsStatus: (status: WsConnectionStatus) => void;
  setDhanStatus: (status: DhanStatusResponse) => void;
  setMarketSchedule: (sched: MarketScheduleResponse) => void;
  loadMarketSchedule: () => Promise<void>;
  setSnapshot: (snapshot: OptionChainSnapshot) => void;
  applyTickFrame: (frame: WsTickFrame) => void;
  mergeActiveLegQuotes: (quotes: Record<string, LegQuote>) => void;
  loadChain: (symbol: IndexSymbol, expiry?: string, asOf?: string) => Promise<OptionChainSnapshot>;
  refreshActiveLegQuotes: (contractIds: string[], asOf?: string) => Promise<void>;
  getCurrentSnapshot: () => OptionChainSnapshot | null;
}

function buildRowMap(rows: OptionChainRow[]): {
  strikes: number[];
  rowsByStrike: Record<number, OptionChainRow>;
  maxOi: number;
} {
  const strikes: number[] = new Array(rows.length);
  const rowsByStrike: Record<number, OptionChainRow> = {};
  let maxOi = 1;
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    strikes[i] = r.strike;
    rowsByStrike[r.strike] = r;
    if (r.ce_oi > maxOi) maxOi = r.ce_oi;
    if (r.pe_oi > maxOi) maxOi = r.pe_oi;
  }
  return { strikes, rowsByStrike, maxOi };
}

let activeChainReqId = 0;

export const useMarketStore = create<MarketState>()(
  subscribeWithSelector((set, get) => ({
    instruments: [],
    symbol: "NIFTY",
    exchange: "NSE_FNO",
    selectedChainExpiry: "",
    expiries: [],
    asOfIso: "",
    spot: 0,
    dayOpen: 0,
    spotChange: 0,
    spotChangePct: 0,
    futuresPrice: 0,
    forwardPrice: 0,
    indiaVix: 0,
    atmStrike: 0,
    atmStrikeFut: 0,
    atmStrikeSynth: 0,
    atmIv: 0,
    straddlePremium: 0,
    pcr: 0,
    totalCallOi: 0,
    totalPutOi: 0,
    totalCallOiChange: 0,
    totalPutOiChange: 0,
    maxPain: 0,
    lotSize: 65,
    strikeStep: 50,
    futuresContractId: "",
    strikes: [],
    rowsByStrike: {},
    maxOi: 1,
    activeLegQuotes: {},
    feedStatus: "MOCK_FALLBACK",
    dhanStatus: null,
    marketSchedule: null,
    wsStatus: "disconnected",
    isLoadingChain: false,
    error: null,

    setInstruments: (instruments) => set({ instruments }),
    setWsStatus: (wsStatus) => set({ wsStatus }),
    setDhanStatus: (dhanStatus) => set({ dhanStatus, feedStatus: dhanStatus.mode }),
    setMarketSchedule: (marketSchedule) => set({ marketSchedule }),
    loadMarketSchedule: async () => {
      try {
        const sched = await getMarketSchedule();
        set({ marketSchedule: sched });
      } catch {
        // non-fatal background sync
      }
    },

    setSnapshot: (snapshot) => {
      const { strikes, rowsByStrike, maxOi } = buildRowMap(snapshot.rows);
      set((prev) => {
        const nextQuotes = { ...prev.activeLegQuotes };
        // Also refresh any matching active contracts present in the viewed snapshot
        for (const row of snapshot.rows) {
          if (nextQuotes[row.ce_contract_id]) {
            nextQuotes[row.ce_contract_id] = {
              contract_id: row.ce_contract_id,
              expiry: snapshot.expiry,
              strike: row.strike,
              option_type: "CE",
              ltp: row.ce_ltp,
              bid: row.ce_bid,
              ask: row.ce_ask,
              iv: row.ce_iv,
              delta: row.ce_delta,
              gamma: row.ce_gamma,
              theta: row.ce_theta,
              vega: row.ce_vega,
              forward_price: snapshot.forward_price,
              updated_at: snapshot.as_of,
            };
          }
          if (nextQuotes[row.pe_contract_id]) {
            nextQuotes[row.pe_contract_id] = {
              contract_id: row.pe_contract_id,
              expiry: snapshot.expiry,
              strike: row.strike,
              option_type: "PE",
              ltp: row.pe_ltp,
              bid: row.pe_bid,
              ask: row.pe_ask,
              iv: row.pe_iv,
              delta: row.pe_delta,
              gamma: row.pe_gamma,
              theta: row.pe_theta,
              vega: row.pe_vega,
              forward_price: snapshot.forward_price,
              updated_at: snapshot.as_of,
            };
          }
        }
        return {
          symbol: snapshot.symbol,
          exchange: snapshot.exchange,
          selectedChainExpiry: snapshot.expiry,
          expiries: snapshot.expiries,
          asOfIso: snapshot.as_of,
          spot: snapshot.spot,
          dayOpen: snapshot.day_open ?? snapshot.spot,
          spotChange: snapshot.spot_change ?? 0,
          spotChangePct: snapshot.spot_change_pct ?? 0,
          futuresPrice: snapshot.futures_price,
          forwardPrice: snapshot.forward_price,
          indiaVix: snapshot.india_vix,
          atmStrike: snapshot.atm_strike,
          atmStrikeFut: snapshot.atm_strike_fut ?? snapshot.atm_strike,
          atmStrikeSynth: snapshot.atm_strike_synth ?? snapshot.atm_strike,
          atmIv: snapshot.atm_iv ?? 0,
          straddlePremium: snapshot.straddle_premium ?? 0,
          pcr: snapshot.pcr ?? 0,
          totalCallOi: snapshot.total_call_oi ?? 0,
          totalPutOi: snapshot.total_put_oi ?? 0,
          totalCallOiChange: snapshot.total_call_oi_change ?? 0,
          totalPutOiChange: snapshot.total_put_oi_change ?? 0,
          maxPain: snapshot.max_pain ?? snapshot.atm_strike,
          lotSize: snapshot.lot_size,
          strikeStep: snapshot.strike_step,
          futuresContractId: snapshot.futures_contract_id,
          strikes,
          rowsByStrike,
          maxOi,
          feedStatus: snapshot.feed_status ?? prev.feedStatus,
          activeLegQuotes: nextQuotes,
          error: null,
        };
      });
    },

    applyTickFrame: (frame) => {
      if (frame.type !== "tick" || !frame.symbol) return;
      const cur = get();
      if (frame.symbol !== cur.symbol) return;

      const nextSpot = frame.spot ?? cur.spot;
      const nextFut = frame.futures_price ?? cur.futuresPrice;
      const nextFwd = frame.forward_price ?? cur.forwardPrice;
      const nextAtm = frame.atm_strike ?? cur.atmStrike;
      const spotChange = cur.dayOpen > 0 ? Math.round((nextSpot - cur.dayOpen) * 100) / 100 : cur.spotChange;
      const spotChangePct =
        cur.dayOpen > 0 ? Math.round(((nextSpot - cur.dayOpen) / cur.dayOpen) * 10000) / 100 : cur.spotChangePct;

      const updates: Partial<MarketState> = {
        asOfIso: frame.as_of ?? cur.asOfIso,
        spot: nextSpot,
        spotChange,
        spotChangePct,
        futuresPrice: nextFut,
        forwardPrice: nextFwd,
        indiaVix: frame.india_vix ?? cur.indiaVix,
        atmStrike: nextAtm,
        feedStatus: frame.feed_status ?? cur.feedStatus,
      };

      let nextQuotes = { ...cur.activeLegQuotes };
      const tickTs = frame.as_of ?? cur.asOfIso;

      if (
        frame.chain_deltas &&
        frame.chain_deltas.length > 0 &&
        (!frame.chain_expiry || frame.chain_expiry === cur.selectedChainExpiry)
      ) {
        const mergedByStrike = { ...cur.rowsByStrike };
        for (const r of frame.chain_deltas) {
          mergedByStrike[r.strike] = r;
        }
        const mergedRows = Object.values(mergedByStrike).sort((a, b) => a.strike - b.strike);
        const { strikes, rowsByStrike, maxOi } = buildRowMap(mergedRows);
        updates.strikes = strikes;
        updates.rowsByStrike = rowsByStrike;
        updates.maxOi = maxOi;

        let totalCallOi = 0;
        let totalPutOi = 0;
        let totalCallOiChange = 0;
        let totalPutOiChange = 0;
        for (const row of mergedRows) {
          totalCallOi += row.ce_oi;
          totalPutOi += row.pe_oi;
          totalCallOiChange += row.ce_oi_change;
          totalPutOiChange += row.pe_oi_change;
          if (nextQuotes[row.ce_contract_id]) {
            nextQuotes[row.ce_contract_id] = {
              contract_id: row.ce_contract_id,
              expiry: cur.selectedChainExpiry,
              strike: row.strike,
              option_type: "CE",
              ltp: row.ce_ltp,
              bid: row.ce_bid,
              ask: row.ce_ask,
              iv: row.ce_iv,
              delta: row.ce_delta,
              gamma: row.ce_gamma,
              theta: row.ce_theta,
              vega: row.ce_vega,
              forward_price: nextFwd,
              updated_at: tickTs,
            };
          }
          if (nextQuotes[row.pe_contract_id]) {
            nextQuotes[row.pe_contract_id] = {
              contract_id: row.pe_contract_id,
              expiry: cur.selectedChainExpiry,
              strike: row.strike,
              option_type: "PE",
              ltp: row.pe_ltp,
              bid: row.pe_bid,
              ask: row.pe_ask,
              iv: row.pe_iv,
              delta: row.pe_delta,
              gamma: row.pe_gamma,
              theta: row.pe_theta,
              vega: row.pe_vega,
              forward_price: nextFwd,
              updated_at: tickTs,
            };
          }
        }
        updates.totalCallOi = totalCallOi;
        updates.totalPutOi = totalPutOi;
        updates.totalCallOiChange = totalCallOiChange;
        updates.totalPutOiChange = totalPutOiChange;
        updates.pcr = totalCallOi > 0 ? Math.round((totalPutOi / totalCallOi) * 100) / 100 : cur.pcr;

        const atmRow = rowsByStrike[nextAtm];
        if (atmRow) {
          updates.atmIv = Math.round(((atmRow.ce_iv + atmRow.pe_iv) / 2) * 100) / 100;
          updates.straddlePremium = Math.round((atmRow.ce_ltp + atmRow.pe_ltp) * 100) / 100;
        }
      }

      if (cur.futuresContractId && nextQuotes[cur.futuresContractId] && nextFut > 0) {
        nextQuotes[cur.futuresContractId] = {
          ...nextQuotes[cur.futuresContractId],
          ltp: nextFut,
          bid: nextFut,
          ask: nextFut,
          forward_price: nextFwd,
          updated_at: tickTs,
        };
      }

      if (frame.leg_quotes && Object.keys(frame.leg_quotes).length > 0) {
        nextQuotes = { ...nextQuotes, ...frame.leg_quotes };
      }
      updates.activeLegQuotes = nextQuotes;

      set(updates);
    },

    mergeActiveLegQuotes: (quotes) =>
      set((prev) => ({
        activeLegQuotes: { ...prev.activeLegQuotes, ...quotes },
      })),

    loadChain: async (symbol, expiry, asOf) => {
      const reqId = ++activeChainReqId;
      set({ isLoadingChain: true, error: null });
      try {
        const snapshot = await getOptionChain(symbol, expiry, asOf);
        if (reqId === activeChainReqId) {
          get().setSnapshot(snapshot);
          set({ isLoadingChain: false });
        }
        return snapshot;
      } catch (err) {
        if (reqId === activeChainReqId) {
          const msg = err instanceof Error ? err.message : "Failed to load option chain";
          set({ isLoadingChain: false, error: msg });
        }
        throw err;
      }
    },

    refreshActiveLegQuotes: async (contractIds, asOf) => {
      if (contractIds.length === 0) return;
      try {
        const quotes = await getBatchQuotes(contractIds, asOf);
        get().mergeActiveLegQuotes(quotes);
      } catch {
        // Non-fatal: activeLegQuotes retains last known quotes if backend is offline
      }
    },

    getCurrentSnapshot: () => {
      const s = get();
      if (!s.selectedChainExpiry || s.strikes.length === 0) return null;
      return {
        feed_status: s.feedStatus,
        symbol: s.symbol,
        exchange: s.exchange,
        expiry: s.selectedChainExpiry,
        as_of: s.asOfIso,
        spot: s.spot,
        day_open: s.dayOpen,
        spot_change: s.spotChange,
        spot_change_pct: s.spotChangePct,
        futures_price: s.futuresPrice,
        forward_price: s.forwardPrice,
        india_vix: s.indiaVix,
        atm_strike: s.atmStrike,
        atm_strike_fut: s.atmStrikeFut,
        atm_strike_synth: s.atmStrikeSynth,
        atm_iv: s.atmIv,
        straddle_premium: s.straddlePremium,
        pcr: s.pcr,
        total_call_oi: s.totalCallOi,
        total_put_oi: s.totalPutOi,
        total_call_oi_change: s.totalCallOiChange,
        total_put_oi_change: s.totalPutOiChange,
        max_pain: s.maxPain,
        lot_size: s.lotSize,
        strike_step: s.strikeStep,
        futures_contract_id: s.futuresContractId,
        expiries: s.expiries,
        rows: s.strikes.map((k) => s.rowsByStrike[k]),
      };
    },
  }))
);
