"use client";

import { Lock, LockOpen, Minus, Trash2, TrendingUp } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CARD, Choice, Problem } from "@/components/ui/panel";
import type { Bar, ChartLine } from "@/lib/api/candles";
import { formatIstDateTime } from "@/lib/format";
import { MAX_LINES, chartClock } from "@/lib/liveChart";
import { NO_PRICE, showPrice } from "@/lib/prices";
import { useMarketStore } from "@/stores/marketStore";
import { CandleChart, type Tool } from "./CandleChart";
import { EMA_FAST, EMA_SLOW, type Mark, type View } from "./paint";
import { useCandles } from "./useCandles";
import { useLines } from "./useLines";

const SERIES = [
  { key: "s5", tab: "5 sec", name: "5-second", step: 5, empty: "No 5-second candles yet. They are built from live prices while the market is open." },
  { key: "m1", tab: "1 min", name: "1-minute", step: 60, empty: "No prices from Dhan yet." },
  { key: "m5", tab: "5 min", name: "5-minute", step: 300, empty: "No prices from Dhan yet." },
] as const;

type Key = (typeof SERIES)[number]["key"];
type Tab = Key | "all";
const TABS: ReadonlyArray<{ value: Tab; label: string }> = [
  ...SERIES.map((s) => ({ value: s.key, label: s.tab })),
  { value: "all", label: "All" },
];
const NO_BARS: Bar[] = [];
const NO_LINES: ChartLine[] = [];

const newView = (): View => ({ barWidth: 7, end: null, zoom: 1 });
const newViews = (): Record<Key, View> => ({ s5: newView(), m1: newView(), m5: newView() });

function ToolButton({
  label,
  name = label,
  on,
  disabled,
  onClick,
  children,
}: {
  label: string;
  name?: string;
  on?: boolean;
  disabled?: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={name}
      title={name}
      aria-pressed={on}
      disabled={disabled}
      onClick={onClick}
      className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1.5 text-[11px] font-semibold disabled:opacity-40 ${
        on ? "border-blue-500 bg-blue-600 text-white" : "border-slate-700 bg-slate-900 text-slate-200 hover:bg-slate-800"
      }`}
    >
      {children}
      {label}
    </button>
  );
}

function Legend({ color, label }: { color: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      <span aria-hidden className="h-0.5 w-3.5 rounded" style={{ background: color }} />
      {label}
    </span>
  );
}

/** Candles of 5 seconds, 1 minute and 5 minutes with the user's own lines, the stop loss and the target. */
export function LiveCharts({
  symbol,
  marks,
  onMoveMark,
}: {
  symbol: string;
  marks: Mark[];
  onMoveMark?: (id: string, price: number) => void;
}) {
  const { candles, problem } = useCandles(symbol);
  const drawn = useLines(symbol);
  const holidays = useMarketStore((s) => s.marketSchedule?.holidays);
  const [tab, setTab] = useState<Tab>("m1");
  const [tool, setTool] = useState<Tool>(null);
  const [draft, setDraft] = useState<{ t: number; p: number } | null>(null);
  const [selected, setSelected] = useState<string | null>(null);

  const views = useRef({ symbol, by: newViews() });
  if (views.current.symbol !== symbol) views.current = { symbol, by: newViews() };
  useEffect(() => {
    setDraft(null);
    setSelected(null);
  }, [symbol]);

  const lines = drawn.data?.lines ?? NO_LINES;
  const locked = drawn.data?.locked ?? false;
  const m1 = candles?.m1 ?? NO_BARS;
  const clock = useMemo(() => chartClock(m1, new Set(holidays)), [m1, holidays]);
  const full = lines.length >= MAX_LINES;

  const { data, change } = drawn;
  const setLines = (next: ChartLine[], store: boolean) => data && change({ ...data, lines: next }, store);
  const remove = useCallback(
    (id: string) => {
      if (!data || data.locked) return;
      change({ ...data, lines: data.lines.filter((l) => l.id !== id) }, true);
      setSelected(null);
    },
    [data, change]
  );

  useEffect(() => {
    if (!selected && !tool) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLElement && e.target.closest("input, textarea, select, dialog, [contenteditable]")) return;
      if (e.key === "Escape") {
        if (draft) setDraft(null);
        else if (tool) setTool(null);
        else setSelected(null);
      } else if (selected && (e.key === "Delete" || e.key === "Backspace")) {
        e.preventDefault();
        remove(selected);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selected, tool, draft, remove]);

  const draw = (t: number, p: number) => {
    if (!data || full || p <= 0) return;
    const id = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
    if (tool === "RAY") {
      // A double click must not leave two lines on top of each other.
      if (lines.some((l) => l.kind === "RAY" && Math.abs(l.p1 - p) <= 0.05)) return;
      setLines([...lines, { id, kind: "RAY", t1: t, p1: p, t2: null, p2: null }], true);
    } else if (!draft) setDraft({ t, p });
    else if (t !== draft.t) {
      const [a, b] = t > draft.t ? [draft, { t, p }] : [{ t, p }, draft];
      setLines([...lines, { id, kind: "TREND", t1: a.t, p1: a.p, t2: b.t, p2: b.p }], true);
      setDraft(null);
    }
  };

  const pick = (next: Tool) => {
    setTool(tool === next ? null : next);
    setDraft(null);
    setSelected(null);
  };

  const newest = m1[m1.length - 1] ?? candles?.s5[candles.s5.length - 1];
  const shown = tab === "all" ? SERIES : SERIES.filter((s) => s.key === tab);
  const hint = full
    ? `${MAX_LINES} lines are the most. Remove one to draw another.`
    : tool === "RAY"
      ? "Each click on the chart draws a line. Press Horizontal again to stop."
      : tool === "TREND"
        ? draft
          ? "Now click the second point."
          : "Click two points on the chart. Press Trend again to stop."
        : null;

  return (
    <section aria-label={`Live charts of ${symbol}`} className={`${CARD} min-w-0`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs">
          <span className="font-bold text-slate-100">{symbol}</span>{" "}
          <span className="font-mono tabular-nums text-slate-100">{newest ? showPrice(newest[4]) : NO_PRICE}</span>
          <div className="text-[11px] text-slate-400">
            {candles?.live ? (
              <span className="text-emerald-400">Live</span>
            ) : newest ? (
              `Not live. Last candle ${formatIstDateTime(new Date(newest[0] * 1000).toISOString())}`
            ) : (
              "Not live"
            )}
          </div>
        </div>
        <Choice label="Candle length" options={TABS} value={tab} onChange={setTab} />
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <ToolButton label="Horizontal" name="Draw horizontal lines" on={tool === "RAY"} disabled={!data} onClick={() => pick("RAY")}>
          <Minus className="h-3.5 w-3.5" />
        </ToolButton>
        <ToolButton label="Trend" name="Draw trend lines" on={tool === "TREND"} disabled={!data} onClick={() => pick("TREND")}>
          <TrendingUp className="h-3.5 w-3.5" />
        </ToolButton>
        <ToolButton
          label={locked ? "Locked" : "Lock"}
          name={locked ? "Lines are locked. Press to unlock" : "Lock all lines so that they can't be moved"}
          on={locked}
          disabled={!data}
          onClick={() => {
            if (data) change({ ...data, locked: !locked }, true);
            setSelected(null);
          }}
        >
          {locked ? <Lock className="h-3.5 w-3.5" /> : <LockOpen className="h-3.5 w-3.5" />}
        </ToolButton>
        <ToolButton
          label="Remove all"
          name="Remove all lines"
          disabled={!lines.length || locked}
          onClick={() => {
            const count = lines.length === 1 ? "the line" : `all ${lines.length} lines`;
            if (!window.confirm(`Remove ${count} you drew on ${symbol}? This can't be undone.`)) return;
            setLines([], true);
            setSelected(null);
          }}
        >
          <Trash2 className="h-3.5 w-3.5" />
        </ToolButton>
        <span className="ml-auto flex gap-2.5 text-[11px] text-slate-300">
          <Legend color={EMA_FAST.color} label={`EMA ${EMA_FAST.period}`} />
          <Legend color={EMA_SLOW.color} label={`EMA ${EMA_SLOW.period}`} />
        </span>
      </div>
      {hint && (
        <p role="status" className="mt-1.5 text-[11px] text-slate-300">
          {hint}
        </p>
      )}
      <Problem text={problem ?? drawn.problem} />

      <div className="mt-2 space-y-2">
        {shown.map((s) => (
          <div key={s.key}>
            {tab === "all" && <h3 className="mb-1 text-[11px] font-semibold text-slate-300">{s.tab}</h3>}
            <CandleChart
              key={symbol}
              name={`${s.name} candles of ${symbol}`}
              bars={candles?.[s.key] ?? NO_BARS}
              step={s.step}
              clock={clock}
              lines={lines}
              marks={marks}
              view={views.current.by[s.key]}
              tool={full ? null : tool}
              locked={locked}
              selected={selected}
              draft={draft}
              empty={candles ? s.empty : problem ? "No candles yet." : "Loading candles…"}
              className={tab === "all" ? "h-[200px]" : "h-[min(60dvh,420px)] min-h-[260px]"}
              onSelect={setSelected}
              onDraw={draw}
              onMoveLine={(line, done) => setLines(lines.map((l) => (l.id === line.id ? line : l)), done)}
              onRemove={remove}
              onMoveMark={onMoveMark}
            />
          </div>
        ))}
      </div>
    </section>
  );
}
