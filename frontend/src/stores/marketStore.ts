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
  MinuteCandle,
  OptionChainRow,
  OptionChainSnapshot,
  WsTickFrame,
} from "@/lib/api/types";
import { isPriced } from "@/lib/prices";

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
  /** The one-minute candle now forming, for the index and the options in use. */
  candles: Record<string, MinuteCandle>;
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
  /** Take the server's answer for these contracts. One it left out has no price. */
  replaceLegQuotes: (asked: string[], quotes: Record<string, LegQuote>) => void;
  loadChain: (symbol: IndexSymbol, expiry?: string, asOf?: string) => Promise<OptionChainSnapshot>;
  refreshActiveLegQuotes: (contractIds: string[], asOf?: string) => Promise<void>;
  /** Forget every leg price. Needed when moving between live prices and a replay. */
  resetQuotes: () => void;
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

function rowQuote(
  row: OptionChainRow,
  type: "CE" | "PE",
  expiry: string,
  forward: number,
  at: string,
  feed: FeedStatus
): LegQuote {
  const call = type === "CE";
  return {
    contract_id: call ? row.ce_contract_id : row.pe_contract_id,
    expiry,
    strike: row.strike,
    option_type: type,
    ltp: call ? row.ce_ltp : row.pe_ltp,
    bid: call ? row.ce_bid : row.pe_bid,
    ask: call ? row.ce_ask : row.pe_ask,
    iv: call ? row.ce_iv : row.pe_iv,
    delta: call ? row.ce_delta : row.pe_delta,
    gamma: call ? row.ce_gamma : row.pe_gamma,
    theta: call ? row.ce_theta : row.pe_theta,
    vega: call ? row.ce_vega : row.pe_vega,
    forward_price: forward,
    updated_at: at,
    // Real orders are only ever judged on live prices, never on recorded ones.
    is_live: feed === "LIVE_DHAN",
  };
}

/** Bring the known quotes in line with the chain on screen. An option without a price has no quote. */
function syncQuotes(
  quotes: Record<string, LegQuote>,
  rows: OptionChainRow[],
  expiry: string,
  forward: number,
  at: string,
  feed: FeedStatus
): void {
  for (const row of rows) {
    for (const type of ["CE", "PE"] as const) {
      const id = type === "CE" ? row.ce_contract_id : row.pe_contract_id;
      if (!quotes[id]) continue;
      const quote = rowQuote(row, type, expiry, forward, at, feed);
      if (isPriced(quote.ltp)) quotes[id] = quote;
      else delete quotes[id];
    }
  }
}

/** Average volatility and combined price at the money, from the sides that have a price. */
function atTheMoney(row: OptionChainRow): { atmIv: number; straddlePremium: number } {
  const ivs = [row.ce_iv, row.pe_iv].filter(isPriced);
  const both = isPriced(row.ce_ltp) && isPriced(row.pe_ltp);
  return {
    atmIv: ivs.length ? Math.round((ivs.reduce((a, b) => a + b, 0) / ivs.length) * 100) / 100 : 0,
    straddlePremium: both ? Math.round((row.ce_ltp + row.pe_ltp) * 100) / 100 : 0,
  };
}

let activeChainReqId = 0;
let quoteEpoch = 0;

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
    candles: {},
    activeLegQuotes: {},
    feedStatus: "DISCONNECTED",
    dhanStatus: null,
    marketSchedule: null,
    wsStatus: "disconnected",
    isLoadingChain: false,
    error: null,

    setInstruments: (instruments) => set({ instruments }),
    setWsStatus: (wsStatus) =>
      set((prev) => ({
        wsStatus,
        // Once the stream drops, the last prices are old: nothing may be closed automatically on them.
        ...(wsStatus === "disconnected" && {
          activeLegQuotes: Object.fromEntries(
            Object.entries(prev.activeLegQuotes).map(([id, q]) => [id, q.is_live ? { ...q, is_live: false } : q])
          ),
        }),
      })),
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
        syncQuotes(
          nextQuotes,
          snapshot.rows,
          snapshot.expiry,
          snapshot.forward_price,
          snapshot.as_of,
          snapshot.feed_status ?? prev.feedStatus
        );
        return {
          symbol: snapshot.symbol,
          exchange: snapshot.exchange,
          selectedChainExpiry: snapshot.expiry,
          expiries: snapshot.expiries,
          asOfIso: snapshot.as_of,
          spot: snapshot.spot,
          dayOpen: snapshot.day_open ?? 0,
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
          maxPain: snapshot.max_pain ?? 0,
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
        candles: frame.candles ?? {},
      };

      let nextQuotes = { ...cur.activeLegQuotes };
      const tickTs = frame.as_of ?? cur.asOfIso;

      if (
        frame.chain_deltas &&
        (!frame.chain_expiry || frame.chain_expiry === cur.selectedChainExpiry)
      ) {
        // A frame holds every strike that has a price. Keeping one it left out would show an old price.
        const mergedRows = [...frame.chain_deltas].sort((a, b) => a.strike - b.strike);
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
        }
        syncQuotes(nextQuotes, mergedRows, cur.selectedChainExpiry, nextFwd, tickTs, frame.feed_status ?? cur.feedStatus);
        updates.totalCallOi = totalCallOi;
        updates.totalPutOi = totalPutOi;
        updates.totalCallOiChange = totalCallOiChange;
        updates.totalPutOiChange = totalPutOiChange;
        updates.pcr = totalCallOi > 0 ? Math.round((totalPutOi / totalCallOi) * 100) / 100 : 0;

        const atmRow = rowsByStrike[nextAtm];
        Object.assign(updates, atmRow ? atTheMoney(atmRow) : { atmIv: 0, straddlePremium: 0 });
      }

      // The frame prices every leg that has a price. The others keep their last one, but it is old now.
      const legQuotes = frame.leg_quotes ?? {};
      const onScreen = new Set(
        (frame.chain_deltas ?? []).flatMap((r) => [r.ce_contract_id, r.pe_contract_id])
      );
      for (const [id, quote] of Object.entries(nextQuotes)) {
        if (quote.is_live && !legQuotes[id] && !onScreen.has(id)) nextQuotes[id] = { ...quote, is_live: false };
      }
      nextQuotes = { ...nextQuotes, ...legQuotes };
      updates.activeLegQuotes = nextQuotes;

      set(updates);
    },

    mergeActiveLegQuotes: (quotes) =>
      set((prev) => ({
        activeLegQuotes: { ...prev.activeLegQuotes, ...quotes },
      })),

    replaceLegQuotes: (asked, quotes) =>
      set((prev) => {
        const next = { ...prev.activeLegQuotes, ...quotes };
        for (const id of asked) if (!quotes[id]) delete next[id];
        return { activeLegQuotes: next };
      }),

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

    resetQuotes: () => {
      quoteEpoch++;
      activeChainReqId++;
      set({ activeLegQuotes: {}, isLoadingChain: false });
    },

    refreshActiveLegQuotes: async (contractIds, asOf) => {
      if (contractIds.length === 0) return;
      const epoch = quoteEpoch;
      try {
        const quotes = await getBatchQuotes(contractIds, asOf);
        // Too late: the screen has moved between live and replay, or to another replay minute.
        if (epoch !== quoteEpoch || (asOf && asOf !== get().asOfIso)) return;
        get().replaceLegQuotes(contractIds, quotes);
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
