import type { Bar, Candles, ChartLine } from "@/lib/api/candles";

/** The arithmetic behind the live candle charts. Times are unix seconds; x positions count bars. */

export const MAX_LINES = 40;
const IST_S = 19_800;
const DAY_S = 86_400;

// --- Data ---

/** Put newer bars in place of the old ones they cover. Gives back the same list when nothing changed. */
export function mergeTail(old: Bar[], tail: Bar[]): Bar[] {
  if (!tail.length) return old;
  let keep = old.length;
  while (keep > 0 && old[keep - 1][0] >= tail[0][0]) keep -= 1;
  const same =
    old.length - keep === tail.length && tail.every((bar, i) => bar.every((value, k) => value === old[keep + i][k]));
  return same ? old : [...old.slice(0, keep), ...tail];
}

export function mergeCandles(old: Candles | null, next: Candles, whole: boolean): Candles {
  if (!old || whole) return next;
  const s5 = mergeTail(old.s5, next.s5);
  const m1 = mergeTail(old.m1, next.m1);
  const m5 = mergeTail(old.m5, next.m5);
  return s5 === old.s5 && m1 === old.m1 && m5 === old.m5 && next.live === old.live ? old : { ...next, s5, m1, m5 };
}

const istDay = (t: number) => Math.floor((t + IST_S) / DAY_S);

/**
 * From when on to ask, or undefined for everything. Mostly the last seconds. Now and then the last ten
 * minutes, because Dhan's own candles replace ours. Everything while the day before is still missing.
 */
export function askSince(have: Candles | null, round: number, now: number): number | undefined {
  if (!have?.m1.length) return undefined;
  if (istDay(have.m1[0][0]) >= istDay(now) && round % 60 === 0) return undefined;
  const last = Math.max(...[have.s5, have.m1, have.m5].map((bars) => bars[bars.length - 1]?.[0] ?? 0));
  return last - (round % 30 === 0 ? 600 : 10);
}

/** Exponential average of the closes. It starts from the plain average of the first `period` bars. */
export function ema(bars: Bar[], period: number): Array<number | null> {
  const out: Array<number | null> = [];
  const weight = 2 / (period + 1);
  let value = 0;
  bars.forEach((bar, i) => {
    if (i < period) value += bar[4] / period;
    else value += (bar[4] - value) * weight;
    out.push(i < period - 1 ? null : value);
  });
  return out;
}

// --- Time and bars ---

/** How many bars start at or before t. */
function countUntil(bars: Bar[], t: number): number {
  let lo = 0;
  let hi = bars.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (bars[mid][0] <= t) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** The place of a moment among the bars. Nights and gaps take no room. */
export function timeToIndex(bars: Bar[], step: number, t: number): number {
  if (!bars.length) return 0;
  const i = countUntil(bars, t) - 1;
  if (i < 0) return (t - bars[0][0]) / step;
  const past = (t - bars[i][0]) / step;
  return i === bars.length - 1 ? i + past : i + Math.min(past, 1);
}

export function indexToTime(bars: Bar[], step: number, index: number): number {
  if (!bars.length) return 0;
  const i = Math.min(Math.max(Math.floor(index), 0), bars.length - 1);
  return bars[i][0] + (index - i) * step;
}

const SESSION_MIN = 375;

/** Trading minutes since long ago, without nights, weekends and holidays. */
function tradingMinutes(t: number, holidays: ReadonlySet<string>, from: number): number {
  const day = istDay(t);
  let days = 0;
  for (let d = istDay(from); d < day; d += 1) {
    const weekday = (d + 4) % 7; // 1 January 1970 was a Thursday
    if (weekday !== 0 && weekday !== 6 && !holidays.has(new Date(d * DAY_S * 1000).toISOString().slice(0, 10))) days += 1;
  }
  const minute = (t + IST_S - day * DAY_S) / 60 - 555; // from 9:15
  return days * SESSION_MIN + Math.min(Math.max(minute, 0), SESSION_MIN);
}

/**
 * One clock for all three charts, so that a trend line has the same price at the same moment on each.
 * It counts the 1-minute bars, and trading hours for the time before them.
 */
export function chartClock(m1: Bar[], holidays: ReadonlySet<string> = new Set()): (t: number) => number {
  const first = m1[0]?.[0];
  return (t) =>
    first !== undefined && t < first
      ? tradingMinutes(t, holidays, t) - tradingMinutes(first, holidays, t)
      : timeToIndex(m1, 60, t);
}

/** The price of a line at a moment. */
export function priceAt(line: ChartLine, clock: (t: number) => number, t: number): number {
  if (line.kind === "RAY" || line.t2 == null || line.p2 == null) return line.p1;
  const from = clock(line.t1);
  const span = clock(line.t2) - from;
  return span === 0 ? line.p2 : line.p1 + ((line.p2 - line.p1) * (clock(t) - from)) / span;
}

/** 0 for the line nearest to the price, 1 for the next, and so on. */
export function rankLines(lines: ChartLine[], clock: (t: number) => number, now: number, price: number): Map<string, number> {
  const far = lines.map((l) => ({ id: l.id, by: Math.abs(priceAt(l, clock, now) - price) }));
  return new Map(far.sort((a, b) => a.by - b.by).map((l, rank) => [l.id, rank]));
}

/** Bright red and thick for the nearest line, then duller step by step, but always readable. */
export function lineLook(rank: number): { color: string; width: number } {
  if (rank === 0) return { color: "rgb(255, 45, 45)", width: 2.5 };
  return { color: `rgba(239, 68, 68, ${Math.max(0.55, 0.95 - rank * 0.1).toFixed(2)})`, width: 1.5 };
}

// --- Scales ---

export interface PriceRange {
  lo: number;
  hi: number;
}

/** The prices to show: the bars in sight, and marks that don't squeeze the candles too much. */
export function priceRange(bars: Bar[], marks: number[], zoom = 1): PriceRange {
  if (!bars.length) return { lo: 0, hi: 1 };
  let lo = Math.min(...bars.map((b) => b[3]));
  let hi = Math.max(...bars.map((b) => b[2]));
  const most = Math.max(hi - lo, hi * 0.0004) * 2.5;
  const outside = (price: number) => Math.max(lo - price, price - hi);
  for (const price of [...marks].sort((a, b) => outside(a) - outside(b))) {
    const wider = { lo: Math.min(lo, price), hi: Math.max(hi, price) };
    if (wider.hi - wider.lo <= most) ({ lo, hi } = wider);
  }
  const half = Math.max((hi - lo) / 2, hi * 0.0001) * 1.12 * zoom;
  const middle = (hi + lo) / 2;
  return { lo: middle - half, hi: middle + half };
}

export const priceToY = (range: PriceRange, height: number, price: number) =>
  ((range.hi - price) / (range.hi - range.lo)) * height;
export const yToPrice = (range: PriceRange, height: number, y: number) =>
  range.hi - (y / height) * (range.hi - range.lo);

/** Prices move in steps of 5 paise. */
export const roundPrice = (price: number) => Math.round(Math.round(price * 20) * 5) / 100;

export function priceTicks(range: PriceRange, most: number): { step: number; prices: number[] } {
  const rough = (range.hi - range.lo) / Math.max(most, 1);
  const base = 10 ** Math.floor(Math.log10(rough));
  const step = Math.max(0.05, base * ([1, 2, 5, 10].find((k) => k * base >= rough) ?? 10));
  const prices: number[] = [];
  for (let n = Math.ceil(range.lo / step); n * step <= range.hi; n += 1) prices.push(n * step);
  return { step, prices };
}

const TIME_STEPS = [15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14_400, DAY_S];

/** Where to write the time below the bars: at full minutes or hours, and at each new day. */
export function timeTicks(
  bars: Bar[],
  from: number,
  to: number,
  step: number,
  barWidth: number,
  room: number
): Array<{ index: number; t: number; newDay: boolean }> {
  const every = TIME_STEPS.find((s) => (s / step) * barWidth >= room) ?? DAY_S;
  const found: Array<{ index: number; t: number; newDay: boolean }> = [];
  for (let i = Math.max(from, 1); i <= Math.min(to, bars.length - 1); i += 1) {
    const t = bars[i][0];
    const before = bars[i - 1][0];
    const newDay = istDay(t) !== istDay(before);
    if (!newDay && Math.floor((t + IST_S) / every) === Math.floor((before + IST_S) / every)) continue;
    const last = found[found.length - 1];
    if (last && (i - last.index) * barWidth < room) {
      if (!newDay) continue;
      found.pop();
    }
    found.push({ index: i, t, newDay });
  }
  return found;
}

// --- Touching lines ---

export type Part = "start" | "end" | "body";

/** A line or mark as it is drawn: its path, and the points that can be taken hold of. */
export interface Shape {
  id: string;
  path: Array<[number, number]>;
  start?: [number, number];
  end?: [number, number];
}

export function distanceToSegment(x: number, y: number, [ax, ay]: [number, number], [bx, by]: [number, number]): number {
  const length = (bx - ax) ** 2 + (by - ay) ** 2;
  const along = length === 0 ? 0 : Math.min(Math.max(((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / length, 0), 1);
  return Math.hypot(x - ax - along * (bx - ax), y - ay - along * (by - ay));
}

/** What is under the pointer. The end points of the selected line come first. */
export function hitTest(
  shapes: Shape[],
  x: number,
  y: number,
  reach: number,
  selected: string | null
): { id: string; part: Part } | null {
  const chosen = shapes.find((s) => s.id === selected);
  for (const part of ["end", "start"] as const) {
    const point = chosen?.[part];
    if (chosen && point && Math.hypot(x - point[0], y - point[1]) <= reach + 3) return { id: chosen.id, part };
  }
  let best: { id: string; part: Part } | null = null;
  let nearest = reach;
  for (const shape of shapes) {
    for (let i = 1; i < shape.path.length; i += 1) {
      const d = distanceToSegment(x, y, shape.path[i - 1], shape.path[i]);
      if (d <= nearest) {
        nearest = d;
        best = { id: shape.id, part: "body" };
      }
    }
  }
  return best;
}

/** The line after it, or one of its points, was dragged to another time and price. */
export function moveLine(line: ChartLine, part: Part, to: { t: number; p: number }, by: { p: number }): ChartLine {
  if (part === "start") return to.t === line.t2 ? line : { ...line, t1: to.t, p1: roundPrice(to.p) };
  if (part === "end") return to.t === line.t1 ? line : { ...line, t2: to.t, p2: roundPrice(to.p) };
  return { ...line, p1: roundPrice(line.p1 + by.p), p2: line.p2 == null ? null : roundPrice(line.p2 + by.p) };
}
