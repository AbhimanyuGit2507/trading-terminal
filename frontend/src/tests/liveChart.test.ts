import { describe, expect, it } from "vitest";
import type { Bar, Candles, ChartLine } from "@/lib/api/candles";
import {
  askSince,
  chartClock,
  distanceToSegment,
  ema,
  hitTest,
  indexToTime,
  lineLook,
  mergeCandles,
  mergeTail,
  moveLine,
  priceAt,
  priceRange,
  priceTicks,
  priceToY,
  rankLines,
  roundPrice,
  timeTicks,
  timeToIndex,
  yToPrice,
} from "@/lib/liveChart";

const ist = (text: string) => Date.parse(`${text}+05:30`) / 1000;
const OPEN = ist("2026-11-25T09:15:00"); // a Wednesday
const flat = (t: number, price = 100): Bar => [t, price, price + 2, price - 2, price + 1];
const run = (from: number, count: number, step: number): Bar[] => Array.from({ length: count }, (_, i) => flat(from + i * step, 100 + i));
const ray = (id: string, p1: number): ChartLine => ({ id, kind: "RAY", t1: OPEN, p1, t2: null, p2: null });
const trend = (t1: number, p1: number, t2: number, p2: number): ChartLine => ({ id: "t", kind: "TREND", t1, p1, t2, p2 });

describe("keeping the candles up to date", () => {
  const old = run(OPEN, 4, 60);

  it("replaces the candle that is still changing and adds new ones", () => {
    const tail = [flat(OPEN + 180, 500), flat(OPEN + 240, 501)];
    expect(mergeTail(old, tail)).toEqual([...old.slice(0, 3), ...tail]);
    expect(mergeTail([], tail)).toEqual(tail);
  });

  it("gives the same list back when nothing is new, so nothing is drawn again", () => {
    expect(mergeTail(old, [])).toBe(old);
    expect(mergeTail(old, old.slice(2))).toBe(old);
    const have: Candles = { symbol: "NIFTY", live: true, s5: [], m1: old, m5: old };
    expect(mergeCandles(have, { ...have, m1: old.slice(3), m5: [] }, false)).toBe(have);
    expect(mergeCandles(have, { ...have, live: false }, false)).not.toBe(have);
  });

  it("asks for the last seconds, sometimes for ten minutes, and for everything while yesterday is missing", () => {
    const now = OPEN + 600;
    const have: Candles = { symbol: "NIFTY", live: true, s5: [flat(now - 5)], m1: [flat(OPEN - 86_400), flat(now - 60)], m5: [] };
    expect(askSince(null, 0, now)).toBeUndefined();
    expect(askSince(have, 1, now)).toBe(now - 15);
    expect(askSince(have, 30, now)).toBe(now - 605);
    expect(askSince({ ...have, m1: [flat(OPEN)] }, 60, now)).toBeUndefined();
    expect(askSince({ ...have, m1: [flat(OPEN)] }, 61, now)).toBe(now - 15);
  });
});

it("averages the closes, and has no value before there are enough of them", () => {
  const bars = [1, 2, 3, 4, 8].map((close, i): Bar => [i, close, close, close, close]);
  expect(ema(bars, 3)).toEqual([null, null, 2, 3, 5.5]);
  expect(ema(bars.slice(0, 2), 3)).toEqual([null, null]);
});

describe("time and bars", () => {
  const yesterday = ist("2026-11-23T15:28:00"); // the 24th is a holiday
  const m1 = [...run(yesterday, 2, 60), ...run(OPEN, 10, 60)];

  it("takes out the night", () => {
    expect(timeToIndex(m1, 60, yesterday + 60)).toBe(1);
    expect(timeToIndex(m1, 60, yesterday + 90)).toBe(1.5);
    expect(timeToIndex(m1, 60, OPEN - 3600)).toBe(2);
    expect(timeToIndex(m1, 60, OPEN + 30)).toBe(2.5);
    expect(timeToIndex(m1, 60, OPEN + 11 * 60)).toBe(13);
    expect(timeToIndex(m1, 60, yesterday - 120)).toBe(-2);
  });

  it("finds the way back", () => {
    for (const index of [-3, 0, 1, 2.5, 11, 15]) expect(timeToIndex(m1, 60, indexToTime(m1, 60, index))).toBeCloseTo(index);
  });

  it("gives a trend line one price at a moment, whatever the length of the candles", () => {
    const clock = chartClock(m1);
    const line = trend(yesterday, 100, OPEN, 104); // two trading minutes, two points each
    expect(priceAt(line, clock, yesterday + 60)).toBe(102);
    expect(priceAt(line, clock, OPEN + 120)).toBe(108);
    expect(priceAt(ray("a", 50), clock, OPEN + 120)).toBe(50);
  });

  it("does not bend a line whose first point is no longer loaded", () => {
    const start = ist("2026-11-23T15:20:00");
    const line = trend(start, 100, OPEN + 300, 115);
    const all = chartClock([...run(start, 10, 60), ...run(OPEN, 10, 60)]);
    const today = chartClock(run(OPEN, 10, 60), new Set(["2026-11-24"]));
    expect(priceAt(line, all, OPEN + 120)).toBeCloseTo(112);
    expect(priceAt(line, today, OPEN + 120)).toBeCloseTo(112);
  });

  it("writes times at full minutes and at a new day, with room between them", () => {
    const ticks = timeTicks(m1, 0, m1.length - 1, 60, 10, 30);
    expect(ticks.map((t) => [t.index, t.newDay])).toEqual([[2, true], [7, false]]);
    expect(ticks[1].t).toBe(OPEN + 300);
  });
});

describe("support and resistance", () => {
  it("makes the nearest line the brightest and thickest", () => {
    const ranks = rankLines([ray("far", 150), ray("near", 101), ray("middle", 90)], chartClock([]), OPEN, 100);
    expect(["near", "middle", "far"].map((id) => ranks.get(id))).toEqual([0, 1, 2]);
    expect(lineLook(0).width).toBeGreaterThan(lineLook(1).width);
    const strength = (rank: number) => Number(/, ([\d.]+)\)$/.exec(lineLook(rank).color)?.[1]);
    expect(strength(1)).toBeGreaterThan(strength(2));
    expect(strength(39)).toBeGreaterThanOrEqual(0.55); // still readable
  });

  it("finds the line under the pointer, and first the ends of the selected one", () => {
    expect(distanceToSegment(5, 3, [0, 0], [10, 0])).toBe(3);
    expect(distanceToSegment(13, 4, [0, 0], [10, 0])).toBe(5);
    const shapes = [
      { id: "a", path: [[0, 10], [100, 10]] as Array<[number, number]>, start: [0, 10] as [number, number] },
      { id: "b", path: [[0, 14], [100, 14]] as Array<[number, number]> },
    ];
    expect(hitTest(shapes, 50, 13, 6, null)).toEqual({ id: "b", part: "body" });
    expect(hitTest(shapes, 50, 30, 6, null)).toBeNull();
    expect(hitTest(shapes, 3, 13, 6, "a")).toEqual({ id: "a", part: "start" });
  });

  it("moves a whole line up and down, or one of its points", () => {
    const line = trend(OPEN, 100, OPEN + 60, 110);
    expect(moveLine(line, "body", { t: 1, p: 1 }, { p: 2.52 })).toEqual(trend(OPEN, 102.5, OPEN + 60, 112.5));
    expect(moveLine(line, "end", { t: OPEN + 120, p: 111 }, { p: 0 })).toEqual(trend(OPEN, 100, OPEN + 120, 111));
    expect(moveLine(line, "end", { t: OPEN, p: 111 }, { p: 0 })).toBe(line); // never straight up
    expect(roundPrice(24010.1234)).toBe(24010.1);
  });
});

describe("the price scale", () => {
  const bars = [flat(0, 100), flat(1, 110)];

  it("shows all candles, and a mark only when they keep enough room", () => {
    const range = priceRange(bars, []);
    expect(range.lo).toBeLessThan(98);
    expect(range.hi).toBeGreaterThan(112);
    expect(priceRange(bars, [120]).hi).toBeGreaterThan(120);
    expect(priceRange(bars, [500])).toEqual(range);
    expect(priceRange([], [])).toEqual({ lo: 0, hi: 1 });
  });

  it("turns prices into places and back", () => {
    const range = { lo: 100, hi: 200 };
    expect(priceToY(range, 50, 150)).toBe(25);
    expect(yToPrice(range, 50, 25)).toBe(150);
  });

  it("writes round prices", () => {
    expect(priceTicks({ lo: 101, hi: 149 }, 5).prices).toEqual([110, 120, 130, 140]);
    expect(priceTicks({ lo: 100, hi: 100.1 }, 5).step).toBe(0.05);
  });
});
