"use client";

import { Lock, LockOpen, Plus, X } from "lucide-react";
import { type KeyboardEvent, type PointerEvent, useRef, useState } from "react";
import { BUTTON, Choice, FIELD, NumberBox, Problem, errorText } from "@/components/ui/panel";
import { removeIntradayLevel, setIntradayMarker } from "@/lib/api/client";
import type { IntradayLevel, IntradayRun, IntradayRunKey, RunMode } from "@/lib/api/types";
import { formatInr, formatSignedInr, pnlColor } from "@/lib/format";
import {
  MARKERS,
  type MarkerKey,
  type MarkerUnit,
  firstPlace,
  markerLabel,
  markerOf,
  markerText,
  markersOf,
  pct,
  sliderRange,
  stepOf,
  toStep,
  unitOf,
} from "@/lib/intradayRuns";
import { useIntradayStore } from "@/stores/intradayStore";

const LOCK_KEY = "tradefastly-slider-locked";
const LOOK: Record<MarkerKey, string> = {
  UP: "border-emerald-400 bg-emerald-950 text-emerald-200",
  DOWN: "border-rose-400 bg-rose-950 text-rose-200",
  TARGET: "border-yellow-400 bg-yellow-950 text-yellow-200",
  STOP: "border-yellow-400 bg-yellow-950 text-yellow-200",
  TRAIL: "border-yellow-400 border-dashed bg-yellow-950 text-yellow-200",
};
const STEM: Record<MarkerKey, string> = { UP: "bg-emerald-400", DOWN: "bg-rose-400", TARGET: "bg-yellow-400", STOP: "bg-yellow-400", TRAIL: "bg-yellow-400" };
const number = (v: number) => new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 }).format(v);

function readLocked(): boolean {
  try {
    return window.localStorage.getItem(LOCK_KEY) === "1";
  } catch {
    return false;
  }
}

const ACTS: Record<RunMode, string> = {
  MANUAL: "Manual: at a marker the app only shows that it is reached.",
  ASSISTED: "Assisted: at a marker an alarm rings, and one click does it.",
  AUTOMATIC: "Automatic: at a marker the app acts by itself.",
};

/** Marks on a line where the strategy should open or close. Reaching one does the same as the big button. */
export function MarkerSlider({ where, run, mode, asks, spot, levels, boost, matchPremium, canEnter }: {
  where: IntradayRunKey;
  run: IntradayRun | null;
  mode: RunMode;
  asks: boolean;
  spot: number;
  levels: IntradayLevel[];
  boost: boolean;
  matchPremium: boolean;
  /** Which directions have legs in this strategy. */
  canEnter: { UP: boolean; DOWN: boolean };
}) {
  const { took, load } = useIntradayStore();
  const [unit, setUnit] = useState<MarkerUnit>("INDEX");
  const [locked, setLocked] = useState(readLocked);
  const [drafts, setDrafts] = useState<Partial<Record<MarkerKey, { value: number | null; unit: MarkerUnit }>>>({});
  const [busy, setBusy] = useState<MarkerKey | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const track = useRef<HTMLDivElement>(null);
  const drag = useRef<{ key: MarkerKey; range: { min: number; max: number }; moved: boolean; value: number } | null>(null);
  const [dragging, setDragging] = useState<MarkerKey | null>(null);

  const set = markersOf(levels, run?.id);
  const now = unit === "INDEX" ? spot : (run?.pnl_pct ?? 0);
  const step = stepOf(unit, spot);
  const keys = MARKERS.map((m) => m.key).filter((k) => set[k] || drafts[k]);
  const valueOf = (key: MarkerKey): { value: number | null; unit: MarkerUnit } | null => {
    const draft = drafts[key];
    if (draft) return draft;
    const level = set[key];
    return level ? { value: level.level, unit: unitOf(level) } : null;
  };
  const shown = keys.flatMap((key) => {
    const v = valueOf(key);
    return v && v.unit === unit && v.value !== null ? [{ key, value: v.value }] : [];
  });
  const range = drag.current?.range ?? sliderRange(unit, now, shown.map((s) => s.value));
  const ready = unit === "PCT" || spot > 0;
  const at = (value: number) => Math.min(100, Math.max(0, ((value - range.min) / (range.max - range.min)) * 100));
  const inUnit = (value: number, u: MarkerUnit) => (u === "INDEX" ? number(value) : pct(value));

  const put = (key: MarkerKey, value: number | null, u: MarkerUnit) => setDrafts((d) => ({ ...d, [key]: { value, unit: u } }));
  const forget = (key: MarkerKey) => setDrafts(({ [key]: _, ...rest }) => rest);

  const save = async (key: MarkerKey, value: number | null, u: MarkerUnit) => {
    if (value === null || busy) return;
    setBusy(key);
    setProblem(null);
    try {
      took(
        await setIntradayMarker({
          ...where,
          ...markerOf(key),
          id: crypto.randomUUID(),
          run_id: run?.id ?? null,
          unit: u,
          level: value,
          boost: key === "UP" || key === "DOWN" ? boost : false,
          match_premium: matchPremium,
        })
      );
      forget(key);
    } catch (err) {
      setProblem(errorText(err));
      if (set[key]) forget(key); // back to where it still is
      void load();
    } finally {
      setBusy(null);
    }
  };
  const remove = async (key: MarkerKey) => {
    forget(key);
    const level = set[key];
    if (!level) return;
    setBusy(key);
    setProblem(null);
    try {
      took(await removeIntradayLevel(level.id));
    } catch (err) {
      setProblem(errorText(err));
      void load();
    } finally {
      setBusy(null);
    }
  };
  const add = (key: MarkerKey) => {
    const u = key === "UP" || key === "DOWN" ? "INDEX" : unit;
    if (u !== unit) setUnit(u);
    setProblem(null);
    put(key, firstPlace(key, u, u === "INDEX" ? spot : now, run?.running ?? []), u);
  };

  const movable = (key: MarkerKey) => !locked && busy === null && (!set[key] || ["WAITING", "REACHED"].includes(set[key].status));
  const down = (key: MarkerKey, value: number) => (e: PointerEvent<HTMLElement>) => {
    if (!movable(key)) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { key, range, moved: false, value };
    setDragging(key);
  };
  const move = (e: PointerEvent<HTMLElement>) => {
    const d = drag.current;
    const box = track.current?.getBoundingClientRect();
    if (!d || !box) return;
    const part = Math.min(1, Math.max(0, (e.clientX - box.left) / box.width));
    const value = toStep(d.range.min + part * (d.range.max - d.range.min), step);
    if (value === d.value) return;
    d.value = value;
    d.moved = true;
    put(d.key, value, unit);
  };
  const up = () => {
    const d = drag.current;
    drag.current = null;
    setDragging(null);
    if (d?.moved && set[d.key]) void save(d.key, d.value, unit);
  };
  const cancel = () => {
    const d = drag.current;
    drag.current = null;
    setDragging(null);
    if (d && set[d.key]) forget(d.key);
  };
  const press = (key: MarkerKey, value: number) => (e: KeyboardEvent) => {
    const by = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageUp: 10, PageDown: -10 }[e.key];
    if (e.key === "Enter" && drafts[key]) void save(key, drafts[key].value, drafts[key].unit);
    if (e.key === "Escape" && drafts[key]) forget(key);
    if (!by || !movable(key)) return;
    e.preventDefault();
    put(key, toStep(value + by * step, step), unit);
  };

  // Labels that would cover each other go one line higher.
  const lanes: number[] = [];
  const placed = [...shown]
    .sort((a, b) => a.value - b.value)
    .map((m) => {
      const x = at(m.value);
      let lane = lanes.findIndex((end) => x - end > 17);
      if (lane < 0) lane = lanes.length;
      lanes[lane] = x;
      return { ...m, x, lane };
    });
  const height = 26 * Math.max(1, lanes.length);
  const result = run?.pnl;

  return (
    <section aria-label="Levels on the slider" className="rounded-lg border border-slate-800 bg-slate-950/40 p-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <Choice
          label="Markers count"
          value={unit}
          onChange={setUnit}
          options={[
            { value: "INDEX", label: `${where.symbol} level` },
            { value: "PCT", label: "Profit / loss %" },
          ]}
        />
        <p className="text-xs text-slate-300" aria-label="Result of the strategy">
          {result != null ? (
            <>
              <b className={`tabular-nums ${pnlColor(result)}`}>{formatSignedInr(result, 0)}</b>
              {run?.pnl_pct != null && <span className="tabular-nums"> · {pct(run.pnl_pct)} of {formatInr(run.margin ?? 0, 0)} margin</span>}
            </>
          ) : (
            <span className="text-slate-400">Nothing is open in this strategy</span>
          )}
        </p>
        <button
          type="button"
          aria-pressed={locked}
          title={locked ? "The markers can't be moved. Press to unlock." : "Press so that no marker moves by accident."}
          onClick={() => {
            const next = !locked;
            setLocked(next);
            try {
              window.localStorage.setItem(LOCK_KEY, next ? "1" : "0");
            } catch {
              // Only forgotten after a reload.
            }
          }}
          className={`ml-auto inline-flex h-8 items-center gap-1.5 rounded border px-2 text-[11px] font-semibold ${locked ? "border-amber-500/50 bg-amber-500/15 text-amber-200" : "border-slate-700 bg-slate-900 text-slate-300"}`}
        >
          {locked ? <Lock className="h-3.5 w-3.5" /> : <LockOpen className="h-3.5 w-3.5" />}
          {locked ? "Locked" : "Lock"}
        </button>
      </div>

      <div className="mx-9 mt-3 select-none">
        <div ref={track} className="relative" style={{ height: height + 34 }}>
          <div className="absolute inset-x-0 h-1.5 rounded-full bg-slate-700" style={{ top: height + 6 }} />
          {unit === "PCT" && <div className="absolute w-px bg-slate-500" style={{ left: `${at(0)}%`, top: height + 2, height: 14 }} />}
          {ready && (
            <div className="pointer-events-none absolute z-10 -translate-x-1/2 text-center" style={{ left: `${at(now)}%`, top: height }}>
              <div className="mx-auto h-4 w-1 rounded bg-white" />
              <div className="mt-0.5 whitespace-nowrap font-mono text-xs font-bold tabular-nums text-white">{unit === "INDEX" ? number(spot) : pct(now)}</div>
            </div>
          )}
          {placed.map(({ key, value, x, lane }) => {
            const top = height - 26 * (lane + 1);
            return (
              <div key={key} className={`absolute ${dragging === key ? "z-30" : "z-20"}`} style={{ left: `${x}%`, top }}>
                <div className={`absolute left-0 w-0.5 -translate-x-1/2 ${STEM[key]}`} style={{ top: 20, height: height - top - 10 }} />
                <button
                  type="button"
                  role="slider"
                  aria-label={markerLabel(key)}
                  aria-valuemin={Math.round(range.min * 100) / 100}
                  aria-valuemax={Math.round(range.max * 100) / 100}
                  aria-valuenow={value}
                  aria-valuetext={inUnit(value, unit)}
                  aria-disabled={!movable(key)}
                  onPointerDown={down(key, value)}
                  onPointerMove={move}
                  onPointerUp={up}
                  onPointerCancel={cancel}
                  onKeyDown={press(key, value)}
                  className={`relative -translate-x-1/2 whitespace-nowrap rounded border px-1.5 py-0.5 text-[11px] font-bold tabular-nums ${LOOK[key]} ${
                    movable(key) ? "cursor-grab touch-none active:cursor-grabbing" : "cursor-default"
                  } ${drafts[key] ? "opacity-80 ring-1 ring-white/60" : ""}`}
                >
                  {MARKERS.find((m) => m.key === key)!.short} {inUnit(value, unit)}
                </button>
              </div>
            );
          })}
        </div>
      </div>

      <ul className="mt-1 space-y-1">
        {keys.map((key) => {
          const v = valueOf(key)!;
          const level = set[key];
          const changed = drafts[key] !== undefined && dragging !== key;
          const away = v.value === null ? null : v.unit === "INDEX" ? (spot > 0 ? `${number(Math.abs(toStep(v.value - spot, stepOf("INDEX", spot))))} away` : null) : "of the margin";
          const state = !changed && level ? { ASKING: "Reached. It asks you now.", BUSY: "Trading now…", CLOSING: "Closing now…", REACHED: "Was reached.", WAITING: null, DONE: null, FAILED: null, OFF: null }[level.status] : null;
          return (
            <li key={key} className="flex flex-wrap items-center gap-2 text-xs text-slate-200">
              <span className={`w-28 shrink-0 font-semibold ${key === "UP" ? "text-emerald-300" : key === "DOWN" ? "text-rose-300" : "text-yellow-200"}`}>{markerLabel(key)}</span>
              <NumberBox
                step="any"
                inputMode="decimal"
                aria-label={`${markerLabel(key)}, ${v.unit === "INDEX" ? "level" : "% of the margin"}`}
                value={v.value}
                disabled={busy !== null || !movable(key)}
                onChange={(value) => put(key, value, v.unit)}
                className={`${FIELD} w-28 text-right tabular-nums`}
              />
              {v.unit === "PCT" && <span>%</span>}
              {state ? <span className="font-semibold text-amber-300">{state}</span> : away && <span className="text-slate-400">{away}</span>}
              {key === "TRAIL" && !changed && level && <span className="text-slate-400">set at {markerText({ ...level, level: level.first_level })}</span>}
              {changed && (
                <button
                  type="button"
                  disabled={busy !== null || v.value === null || locked}
                  onClick={() => void save(key, v.value, v.unit)}
                  className={`${BUTTON} bg-blue-600 py-1.5 hover:bg-blue-500`}
                >
                  {busy === key ? "Saving…" : "Set"}
                </button>
              )}
              <button
                type="button"
                aria-label={`Remove ${markerLabel(key)}`}
                disabled={busy !== null || locked}
                onClick={() => void remove(key)}
                className="ml-auto rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white disabled:opacity-40"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </li>
          );
        })}
      </ul>

      {keys.length < MARKERS.length && (
        <div className="mt-2 flex flex-wrap gap-1.5" role="group" aria-label="Add a marker">
          {MARKERS.filter((m) => !keys.includes(m.key)).map(({ key, label }) => (
            <button
              key={key}
              type="button"
              disabled={locked || !ready || ((key === "UP" || key === "DOWN") && !canEnter[key])}
              onClick={() => add(key)}
              className="inline-flex min-h-8 items-center gap-1 rounded-full border border-slate-700 bg-slate-900 px-2.5 text-[11px] font-semibold text-slate-200 hover:bg-slate-800 disabled:opacity-40"
            >
              <Plus className="h-3 w-3" aria-hidden /> {label}
            </button>
          ))}
        </div>
      )}
      <p className="mt-2 text-[11px] text-slate-400">
        {asks ? "Automatic real orders are off in Admin, so the app asks you at a marker." : ACTS[mode]} Markers work for one trading day.
        {set.TRAIL && " The trailing stop follows the market and never goes back."}
      </p>
      <Problem text={problem} />
    </section>
  );
}
