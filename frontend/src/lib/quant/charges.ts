import { getIstDateStr } from "@/lib/format";
import type { ExchangeSegment, LegOptionType, OptionSide } from "./types";

const BROKERAGE_PER_ORDER = 20.0;
/** Securities Transaction Tax by start date: [from, option sell, futures sell]. Same as the backend. */
const STT_RATES: Array<[string, number, number]> = [
  ["2026-04-01", 0.0015, 0.0005],
  ["2024-10-01", 0.001, 0.0002],
  ["", 0.000625, 0.000125],
];
const EXCHANGE_TXN_NSE_OPT = 0.0003503;
const EXCHANGE_TXN_BSE_OPT = 0.000325;
const EXCHANGE_TXN_FUT = 0.0000173;
const SEBI_TURNOVER_FEE = 0.000001;
const STAMP_DUTY_OPT_BUY = 0.00003;
const STAMP_DUTY_FUT_BUY = 0.00002;
const GST_RATE = 0.18;

function round2(v: number): number {
  return Math.round(v * 100) / 100;
}

export function estimateLegCharges(
  price: number,
  quantity: number,
  side: OptionSide,
  optionType: LegOptionType,
  exchange: ExchangeSegment = "NSE_FNO",
  ordersCount = 1,
  onDate: string = getIstDateStr()
): number {
  const [, sttOptionSell, sttFutSell] =
    STT_RATES.find(([from]) => onDate >= from) ?? STT_RATES[STT_RATES.length - 1];
  const turnover = Math.max(price, 0.0) * Math.abs(quantity);
  const brokerage = BROKERAGE_PER_ORDER * ordersCount;

  let stt = 0.0;
  let exch = 0.0;
  let stamp = 0.0;

  if (optionType === "FUT") {
    stt = side === "SELL" ? turnover * sttFutSell : 0.0;
    exch = turnover * EXCHANGE_TXN_FUT;
    stamp = side === "BUY" ? turnover * STAMP_DUTY_FUT_BUY : 0.0;
  } else {
    stt = side === "SELL" ? turnover * sttOptionSell : 0.0;
    const exchRate = exchange === "BSE_FNO" ? EXCHANGE_TXN_BSE_OPT : EXCHANGE_TXN_NSE_OPT;
    exch = turnover * exchRate;
    stamp = side === "BUY" ? turnover * STAMP_DUTY_OPT_BUY : 0.0;
  }

  const sebiFee = turnover * SEBI_TURNOVER_FEE;
  const gst = GST_RATE * (brokerage + exch + sebiFee);
  return round2(brokerage + stt + exch + sebiFee + stamp + gst);
}

