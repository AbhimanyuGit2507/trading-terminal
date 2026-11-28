"use client";

import { Calendar, Clock, Database, Pause, Play } from "lucide-react";
import type { SimulatorStepSize } from "@/lib/api/types";
import { useMarketStore } from "@/stores/marketStore";
import { type PlaybackSpeed, useSimulatorStore } from "@/stores/simulatorStore";
import { useUiStore } from "@/stores/uiStore";

const LEFT_STEPS: SimulatorStepSize[] = ["-1d", "-2h", "-1h", "-15m", "-5m", "-1m"];
const RIGHT_STEPS: SimulatorStepSize[] = ["+1m", "+5m", "+15m", "+1h", "+2h", "+1d"];
const HOURS = ["09", "10", "11", "12", "13", "14", "15"];
const MINUTES = Array.from({ length: 60 }, (_, i) => String(i).padStart(2, "0"));
const SPEEDS: PlaybackSpeed[] = [1, 2, 5, 10];
const AUTO_STEPS: SimulatorStepSize[] = ["+1m", "+5m", "+15m", "+1h"];

function stepLabel(s: SimulatorStepSize): string {
  if (s === "-1d") return "<< Day";
  if (s === "+1d") return "Day >>";
  return s;
}

export function SimulatorBar() {
  const navMode = useUiStore((s) => s.navMode);

  const mode = useSimulatorStore((s) => s.mode);
  const simDatetimeIso = useSimulatorStore((s) => s.simDatetimeIso);
  const availableDates = useSimulatorStore((s) => s.availableDates);
  const expiryDates = useSimulatorStore((s) => s.expiryDates);
  const dataSource = useSimulatorStore((s) => s.dataSource);
  const isPlaying = useSimulatorStore((s) => s.isPlaying);
  const playbackSpeed = useSimulatorStore((s) => s.playbackSpeed);
  const autoStepSize = useSimulatorStore((s) => s.autoStepSize);
  const isStepping = useSimulatorStore((s) => s.isStepping);
  const stepTime = useSimulatorStore((s) => s.stepTime);
  const jumpToDateTime = useSimulatorStore((s) => s.jumpToDateTime);
  const promptBeyondCache = useSimulatorStore((s) => s.promptBeyondCache);
  const togglePlay = useSimulatorStore((s) => s.togglePlay);
  const setPlaybackSpeed = useSimulatorStore((s) => s.setPlaybackSpeed);
  const setAutoStepSize = useSimulatorStore((s) => s.setAutoStepSize);
  const asOfIso = useMarketStore((s) => s.asOfIso);

  if (navMode !== "simulator" && mode !== "simulator") return null;

  const displayIso = simDatetimeIso || asOfIso;
  const currentDatePart = displayIso
    ? displayIso.slice(0, 10)
    : availableDates[availableDates.length - 1] ?? "2026-11-25";
  const currentHourPart = displayIso && displayIso.length >= 16 ? displayIso.slice(11, 13) : "09";
  const currentMinPart = displayIso && displayIso.length >= 16 ? displayIso.slice(14, 16) : "20";
  const expirySet = new Set(expiryDates);

  const jumpParts = (d: string, hh: string, mm: string) => {
    void jumpToDateTime(`${d}T${hh}:${mm}:00+05:30`);
  };

  return (
    <section
      aria-label="Simulator Time-Travel Controls"
      className="border-b border-slate-800 bg-[#101826] px-3 py-1.5 text-slate-200"
    >
      <div className="terminal-scroll mx-auto flex max-w-[1720px] flex-nowrap items-center justify-between gap-2 overflow-x-auto whitespace-nowrap">
        {/* Left & Center: Compact Single-Row Time-Travel Strip */}
        <div className="flex flex-nowrap items-center gap-1">
          {LEFT_STEPS.map((step) => (
            <button
              key={step}
              type="button"
              disabled={isStepping}
              onClick={() => void stepTime(step)}
              className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-medium text-slate-300 hover:bg-slate-800 disabled:opacity-40"
            >
              {stepLabel(step)}
            </button>
          ))}
          <button
            type="button"
            disabled={isStepping}
            onClick={() => void stepTime("SOD")}
            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-teal-300 hover:bg-slate-800 disabled:opacity-40"
          >
            SOD
          </button>

          {/* Date Selector (StockMock central box) */}
          <div className="inline-flex items-center gap-1 rounded border border-teal-500/40 bg-[#0b101b] px-2 py-0.5 text-[11px]">
            <Calendar className="h-3 w-3 shrink-0 text-teal-400" />
            {availableDates.length > 0 ? (
              <select
                aria-label="Replay Date"
                value={availableDates.includes(currentDatePart) ? currentDatePart : availableDates[0]}
                onChange={(e) => {
                  if (e.target.value === "__BEYOND__") {
                    promptBeyondCache();
                    return;
                  }
                  jumpParts(e.target.value, currentHourPart, currentMinPart);
                }}
                disabled={isStepping}
                className="bg-transparent font-mono text-[11px] font-semibold text-white focus:outline-none"
              >
                {availableDates.map((d) => (
                  <option key={d} value={d} className="bg-[#0b101b]">
                    {d} {expirySet.has(d) ? "(Exp)" : ""}
                  </option>
                ))}
                <option value="__BEYOND__" className="bg-[#0b101b] text-blue-300">
                  Go Earlier / Download Older…
                </option>
              </select>
            ) : (
              <input
                type="date"
                aria-label="Replay Date"
                value={currentDatePart}
                onChange={(e) => jumpParts(e.target.value, currentHourPart, currentMinPart)}
                className="bg-transparent font-mono text-[11px] font-semibold text-white focus:outline-none"
              />
            )}
          </div>

          {/* Hour : Minute Dropdowns (Exact StockMock Time Select) */}
          <div className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-[#0b101b] px-1.5 py-0.5 text-[11px]">
            <Clock className="mr-0.5 h-3 w-3 shrink-0 text-slate-400" />
            <select
              aria-label="Hour IST"
              value={HOURS.includes(currentHourPart) ? currentHourPart : "09"}
              onChange={(e) => jumpParts(currentDatePart, e.target.value, currentMinPart)}
              disabled={isStepping}
              className="bg-transparent font-mono text-[11px] font-semibold text-white focus:outline-none"
            >
              {HOURS.map((h) => (
                <option key={h} value={h} className="bg-[#0b101b]">
                  {h}
                </option>
              ))}
            </select>
            <span className="text-slate-500">:</span>
            <select
              aria-label="Minute IST"
              value={MINUTES.includes(currentMinPart) ? currentMinPart : "20"}
              onChange={(e) => jumpParts(currentDatePart, currentHourPart, e.target.value)}
              disabled={isStepping}
              className="bg-transparent font-mono text-[11px] font-semibold text-white focus:outline-none"
            >
              {MINUTES.map((m) => (
                <option key={m} value={m} className="bg-[#0b101b]">
                  {m}
                </option>
              ))}
            </select>
          </div>

          <button
            type="button"
            disabled={isStepping}
            onClick={() => void stepTime("EOD")}
            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-teal-300 hover:bg-slate-800 disabled:opacity-40"
          >
            EOD
          </button>
          {RIGHT_STEPS.map((step) => (
            <button
              key={step}
              type="button"
              disabled={isStepping}
              onClick={() => void stepTime(step)}
              className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] font-medium text-emerald-300 hover:bg-emerald-500/20 disabled:opacity-40"
            >
              {stepLabel(step)}
            </button>
          ))}
        </div>

        {/* Right: AutoPlay + Speed + Source Pill (Single Row) */}
        <div className="flex flex-nowrap items-center gap-1.5">
          <button
            type="button"
            onClick={togglePlay}
            className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-semibold ${
              isPlaying
                ? "bg-amber-500 text-slate-950 hover:bg-amber-400"
                : "bg-teal-600 text-white hover:bg-teal-500"
            }`}
          >
            {isPlaying ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3" />}
            <span>{isPlaying ? "Pause" : "AutoPlay"}</span>
          </button>

          <select
            aria-label="AutoPlay step size"
            value={autoStepSize}
            onChange={(e) => setAutoStepSize(e.target.value as SimulatorStepSize)}
            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-200"
          >
            {AUTO_STEPS.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>

          <div className="flex items-center rounded border border-slate-700 bg-slate-900 p-0.5">
            {SPEEDS.map((sp) => (
              <button
                key={sp}
                type="button"
                onClick={() => setPlaybackSpeed(sp)}
                className={`rounded px-1 py-0.5 font-mono text-[10px] ${
                  playbackSpeed === sp ? "bg-teal-600 text-white" : "text-slate-400 hover:text-white"
                }`}
              >
                {sp}x
              </button>
            ))}
          </div>

          <span
            className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
              dataSource === "parquet"
                ? "bg-emerald-500/15 text-emerald-300"
                : "bg-amber-500/15 text-amber-300"
            }`}
            title={dataSource === "parquet" ? "Replaying 1-minute local Parquet cache" : "No cached range"}
          >
            <Database className="h-3 w-3" />
            <span>{dataSource === "parquet" ? "1m Cache" : "Uncached"}</span>
          </span>
        </div>
      </div>
    </section>
  );
}
