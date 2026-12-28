import type { FeedStatus } from "@/lib/api/types";
import { formatIstShort, formatPrice } from "@/lib/format";

/**
 * Every price on the platform was quoted by Dhan or recorded from the market. A price of 0 means
 * nobody quoted one. It is shown as "--" and nothing can be traded at it.
 */
export const NO_PRICE = "--";

export function isPriced(value: number | null | undefined): value is number {
  return value != null && value > 0;
}

export function showPrice(value: number | null | undefined, digits = 2): string {
  return isPriced(value) ? formatPrice(value, digits) : NO_PRICE;
}

/** For numbers that belong to a price, such as a delta: they mean nothing without it. */
export function showWith(price: number, value: number, digits: number): string {
  return isPriced(price) ? value.toFixed(digits) : NO_PRICE;
}

export function noPriceText(what: string): string {
  return `No price is available for ${what} right now.`;
}

export interface PriceNotice {
  tone: "info" | "warn";
  title: string;
  detail: string;
  action: "dhan" | "download" | null;
}

/** Why Dhan's live prices are missing, in one sentence. */
export function whyNotLive(feed: FeedStatus): string {
  switch (feed) {
    case "LIVE_DHAN":
      return "Dhan has not sent any prices for this expiry yet.";
    case "TOKEN_EXPIRED":
      return "Your Dhan login has expired. Renew it to get live prices.";
    case "DATA_API_BLOCKED":
      return "Dhan is not giving this account live prices. Check that the Data API plan is active.";
    case "MOCK_FALLBACK":
      return "The server is running with test prices, not market prices.";
    default:
      return "Dhan is not connected, so there are no live prices.";
  }
}

const OLD_AFTER_MS = 15 * 60_000;
export const STOPPED_AFTER_MS = 60_000; // while the market is open, prices arrive every second

/** What to tell the user about the prices on screen, or null when they are live. */
export function priceNotice(s: {
  feed: FeedStatus;
  hasPrices: boolean;
  asOf: string;
  replay: boolean;
  symbol: string;
  now?: number;
  marketOpen?: boolean;
  /** Whether the stream from our own server is up. */
  streaming?: boolean;
  /** No new price has come for STOPPED_AFTER_MS. */
  stopped?: boolean;
}): PriceNotice | null {
  if (s.replay) {
    if (s.hasPrices) return null;
    return {
      tone: "warn",
      title: "No prices are stored for this moment.",
      detail: `Pick another day or expiry, or download past ${s.symbol} prices from Dhan.`,
      action: "download",
    };
  }
  const action = s.feed === "LIVE_DHAN" || s.feed === "MOCK_FALLBACK" ? null : "dhan";
  if (!s.hasPrices) {
    return { tone: "warn", title: "No market prices right now.", detail: whyNotLive(s.feed), action };
  }
  if (s.feed === "LIVE_DHAN") {
    if (s.marketOpen && (s.streaming === false || s.stopped)) {
      return {
        tone: "warn",
        title: `Prices stopped at ${formatIstShort(s.asOf)}.`,
        detail:
          s.streaming === false
            ? "The connection to the server was lost. Trying again."
            : "Nothing new has come from Dhan since. Don't trade on these.",
        action: null,
      };
    }
    if ((s.now ?? Date.now()) - Date.parse(s.asOf) < OLD_AFTER_MS) return null;
    return {
      tone: "info",
      title: `Prices from ${formatIstShort(s.asOf)}. Not live.`,
      detail: "Dhan is connected. New prices appear here once the market is open and Dhan sends them.",
      action: null,
    };
  }
  return {
    tone: "info",
    title:
      s.feed === "MOCK_FALLBACK" ? "Test prices." : `Recorded prices from ${formatIstShort(s.asOf)}. Not live.`,
    detail: whyNotLive(s.feed),
    action,
  };
}
