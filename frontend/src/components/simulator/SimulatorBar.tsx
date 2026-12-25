"use client";

import { Calendar, Check, ChevronDown, Clock, Database, Pause, Play, Search } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { SimulatorStepSize } from "@/lib/api/types";
import { getIstDateStr } from "@/lib/format";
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
  const dataQuality = useMarketStore((s) => s.dataQuality);
  const simError = useSimulatorStore((s) => s.error);

  const [dateMenuOpen, setDateMenuOpen] = useState(false);
  const [dateFilter, setDateFilter] = useState("");
  const [menuPos, setMenuPos] = useState<{ top: number; left: number }>({ top: 0, left: 0 });
  const dateBtnRef = useRef<HTMLButtonElement | null>(null);
  const datePopoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!dateMenuOpen) return;
    const onPointerDown = (ev: PointerEvent) => {
      const t = ev.target as Node | null;
      if (
        t &&
        !dateBtnRef.current?.contains(t) &&
        !datePopoverRef.current?.contains(t)
      ) {
        setDateMenuOpen(false);
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setDateMenuOpen(false);
    };
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [dateMenuOpen]);

  const filteredDates = useMemo(() => {
    const q = dateFilter.trim();
    if (!q) return availableDates;
    return availableDates.filter((d) => d.includes(q));
  }, [availableDates, dateFilter]);

  if (navMode !== "simulator" && mode !== "simulator") return null;

  const shownMs = Date.parse(simDatetimeIso || asOfIso);
  // Clock time in India, whatever offset the timestamp was written in.
  const displayIso = Number.isNaN(shownMs)
    ? ""
    : new Date(shownMs + 5.5 * 3_600_000).toISOString();
  const currentDatePart = displayIso
    ? displayIso.slice(0, 10)
    : availableDates[availableDates.length - 1] ?? getIstDateStr();
  const currentHourPart = displayIso && displayIso.length >= 16 ? displayIso.slice(11, 13) : "09";
  const currentMinPart = displayIso && displayIso.length >= 16 ? displayIso.slice(14, 16) : "20";
  const expirySet = new Set(expiryDates);
  const quality =
    dataSource !== "parquet"
      ? { label: "Made-up prices", title: "No market data is stored for this day. These prices are simulated." }
      : dataQuality === "REAL"
        ? { label: "Real prices", title: "1-minute prices recorded from the market" }
        : dataQuality === "PARTIAL"
          ? {
              label: "Partly estimated",
              title: "Some strikes have no recorded price here, so they are calculated from the index",
            }
          : {
              label: "Estimated prices",
              title: "The index is real, but option prices for this expiry are calculated",
            };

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
              onClick={() => void stepTime(step)}
              className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-medium text-slate-300 hover:bg-slate-800"
            >
              {stepLabel(step)}
            </button>
          ))}
          <button
            type="button"
            onClick={() => void stepTime("SOD")}
            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-teal-300 hover:bg-slate-800"
          >
            SOD
          </button>

          {/* Date Selector (Custom in-viewport popover — avoids macOS native select popup overflow) */}
          <div className="inline-flex items-center gap-1 rounded border border-teal-500/40 bg-[#0b101b] px-2 py-0.5 text-[11px]">
            <Calendar className="h-3 w-3 shrink-0 text-teal-400" />
            {availableDates.length > 0 ? (
              <>
                <button
                  ref={dateBtnRef}
                  type="button"
                  aria-label="Replay Date"
                  aria-expanded={dateMenuOpen}
                  disabled={isStepping}
                  onClick={() => {
                    if (!dateMenuOpen && dateBtnRef.current) {
                      const r = dateBtnRef.current.getBoundingClientRect();
                      const maxLeft =
                        typeof window !== "undefined" ? Math.max(8, window.innerWidth - 252) : r.left;
                      setMenuPos({
                        top: Math.round(r.bottom + 6),
                        left: Math.min(Math.round(r.left), maxLeft),
                      });
                      setDateFilter("");
                    }
                    setDateMenuOpen((o) => !o);
                  }}
                  className="inline-flex items-center gap-1 font-mono text-[11px] font-semibold text-white hover:text-teal-200 focus:outline-none disabled:opacity-40"
                >
                  <span>
                    {currentDatePart}
                    {expirySet.has(currentDatePart) ? " (Exp)" : ""}
                  </span>
                  <ChevronDown className="h-3 w-3 text-slate-400" />
                </button>
                {dateMenuOpen && (
                  <div
                    ref={datePopoverRef}
                    style={{ top: menuPos.top, left: menuPos.left }}
                    className="pop-enter fixed z-50 w-60 rounded-lg border border-slate-700 bg-[#0d1422] p-1.5 text-xs shadow-2xl"
                  >
                    {availableDates.length > 8 && (
                      <div className="mb-1.5 flex items-center gap-1.5 rounded border border-slate-700 bg-slate-900 px-2 py-1">
                        <Search className="h-3 w-3 text-slate-400" />
                        <input
                          type="text"
                          autoFocus
                          value={dateFilter}
                          onChange={(e) => setDateFilter(e.target.value)}
                          placeholder="Filter YYYY-MM-DD…"
                          className="w-full bg-transparent font-mono text-[11px] text-white placeholder:text-slate-500 focus:outline-none"
                        />
                      </div>
                    )}
                    <div className="terminal-scroll max-h-60 overflow-y-auto space-y-0.5">
                      {filteredDates.length === 0 ? (
                        <div className="px-2 py-2 text-center text-[11px] text-slate-500">
                          No cached dates match
                        </div>
                      ) : (
                        filteredDates.map((d) => {
                          const selected = d === currentDatePart;
                          const isExp = expirySet.has(d);
                          return (
                            <button
                              key={d}
                              type="button"
                              onClick={() => {
                                setDateMenuOpen(false);
                                jumpParts(d, currentHourPart, currentMinPart);
                              }}
                              className={`flex w-full items-center justify-between rounded px-2 py-1 text-left font-mono text-[11px] transition-colors ${
                                selected
                                  ? "bg-blue-600 text-white font-semibold"
                                  : "text-slate-200 hover:bg-slate-800"
                              }`}
                            >
                              <span className="inline-flex items-center gap-1.5">
                                <Check
                                  className={`h-3 w-3 ${selected ? "opacity-100" : "opacity-0"}`}
                                />
                                {d}
                              </span>
                              {isExp && (
                                <span
                                  className={`rounded px-1 text-[9px] font-semibold ${
                                    selected
                                      ? "bg-white/20 text-white"
                                      : "bg-teal-500/15 text-teal-300"
                                  }`}
                                >
                                  Exp
                                </span>
                              )}
                            </button>
                          );
                        })
                      )}
                    </div>
                    <div className="mt-1 border-t border-slate-800 pt-1">
                      <button
                        type="button"
                        onClick={() => {
                          setDateMenuOpen(false);
                          promptBeyondCache();
                        }}
                        className="w-full rounded px-2 py-1 text-left text-[11px] font-medium text-blue-300 hover:bg-slate-800 hover:text-blue-200"
                      >
                        Go Earlier / Download Older…
                      </button>
                    </div>
                  </div>
                )}
              </>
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
            onClick={() => void stepTime("EOD")}
            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-teal-300 hover:bg-slate-800"
          >
            EOD
          </button>
          {RIGHT_STEPS.map((step) => (
            <button
              key={step}
              type="button"
              onClick={() => void stepTime(step)}
              className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] font-medium text-emerald-300 hover:bg-emerald-500/20"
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
              dataSource === "parquet" && dataQuality === "REAL"
                ? "bg-emerald-500/15 text-emerald-300"
                : "bg-amber-500/15 text-amber-300"
            }`}
            title={quality.title}
          >
            <Database className="h-3 w-3" />
            <span>{quality.label}</span>
          </span>
        </div>
      </div>
      {simError && (
        <p role="alert" className="mt-1 text-[11px] font-medium text-rose-300">
          {simError}
        </p>
      )}
    </section>
  );
}
