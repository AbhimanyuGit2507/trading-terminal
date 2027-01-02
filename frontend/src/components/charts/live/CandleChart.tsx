"use client";

import { X } from "lucide-react";
import { type PointerEvent as ReactPointerEvent, useEffect, useMemo, useRef, useState } from "react";
import type { Bar, ChartLine } from "@/lib/api/candles";
import {
  type Part,
  type PriceRange,
  ema,
  hitTest,
  indexToTime,
  moveLine,
  rankLines,
  roundPrice,
  yToPrice,
} from "@/lib/liveChart";
import { EMA_FAST, EMA_SLOW, type Layout, type Mark, type Scene, type View, followIndex, paint } from "./paint";

export type Tool = "RAY" | "TREND" | null;

const MIN_BAR = 1.5;
const MAX_BAR = 40;
const CLICK_PX = 5;

type Drag =
  | { kind: "pan"; right: number }
  | { kind: "zoom"; zoom: number }
  | { kind: "line"; line: ChartLine; part: Part; range: PriceRange; moved: ChartLine }
  | { kind: "mark"; mark: Mark; range: PriceRange; price: number };

export interface CandleChartProps {
  name: string;
  bars: Bar[];
  step: number;
  clock: (t: number) => number;
  lines: ChartLine[];
  marks: Mark[];
  /** Kept outside, so that a tab comes back as it was left. */
  view: View;
  tool: Tool;
  locked: boolean;
  selected: string | null;
  draft: { t: number; p: number } | null;
  empty: string;
  className: string;
  onSelect: (id: string | null) => void;
  onDraw: (t: number, p: number) => void;
  onMoveLine: (line: ChartLine, done: boolean) => void;
  onRemove: (id: string) => void;
  onMoveMark?: (id: string, price: number) => void;
}

export function CandleChart(props: CandleChartProps) {
  const { name, bars, step, clock, lines, marks, view, selected, draft, tool, locked } = props;
  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const cross = useRef<{ x: number; y: number } | null>(null);
  const layout = useRef<Layout | null>(null);
  const drag = useRef<Drag | null>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const press = useRef<{ x: number; y: number; moved: boolean } | null>(null);
  const frame = useRef(0);
  const [away, setAway] = useState(view.end !== null || view.zoom !== 1);
  const [removeAt, setRemoveAt] = useState<{ x: number; y: number } | null>(null);

  const fast = useMemo(() => ema(bars, EMA_FAST.period), [bars]);
  const slow = useMemo(() => ema(bars, EMA_SLOW.period), [bars]);
  const last = bars[bars.length - 1];
  const ranks = useMemo(
    () => (last ? rankLines(lines, clock, last[0], last[4]) : new Map<string, number>()),
    [lines, clock, last]
  );
  const latest = useRef({ ...props, fast, slow, ranks });
  latest.current = { ...props, fast, slow, ranks };

  const redraw = useRef(() => {
    if (frame.current) return;
    frame.current = requestAnimationFrame(() => {
      frame.current = 0;
      const el = canvas.current;
      const ctx = el?.getContext("2d");
      if (!el || !ctx || !el.clientWidth) return;
      const ratio = window.devicePixelRatio || 1;
      const width = el.clientWidth;
      const height = el.clientHeight;
      if (el.width !== Math.round(width * ratio) || el.height !== Math.round(height * ratio)) {
        el.width = Math.round(width * ratio);
        el.height = Math.round(height * ratio);
      }
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      const p = latest.current;
      const d = drag.current;
      const scene: Scene = {
        ...p,
        width,
        height,
        marks: d?.kind === "mark" ? p.marks.map((m) => (m.id === d.mark.id ? { ...m, price: d.price } : m)) : p.marks,
        range: d?.kind === "line" || d?.kind === "mark" ? d.range : null,
        cross: cross.current,
      };
      const drawn = paint(ctx, scene);
      layout.current = drawn;
      setAway(p.view.end !== null || p.view.zoom !== 1);
      const path = drawn.shapes.find((s) => s.id === p.selected)?.path;
      // Three quarters along the part of the line that is in sight.
      const seen = path?.filter((point) => point[1] > 0 && point[1] < drawn.plotHeight) ?? [];
      const [a, b] = [seen[Math.floor((seen.length - 1) * 0.75)], seen[seen.length - 1]];
      const show = a && !p.locked;
      const x = show ? Math.round(Math.min(seen.length === 2 ? a[0] + (b[0] - a[0]) * 0.75 : a[0], drawn.plotWidth - 32)) : null;
      const y = show ? Math.round(a[1] > 50 ? a[1] - 30 : a[1] + 8) : null;
      setRemoveAt((old) => (x === null || y === null ? null : old?.x === x && old.y === y ? old : { x, y }));
    });
  }).current;

  useEffect(redraw, [redraw, bars, clock, lines, marks, selected, draft, tool, locked, view]);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const watch = new ResizeObserver(() => {
      cross.current = null;
      redraw();
    });
    watch.observe(el);

    const onWheel = (e: WheelEvent) => {
      if (!layout.current || !latest.current.bars.length) return;
      e.preventDefault();
      const x = e.clientX - el.getBoundingClientRect().left;
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) panTo(layout.current.right + e.deltaX / latest.current.view.barWidth);
      else zoomBy(Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0015)), x);
    };
    // A finger on a line or on the prices moves that. Anywhere else the page scrolls up and down.
    const onTouch = (e: TouchEvent) => {
      if (e.target instanceof Element && e.target.closest("button")) return;
      const touch = e.touches[0];
      const area = el.getBoundingClientRect();
      const x = touch.clientX - area.left;
      const y = touch.clientY - area.top;
      if (e.touches.length > 1 || x > (layout.current?.plotWidth ?? Infinity) || find(x, y, true)) e.preventDefault();
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    el.addEventListener("touchstart", onTouch, { passive: false });
    return () => {
      watch.disconnect();
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("touchstart", onTouch);
      cancelAnimationFrame(frame.current);
      frame.current = 0;
    };
    // The functions used here read only refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [redraw]);

  const panTo = (right: number) => {
    const p = latest.current;
    const drawn = layout.current;
    if (!drawn) return;
    const newest = followIndex(p.bars, drawn.plotWidth, p.view.barWidth);
    const index = Math.max(right, Math.min(newest, (drawn.plotWidth / p.view.barWidth) * 0.3));
    p.view.end = index >= newest - 0.5 ? null : indexToTime(p.bars, p.step, index);
    drawn.right = Math.min(index, newest); // for the next move of the same frame
    redraw();
  };

  /** Around the pointer, or around the newest bar while the chart follows it. */
  const zoomBy = (factor: number, x: number) => {
    const p = latest.current;
    const drawn = layout.current;
    if (!drawn) return;
    const before = p.view.barWidth;
    p.view.barWidth = Math.min(Math.max(before * factor, MIN_BAR), MAX_BAR);
    if (p.view.end !== null) {
      const fromRight = drawn.plotWidth - x;
      panTo(drawn.right - fromRight / before + fromRight / p.view.barWidth);
    }
    redraw();
  };

  const find = (x: number, y: number, finger: boolean) => {
    const p = latest.current;
    const drawn = layout.current;
    if (!drawn || p.locked || x > drawn.plotWidth) return null;
    const shapes = p.onMoveMark ? drawn.shapes : drawn.shapes.filter((s) => !p.marks.some((m) => m.id === s.id));
    return hitTest(shapes, x, y, finger ? 14 : 6, p.selected);
  };

  const place = (e: ReactPointerEvent) => {
    const area = box.current!.getBoundingClientRect();
    return { x: e.clientX - area.left, y: e.clientY - area.top };
  };

  const timeAt = (x: number) => {
    const drawn = layout.current!;
    return indexToTime(bars, step, Math.round(drawn.right - (drawn.plotWidth - x) / view.barWidth));
  };

  const onPointerDown = (e: ReactPointerEvent) => {
    const drawn = layout.current;
    if (!drawn || !bars.length || e.button > 0) return;
    const at = place(e);
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // The pointer has already gone.
    }
    pointers.current.set(e.pointerId, at);
    if (pointers.current.size > 1) {
      if (press.current) press.current.moved = true; // two fingers zoom and never draw
      if (drag.current?.kind === "line") props.onMoveLine(drag.current.line, false);
      drag.current = null;
      return;
    }
    press.current = { ...at, moved: false };
    const hit = find(at.x, at.y, e.pointerType !== "mouse");
    const line = hit && lines.find((l) => l.id === hit.id);
    const mark = hit && marks.find((m) => m.id === hit.id);
    if (at.x > drawn.plotWidth) drag.current = { kind: "zoom", zoom: view.zoom };
    else if (line) drag.current = { kind: "line", line, part: hit.part, range: drawn.range, moved: line };
    else if (mark) drag.current = { kind: "mark", mark, range: drawn.range, price: mark.price };
    else drag.current = { kind: "pan", right: drawn.right };
  };

  const onPointerMove = (e: ReactPointerEvent) => {
    const drawn = layout.current;
    if (!drawn) return;
    const at = place(e);
    const before = pointers.current.get(e.pointerId);
    const other = [...pointers.current].find(([id]) => id !== e.pointerId)?.[1];
    if (before) pointers.current.set(e.pointerId, at);
    if (before && other) {
      const wide = Math.hypot(at.x - other.x, at.y - other.y) / Math.max(Math.hypot(before.x - other.x, before.y - other.y), 1);
      zoomBy(wide, (at.x + other.x) / 2);
      return;
    }
    const d = drag.current;
    const from = press.current;
    if (!before || !from || !d) {
      const inside = at.x >= 0 && at.x <= drawn.plotWidth && at.y >= 0 && at.y <= drawn.plotHeight;
      cross.current = inside ? at : null;
      if (box.current) {
        box.current.style.cursor = at.x > drawn.plotWidth ? "ns-resize" : find(at.x, at.y, false) ? "move" : "crosshair";
      }
      redraw();
      return;
    }
    if (!from.moved && Math.hypot(at.x - from.x, at.y - from.y) < CLICK_PX) return;
    from.moved = true;
    cross.current = null;
    const priceOf = (y: number, range: PriceRange) => yToPrice(range, drawn.plotHeight, y);
    if (d.kind === "pan") panTo(d.right - (at.x - from.x) / view.barWidth);
    else if (d.kind === "zoom") view.zoom = Math.min(Math.max(d.zoom * Math.exp((at.y - from.y) * 0.008), 0.2), 20);
    else if (d.kind === "mark") d.price = Math.max(roundPrice(priceOf(at.y, d.range)), 0.05);
    else {
      const by = { p: priceOf(at.y, d.range) - priceOf(from.y, d.range) };
      const moved = moveLine(d.line, d.part, { t: timeAt(at.x), p: priceOf(at.y, d.range) }, by);
      if (moved.p1 > 0 && (moved.p2 == null || moved.p2 > 0)) {
        d.moved = moved;
        props.onMoveLine(moved, false);
      }
      if (selected !== d.line.id) props.onSelect(d.line.id);
    }
    redraw();
  };

  const onPointerUp = (e: ReactPointerEvent) => {
    const drawn = layout.current;
    if (!pointers.current.delete(e.pointerId) || pointers.current.size) return;
    const from = press.current;
    const d = drag.current;
    press.current = null;
    drag.current = null;
    if (!drawn || !from || !d) return redraw();
    if (e.type === "pointercancel") {
      if (d.kind === "line") props.onMoveLine(d.line, false);
    } else if (from.moved) {
      if (d.kind === "line" && d.moved !== d.line) props.onMoveLine(d.moved, true);
      if (d.kind === "mark" && d.price !== d.mark.price) props.onMoveMark?.(d.mark.id, d.price);
    } else if (from.x <= drawn.plotWidth && from.y <= drawn.plotHeight) {
      if (tool) props.onDraw(timeAt(from.x), roundPrice(yToPrice(drawn.range, drawn.plotHeight, from.y)));
      else {
        props.onSelect(d.kind === "line" ? d.line.id : null);
        if (e.pointerType !== "mouse") cross.current = { x: from.x, y: from.y };
      }
    }
    redraw();
  };

  return (
    <div
      ref={box}
      className={`relative select-none overflow-hidden rounded-lg border border-slate-800 bg-[#0e1523] ${props.className}`}
      style={{ touchAction: "pan-y", cursor: "crosshair" }}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      onPointerLeave={(e) => {
        if (e.pointerType !== "mouse" || drag.current) return;
        cross.current = null;
        redraw();
      }}
      onDoubleClick={(e) => {
        if (tool || e.clientX - box.current!.getBoundingClientRect().left <= (layout.current?.plotWidth ?? 0)) return;
        view.zoom = 1;
        redraw();
      }}
    >
      <canvas ref={canvas} role="img" aria-label={name} className="absolute inset-0 h-full w-full" />
      {!bars.length && (
        <p className="absolute inset-0 flex items-center justify-center p-6 text-center text-xs text-slate-400">{props.empty}</p>
      )}
      {removeAt && (
        <button
          type="button"
          aria-label="Remove this line"
          title="Remove this line"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={() => selected && props.onRemove(selected)}
          style={{ left: removeAt.x, top: removeAt.y }}
          className="absolute rounded-md border border-slate-600 bg-slate-800 p-1 text-slate-100 hover:bg-rose-700"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      )}
      {away && bars.length > 0 && (
        <button
          type="button"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={() => {
            view.end = null;
            view.zoom = 1;
            redraw();
          }}
          className="absolute bottom-7 right-20 rounded-md border border-slate-600 bg-slate-800/95 px-2 py-1 text-[11px] font-semibold text-slate-100 hover:bg-slate-700"
        >
          Newest
        </button>
      )}
    </div>
  );
}
