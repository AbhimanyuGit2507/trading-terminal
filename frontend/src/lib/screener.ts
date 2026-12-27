import type { SavedScreener, ScreenerField, ScreenerRow } from "@/lib/api/types";
import { formatInr } from "@/lib/format";
import { BUILD_UPS } from "@/lib/stocks";

export const MOST_STOCKS = 60; // the server keeps no more

const two = (v: number) => v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const whole = (v: number) => Math.round(v).toLocaleString("en-IN");
const signed = (v: number) => `${v > 0 ? "+" : ""}${two(v)}`;

export const FIELDS: Record<ScreenerField, { label: string; hint: string; show: (v: number) => string; colored?: boolean }> = {
  price: { label: "Price", hint: "₹", show: two },
  change: { label: "Day price change", hint: "₹", show: signed, colored: true },
  change_pct: { label: "Change %", hint: "%", show: signed, colored: true },
  volume: { label: "Volume", hint: "shares", show: whole },
  pe: { label: "P/E ratio", hint: "", show: two },
  market_cap: { label: "Market cap", hint: "₹ crore", show: whole },
  from_high_pct: { label: "From 52-week high", hint: "%, 0 or less", show: signed },
  from_low_pct: { label: "From 52-week low", hint: "%", show: signed },
  iv: { label: "Volatility (IV)", hint: "%", show: (v) => v.toFixed(1) },
  iv_rank: { label: "IV rank", hint: "0 to 100", show: whole },
  oi_change_pct: { label: "Open interest change", hint: "%", show: signed, colored: true },
  option_lots: { label: "Option lots traded", hint: "lots", show: whole },
};

/** Always in the table, as in ScanX. Others join when they are filtered or sorted by. */
export const USUAL_COLUMNS: ScreenerField[] = ["price", "change", "change_pct", "volume", "pe", "market_cap"];

export function blankScreener(id: string): SavedScreener {
  return { id, name: "Untitled screener", indices: [], sectors: [], build_ups: [], conditions: [], sort: "market_cap", descending: true, top: null };
}

export const READY_SCREENERS: readonly SavedScreener[] = [
  { ...blankScreener("ready-top"), name: "Top 20 stocks", top: 20 },
  { ...blankScreener("ready-active"), name: "Most traded today", sort: "volume", top: 20 },
  { ...blankScreener("ready-up"), name: "Biggest rise today", sort: "change_pct", top: 20 },
  { ...blankScreener("ready-down"), name: "Biggest fall today", sort: "change_pct", descending: false, top: 20 },
  { ...blankScreener("ready-near-high"), name: "Near the 52-week high", conditions: [{ field: "from_high_pct", min: -3, max: null }], sort: "from_high_pct" },
  { ...blankScreener("ready-all"), name: "All stocks with options" },
];

export const isReady = (id: string) => id.startsWith("ready-");

/** The stocks a screener finds, in its order. A stock whose figure is not known does not pass a filter on it. */
export function screen(rows: readonly ScreenerRow[], by: SavedScreener): ScreenerRow[] {
  const passing = rows.filter(
    (r) =>
      (by.indices.length === 0 || by.indices.some((i) => r.indices.includes(i))) &&
      (by.sectors.length === 0 || by.sectors.includes(r.sector)) &&
      (by.build_ups.length === 0 || (r.build_up !== null && by.build_ups.includes(r.build_up))) &&
      by.conditions.every(({ field, min, max }) => {
        if (min == null && max == null) return true;
        const value = r[field];
        return value !== null && (min == null || value >= min) && (max == null || value <= max);
      })
  );
  const way = by.descending ? -1 : 1;
  passing.sort((a, b) => {
    const [x, y] = [a[by.sort], b[by.sort]];
    if (x === null || y === null) return x === y ? a.symbol.localeCompare(b.symbol) : x === null ? 1 : -1;
    return (x - y) * way || a.symbol.localeCompare(b.symbol);
  });
  // "Top 20 by change" without any known change would be 20 random names.
  return by.top === null ? passing : passing.filter((r) => r[by.sort] !== null).slice(0, by.top);
}

export function columnsOf(by: SavedScreener): ScreenerField[] {
  return [...new Set<ScreenerField>([...USUAL_COLUMNS, ...by.conditions.map((c) => c.field), by.sort])];
}

/** "Above 1,000", "10 to 20", for a filter's button. */
export function rangeText(field: ScreenerField, min?: number | null, max?: number | null): string {
  const show = (v: number) => (field === "price" ? formatInr(v, 0) : v.toLocaleString("en-IN"));
  if (min != null && max != null) return `${show(min)} to ${show(max)}`;
  if (min != null) return `from ${show(min)}`;
  return max != null ? `up to ${show(max)}` : "any";
}

export const buildUpLabel = (key: keyof typeof BUILD_UPS) => BUILD_UPS[key].label;

/** What is worth saving: everything but the name and the id. */
export function sameFilters(a: SavedScreener, b: SavedScreener): boolean {
  const core = ({ indices, sectors, build_ups, conditions, sort, descending, top }: SavedScreener) =>
    JSON.stringify([indices, sectors, build_ups, conditions.map((c) => [c.field, c.min ?? null, c.max ?? null]), sort, descending, top]);
  return core(a) === core(b);
}
