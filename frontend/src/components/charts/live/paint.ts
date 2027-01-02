import type { Bar, ChartLine } from "@/lib/api/candles";
import { istTime } from "@/lib/clock";
import { formatPrice } from "@/lib/format";
import {
  indexToTime,
  lineLook,
  priceAt,
  type PriceRange,
  priceRange,
  priceTicks,
  priceToY,
  type Shape,
  timeTicks,
  timeToIndex,
} from "@/lib/liveChart";

export interface Mark {
  id: string;
  kind: "TARGET" | "STOP";
  label: string;
  price: number;
}

/** Which part is in sight. `end` is the time at the right edge, or null to follow the newest bar. */
export interface View {
  barWidth: number;
  end: number | null;
  zoom: number;
}

export const EMA_FAST = { period: 8, color: "#0ea5e9" };
export const EMA_SLOW = { period: 21, color: "#a855f7" };
const UP = "#2c9c82";
const DOWN = "#a85668";
const YELLOW = "#facc15";
const RED = "#dc2626";
const TEXT = "#94a3b8";
const SURFACE = "#0e1523";
const TIME_HEIGHT = 20;
const TAG = 16;
const READOUT = 22; // room for the line with open, high, low and close

export interface Scene {
  width: number;
  height: number;
  bars: Bar[];
  step: number;
  fast: Array<number | null>;
  slow: Array<number | null>;
  lines: ChartLine[];
  ranks: Map<string, number>;
  clock: (t: number) => number;
  marks: Mark[];
  view: View;
  /** Kept still while something is dragged. */
  range: PriceRange | null;
  selected: string | null;
  draft: { t: number; p: number } | null;
  cross: { x: number; y: number } | null;
}

export interface Layout {
  plotWidth: number;
  plotHeight: number;
  range: PriceRange;
  /** Index of the bar at x = plotWidth. */
  right: number;
  shapes: Shape[];
}

/** Empty room after the newest bar, in bars. */
const ahead = (plotWidth: number, barWidth: number) => Math.max(3, Math.round((plotWidth / barWidth) * 0.08));

export const followIndex = (bars: Bar[], plotWidth: number, barWidth: number) =>
  bars.length - 1 + ahead(plotWidth, barWidth);

const font = (ctx: CanvasRenderingContext2D, weight = 400) => {
  ctx.font = `${weight} 11px Inter, system-ui, sans-serif`;
};

const dayLabel = (t: number) =>
  new Date(t * 1000).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });

/** Draws everything and says where it is, so that it can be touched. */
export function paint(ctx: CanvasRenderingContext2D, scene: Scene): Layout {
  const { width, height, bars, step, view, lines, marks, clock, cross } = scene;
  ctx.fillStyle = SURFACE;
  ctx.fillRect(0, 0, width, height);
  font(ctx);
  ctx.textBaseline = "middle";

  const last = bars[bars.length - 1];
  const axisWidth = Math.ceil(ctx.measureText(formatPrice(Math.max(last?.[2] ?? 0, 1000), 2)).width) + 12;
  const plotWidth = Math.max(width - axisWidth, 10);
  const plotHeight = Math.max(height - TIME_HEIGHT, 10);
  const follow = followIndex(bars, plotWidth, view.barWidth);
  const right = view.end === null ? follow : Math.min(timeToIndex(bars, step, view.end), follow);
  const xOf = (index: number) => plotWidth - (right - index) * view.barWidth;
  const from = Math.max(Math.floor(right - plotWidth / view.barWidth) - 1, 0);
  const to = Math.min(Math.ceil(right) + 1, bars.length - 1);
  const fitted = priceRange(
    bars.slice(from, to + 1),
    marks.map((m) => m.price),
    view.zoom
  );
  const above = ((fitted.hi - fitted.lo) * READOUT) / Math.max(plotHeight - READOUT, 1);
  const range = scene.range ?? { lo: fitted.lo, hi: fitted.hi + above };
  const yOf = (price: number) => priceToY(range, plotHeight, price);
  const shapes: Shape[] = [];
  const layout = { plotWidth, plotHeight, range, right, shapes };
  if (!last) return layout;

  // Grid and the two axes
  const ticks = priceTicks(range, plotHeight / 42);
  ctx.lineWidth = 1;
  ctx.strokeStyle = "#1b2536";
  ctx.beginPath();
  for (const price of ticks.prices) {
    const y = Math.round(yOf(price)) + 0.5;
    ctx.moveTo(0, y);
    ctx.lineTo(plotWidth, y);
  }
  ctx.stroke();
  ctx.textAlign = "center";
  for (const tick of timeTicks(bars, from, to, step, view.barWidth, 64)) {
    const x = Math.round(xOf(tick.index)) + 0.5;
    ctx.strokeStyle = tick.newDay ? "#334155" : "#1b2536";
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, plotHeight);
    ctx.stroke();
    const clockText = istTime(tick.t * 1000);
    const text = tick.newDay ? dayLabel(tick.t) : clockText.endsWith(":00") ? clockText.slice(0, 5) : clockText;
    if (x > 20 && x < plotWidth - 16) {
      ctx.fillStyle = tick.newDay ? "#e2e8f0" : TEXT;
      ctx.fillText(text, x, plotHeight + TIME_HEIGHT / 2 + 1);
    }
  }

  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, plotWidth, plotHeight);
  ctx.clip();

  // Candles
  const body = Math.max(1, Math.floor(view.barWidth * 0.72));
  for (let i = from; i <= to; i += 1) {
    const [, open, high, low, close] = bars[i];
    const x = Math.round(xOf(i));
    ctx.fillStyle = close >= open ? UP : DOWN;
    const top = Math.round(yOf(high));
    ctx.fillRect(x, top, 1, Math.max(Math.round(yOf(low)) - top, 1));
    if (body > 1) {
      const y = Math.round(yOf(Math.max(open, close)));
      ctx.fillRect(x - Math.floor(body / 2), y, body, Math.max(Math.round(yOf(Math.min(open, close))) - y, 1));
    }
  }

  // Averages
  for (const [values, { color }] of [
    [scene.slow, EMA_SLOW],
    [scene.fast, EMA_FAST],
  ] as const) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.lineJoin = "round";
    ctx.beginPath();
    let down = false;
    for (let i = from; i <= to; i += 1) {
      const value = values[i];
      if (value == null) continue;
      if (down) ctx.lineTo(xOf(i), yOf(value));
      else ctx.moveTo(xOf(i), yOf(value));
      down = true;
    }
    ctx.stroke();
  }

  // The user's lines, the nearest last so that it lies on top
  const tags: Array<{ y: number; text: string; color: string; ink: string }> = [];
  const byRank = [...lines].sort((a, b) => (scene.ranks.get(b.id) ?? 0) - (scene.ranks.get(a.id) ?? 0));
  for (const line of byRank) {
    const point = (t: number, p: number): [number, number] => [xOf(timeToIndex(bars, step, t)), yOf(p)];
    const start = point(line.t1, line.p1);
    const end = line.t2 != null && line.p2 != null ? point(line.t2, line.p2) : undefined;
    const begin = Math.min(start[0], end?.[0] ?? start[0]);
    const path: Array<[number, number]> = [];
    if (begin < plotWidth) {
      const at = (x: number): [number, number] => {
        const t = indexToTime(bars, step, right - (plotWidth - x) / view.barWidth);
        return [x, yOf(priceAt(line, clock, t))];
      };
      const left = Math.max(begin, 0);
      if (line.kind === "RAY") path.push([left, start[1]], [plotWidth, start[1]]);
      else {
        for (let x = left; x < plotWidth; x += 12) path.push(at(x));
        path.push(at(plotWidth));
      }
    }
    shapes.push({ id: line.id, path, start, end });
    if (!path.length) continue;
    const look = lineLook(scene.ranks.get(line.id) ?? 0);
    const chosen = line.id === scene.selected;
    ctx.strokeStyle = look.color;
    ctx.lineWidth = look.width + (chosen ? 1 : 0);
    ctx.beginPath();
    path.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
    ctx.stroke();
    for (const handle of chosen ? [start, end] : []) {
      if (!handle) continue;
      ctx.beginPath();
      ctx.arc(handle[0], handle[1], 4.5, 0, Math.PI * 2);
      ctx.fillStyle = SURFACE;
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.stroke();
    }
    const price = priceAt(line, clock, last[0]);
    tags.unshift({ y: yOf(price), text: formatPrice(price, 2), color: RED, ink: "#ffffff" });
  }

  if (scene.draft) {
    const x = xOf(timeToIndex(bars, step, scene.draft.t));
    const y = yOf(scene.draft.p);
    ctx.fillStyle = ctx.strokeStyle = "rgb(255, 45, 45)";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.arc(x, y, 4, 0, Math.PI * 2);
    ctx.fill();
    if (cross) {
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.lineTo(cross.x, cross.y);
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  // Stop loss and target
  font(ctx, 600);
  ctx.textAlign = "left";
  const taken: Array<{ x: number; y: number; w: number }> = [];
  for (const mark of marks) {
    const exact = yOf(mark.price);
    const outside = exact < 0 || exact > plotHeight;
    const y = outside ? (exact < 0 ? 1 : plotHeight - 1) : exact;
    if (!outside) {
      ctx.strokeStyle = YELLOW;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(plotWidth, y);
      ctx.stroke();
      shapes.push({ id: mark.id, path: [[0, y], [plotWidth, y]] });
      tags.unshift({ y, text: formatPrice(mark.price, 2), color: YELLOW, ink: "#111827" });
    }
    const text = outside ? `${mark.label} ${formatPrice(mark.price, 2)} ${exact < 0 ? "↑" : "↓"}` : mark.label;
    const w = ctx.measureText(text).width + 8;
    const top = outside && exact < 0 ? READOUT : y < READOUT + TAG ? Math.max(y + 3, READOUT) : y - TAG - 1;
    let x = 6;
    for (let clash; (clash = taken.find((r) => Math.abs(r.y - top) < TAG && x < r.x + r.w && r.x < x + w)); ) {
      x = clash.x + clash.w + 4;
    }
    taken.push({ x, y: top, w });
    ctx.fillStyle = "rgba(14, 21, 35, 0.8)";
    ctx.fillRect(x - 2, top, w, TAG);
    ctx.fillStyle = YELLOW;
    ctx.fillText(text, x + 2, top + TAG / 2 + 1);
  }

  // Last price
  const lastY = yOf(last[4]);
  ctx.strokeStyle = last[4] >= last[1] ? UP : DOWN;
  ctx.lineWidth = 1;
  ctx.setLineDash([2, 3]);
  ctx.beginPath();
  ctx.moveTo(0, Math.round(lastY) + 0.5);
  ctx.lineTo(plotWidth, Math.round(lastY) + 0.5);
  ctx.stroke();
  if (cross) {
    ctx.strokeStyle = "#64748b";
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    const x = Math.round(xOf(Math.round(right - (plotWidth - cross.x) / view.barWidth))) + 0.5;
    ctx.moveTo(x, 0);
    ctx.lineTo(x, plotHeight);
    ctx.moveTo(0, Math.round(cross.y) + 0.5);
    ctx.lineTo(plotWidth, Math.round(cross.y) + 0.5);
    ctx.stroke();
  }
  ctx.setLineDash([]);
  ctx.restore();

  // Prices on the axis. The last price always; the others where there is room, the nearest first.
  font(ctx, 600);
  const used: number[] = [];
  const tag = (y: number, text: string, color: string, ink: string, always = false) => {
    if (!always && (y < 0 || y > plotHeight || used.some((u) => Math.abs(u - y) < TAG))) return;
    const middle = Math.min(Math.max(y, TAG / 2), plotHeight - TAG / 2);
    used.push(middle);
    ctx.fillStyle = color;
    ctx.fillRect(plotWidth + 1, middle - TAG / 2, axisWidth - 1, TAG);
    ctx.fillStyle = ink;
    ctx.textAlign = "right";
    ctx.fillText(text, width - 5, middle + 1);
  };
  if (lastY >= 0 && lastY <= plotHeight) {
    tag(lastY, formatPrice(last[4], 2), last[4] >= last[1] ? "#1f7a66" : "#8a4154", "#ffffff");
  }
  for (const t of tags) tag(t.y, t.text, t.color, t.ink);
  font(ctx);
  ctx.fillStyle = TEXT;
  ctx.textAlign = "right";
  for (const price of ticks.prices) {
    const y = yOf(price);
    const free = y > READOUT + 5 && y < plotHeight - 7 && !used.some((u) => Math.abs(u - y) < 14);
    if (free) ctx.fillText(formatPrice(price, ticks.step < 1 ? 2 : 0), width - 5, y);
  }
  font(ctx, 600);

  const pointed = cross ? bars[Math.round(right - (plotWidth - cross.x) / view.barWidth)] : undefined;
  if (cross) {
    tag(cross.y, formatPrice(range.hi - (cross.y / plotHeight) * (range.hi - range.lo), 2), "#475569", "#ffffff", true);
    if (pointed) {
      const text = `${dayLabel(pointed[0])} ${istTime(pointed[0] * 1000).slice(0, step < 60 ? 8 : 5)}`;
      const w = ctx.measureText(text).width + 12;
      const x = Math.min(Math.max(cross.x - w / 2, 0), plotWidth - w);
      ctx.fillStyle = "#475569";
      ctx.fillRect(x, plotHeight + 1, w, TIME_HEIGHT - 2);
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.fillText(text, x + w / 2, plotHeight + TIME_HEIGHT / 2 + 1);
    }
  }

  // Open, high, low and close of the bar under the pointer, or of the newest one
  const shown = pointed ?? last;
  font(ctx);
  ctx.textAlign = "left";
  let x = 6;
  let y = 11;
  for (const [name, value] of [["O", shown[1]], ["H", shown[2]], ["L", shown[3]], ["C", shown[4]]] as const) {
    const text = formatPrice(value, 2);
    const w = ctx.measureText(`${name} ${text}`).width + 10;
    if (x + w > width && x > 6) {
      x = 6;
      y += 15;
    }
    ctx.fillStyle = "rgba(14, 21, 35, 0.75)";
    ctx.fillRect(x - 3, y - 8, w, 15);
    ctx.fillStyle = TEXT;
    ctx.fillText(name, x, y);
    ctx.fillStyle = "#e2e8f0";
    ctx.fillText(text, x + ctx.measureText(`${name} `).width, y);
    x += w;
  }
  return layout;
}
