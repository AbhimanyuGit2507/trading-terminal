import type { StockDay, StockRow } from "@/lib/api/types";

export const INDICES = ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"] as const;

export function isIndex(symbol: string): boolean {
  return (INDICES as readonly string[]).includes(symbol);
}

/** The id under which the server sends the price of the index or share itself. */
export function spotContractId(symbol: string): string {
  return `${isIndex(symbol) ? "IDX_I" : "NSE_EQ"}:${symbol}:SPOT`;
}

/** Indices are quoted in tenths of a point here, shares in paise. */
export function priceDigits(symbol: string): number {
  return isIndex(symbol) ? 1 : 2;
}

export type BuildUp = NonNullable<StockDay["build_up"]>;

/** Price and open interest of the futures read together: who is acting. */
export const BUILD_UPS: Record<BuildUp, { label: string; meaning: string; tone: "up" | "down" }> = {
  LONG_BUILDUP: { label: "Long build-up", meaning: "Price up, more contracts open: new buyers", tone: "up" },
  SHORT_COVERING: { label: "Short covering", meaning: "Price up, fewer contracts open: sellers leaving", tone: "up" },
  SHORT_BUILDUP: { label: "Short build-up", meaning: "Price down, more contracts open: new sellers", tone: "down" },
  LONG_UNWINDING: { label: "Long unwinding", meaning: "Price down, fewer contracts open: buyers leaving", tone: "down" },
};

export type StockColumn =
  | "symbol"
  | "price"
  | "change"
  | "build_up"
  | "oi_change"
  | "iv"
  | "iv_rank"
  | "straddle"
  | "pcr"
  | "lots"
  | "limit";

const BUILD_UP_ORDER = Object.keys(BUILD_UPS);

/** How far the options expect the share to move until expiry, in per cent of its price. */
export function expectedMovePct(day: StockDay | null | undefined): number | null {
  return day?.straddle && day.spot > 0 ? (day.straddle / day.spot) * 100 : null;
}

export function valueOf(row: StockRow, column: StockColumn): number | string | null {
  const day = row.day;
  switch (column) {
    case "symbol":
      return row.symbol;
    case "price":
      return day?.spot ?? null;
    case "change":
      return day?.change_pct ?? null;
    case "build_up":
      return day?.build_up ? BUILD_UP_ORDER.indexOf(day.build_up) : null;
    case "oi_change":
      return day?.future_oi_change_pct ?? null;
    case "iv":
      return day?.atm_iv ?? null;
    case "iv_rank":
      return row.iv_rank;
    case "straddle":
      return expectedMovePct(day);
    case "pcr":
      return day?.pcr ?? null;
    case "lots":
      return day?.option_lots ?? null;
    case "limit":
      return day?.position_limit_pct ?? null;
  }
}

/** Sorted by one column. Stocks without a figure always come last. */
export function sortStocks(rows: readonly StockRow[], column: StockColumn, descending: boolean): StockRow[] {
  return [...rows].sort((a, b) => {
    const x = valueOf(a, column);
    const y = valueOf(b, column);
    if (x === null || y === null) return x === y ? a.symbol.localeCompare(b.symbol) : x === null ? 1 : -1;
    const by = typeof x === "string" ? x.localeCompare(String(y)) : x - Number(y);
    return (descending ? -by : by) || a.symbol.localeCompare(b.symbol);
  });
}

const plain = (text: string) => text.toLowerCase().replace(/[^a-z0-9 ]/g, "");

/** Stocks whose symbol or name fits what was typed, the closest first. */
export function findStocks(rows: readonly StockRow[], typed: string): StockRow[] {
  const query = plain(typed).trim();
  if (!query) return [...rows];
  const score = (row: StockRow): number => {
    const symbol = plain(row.symbol);
    const name = plain(row.name);
    if (symbol === query) return 0;
    if (symbol.startsWith(query)) return 1;
    if (name.startsWith(query)) return 2;
    if (name.split(" ").some((word) => word.startsWith(query))) return 3;
    return symbol.includes(query) || name.includes(query) ? 4 : 9;
  };
  return rows
    .map((row) => ({ row, at: score(row) }))
    .filter((x) => x.at < 9)
    .sort((a, b) => a.at - b.at || a.row.symbol.localeCompare(b.row.symbol))
    .map((x) => x.row);
}

const DAY_MS = 86_400_000;

/** What a holder of this stock's contracts must know, or null when there is nothing to say. */
export function stockWarning(s: {
  symbol: string;
  expiry: string; // YYYY-MM-DD
  today: string; // YYYY-MM-DD
  banned: boolean;
}): { tone: "bad" | "warn"; text: string } | null {
  if (isIndex(s.symbol)) return null;
  if (s.banned) {
    return {
      tone: "bad",
      text: `${s.symbol} is on NSE's ban list today: too many contracts are open. You can only close positions, not open new ones.`,
    };
  }
  if (!s.expiry || s.expiry < s.today) return null;
  if (s.expiry === s.today) {
    return {
      tone: "bad",
      text: `${s.symbol} options expire today. Dhan takes no new stock option positions on that day, and what stays open turns into buying or selling the real shares. Close it in time.`,
    };
  }
  const days = Math.round((Date.parse(s.expiry) - Date.parse(s.today)) / DAY_MS);
  if (days > 7) return null;
  return {
    tone: "warn",
    text: `This expiry is ${days} day${days === 1 ? "" : "s"} away. Stock options end in real shares, not cash: close them before that day, or have the full value of the shares ready by 10:00 AM on it.`,
  };
}

const TELL_DAYS_BEFORE = 4;

/** For a contract that is held: that it is about to turn into real shares. Null for an index or when there is time. */
export function sharesAhead(contractId: string | null | undefined, today: string): string | null {
  const [, symbol, expiry, last] = (contractId ?? "").split(":");
  if (!symbol || isIndex(symbol) || !last || !/^\d{4}-\d{2}-\d{2}$/.test(expiry ?? "")) return null;
  const days = Math.round((Date.parse(expiry!) - Date.parse(today)) / DAY_MS);
  if (days < 0 || days > TELL_DAYS_BEFORE) return null;
  const when = days === 0 ? "today" : days === 1 ? "tomorrow" : `in ${days} days`;
  return `Ends ${when} in real ${symbol} shares, not cash. Close it before then.`;
}
