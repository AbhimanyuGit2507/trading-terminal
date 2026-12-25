"use client";

import { RotateCcw } from "lucide-react";
import { formatIstDateTime } from "@/lib/format";

export interface WhatIfControlsProps {
  spot: number;
  targetSpot: number;
  targetDatetimeIso: string;
  baseDatetimeIso: string;
  nearestExpiry: string | null;
  ivShiftPct: number;
  onChangeTargetSpot: (nextSpot: number) => void;
  onChangeTargetDatetime: (nextIso: string) => void;
  onChangeIvShift: (nextIvPct: number) => void;
  onReset: () => void;
}

function clamp(v: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, v));
}

export function WhatIfControls({
  spot,
  targetSpot,
  targetDatetimeIso,
  baseDatetimeIso,
  nearestExpiry,
  ivShiftPct,
  onChangeTargetSpot,
  onChangeTargetDatetime,
  onChangeIvShift,
  onReset,
}: WhatIfControlsProps) {
  const safeSpot = spot > 0 ? spot : 24000;
  const minSpot = Math.round(safeSpot * 0.9);
  const maxSpot = Math.round(safeSpot * 1.1);
  const spotDiffPct =
    safeSpot > 0 ? (((targetSpot - safeSpot) / safeSpot) * 100).toFixed(2) : "0.00";

  const baseMs = Date.parse(baseDatetimeIso || new Date().toISOString());
  const expiryEndIso = nearestExpiry
    ? `${nearestExpiry}T15:30:00+05:30`
    : new Date(baseMs + 7 * 86_400_000).toISOString();
  const maxMs = Math.max(baseMs, Date.parse(expiryEndIso));
  const curMs = clamp(
    Date.parse(targetDatetimeIso || baseDatetimeIso) || baseMs,
    baseMs,
    maxMs
  );
  const timeProgress =
    maxMs > baseMs ? Math.round(((curMs - baseMs) / (maxMs - baseMs)) * 100) : 100;

  return (
    <div className="shrink-0 border-t border-slate-800 bg-[#0d1422] px-2.5 py-1.5 text-xs">
      <div className="flex flex-col gap-2 md:flex-row md:items-center md:gap-3">
        <div className="grid flex-1 gap-2.5 md:grid-cols-3">
          {/* Target Spot */}
          <div className="space-y-0.5">
            <div className="flex items-center justify-between text-[10.5px] leading-none">
              <span className="text-slate-400">Target Spot</span>
              <span className="font-mono font-semibold text-slate-100">
                {Math.round(targetSpot)}{" "}
                <span
                  className={
                    Number(spotDiffPct) >= 0 ? "text-emerald-400" : "text-rose-400"
                  }
                >
                  ({Number(spotDiffPct) >= 0 ? "+" : ""}
                  {spotDiffPct}%)
                </span>
              </span>
            </div>
            <input
              type="range"
              aria-label="Target Spot"
              min={minSpot}
              max={maxSpot}
              step={10}
              value={clamp(Math.round(targetSpot), minSpot, maxSpot)}
              style={
                {
                  "--attr-min": minSpot,
                  "--attr-max": maxSpot,
                  "--control-value": clamp(Math.round(targetSpot), minSpot, maxSpot),
                } as React.CSSProperties
              }
              onChange={(e) => onChangeTargetSpot(Number(e.target.value))}
              className="whatif-slider"
            />
          </div>

          {/* Target Time */}
          <div className="space-y-0.5">
            <div className="flex items-center justify-between text-[10.5px] leading-none">
              <span className="text-slate-400">Target Date</span>
              <span className="font-mono text-[10px] font-medium tabular-nums text-slate-200">
                {baseDatetimeIso ? formatIstDateTime(new Date(curMs).toISOString()) : "--"}
              </span>
            </div>
            <input
              type="range"
              aria-label="Target Date Progress"
              min={0}
              max={100}
              step={1}
              value={timeProgress}
              style={
                {
                  "--attr-min": 0,
                  "--attr-max": 100,
                  "--control-value": timeProgress,
                } as React.CSSProperties
              }
              onChange={(e) => {
                const frac = Number(e.target.value) / 100;
                const nextMs = Math.round(baseMs + frac * (maxMs - baseMs));
                onChangeTargetDatetime(new Date(nextMs).toISOString());
              }}
              className="whatif-slider"
            />
          </div>

          {/* IV Shift */}
          <div className="space-y-0.5">
            <div className="flex items-center justify-between text-[10.5px] leading-none">
              <span className="text-slate-400">IV Shift</span>
              <span className="font-mono font-semibold tabular-nums text-slate-100">
                {ivShiftPct >= 0 ? `+${ivShiftPct}%` : `${ivShiftPct}%`}
              </span>
            </div>
            <input
              type="range"
              aria-label="IV Shift Percentage"
              min={-20}
              max={20}
              step={0.5}
              value={ivShiftPct}
              style={
                {
                  "--attr-min": -20,
                  "--attr-max": 20,
                  "--control-value": ivShiftPct,
                } as React.CSSProperties
              }
              onChange={(e) => onChangeIvShift(Number(e.target.value))}
              className="whatif-slider"
            />
          </div>
        </div>

        <button
          type="button"
          onClick={onReset}
          title="Reset What-If target spot, date, and IV shift"
          className="inline-flex shrink-0 items-center justify-center gap-1 self-end rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[10px] font-medium text-slate-300 hover:border-slate-600 hover:text-white md:self-center"
        >
          <RotateCcw className="h-2.5 w-2.5" />
          Reset
        </button>
      </div>
    </div>
  );
}
