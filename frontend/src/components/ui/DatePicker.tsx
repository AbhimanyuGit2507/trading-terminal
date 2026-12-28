"use client";

import { Calendar, ChevronLeft, ChevronRight } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { addDays, addMonths, isDay, longDay, monthWeeks, weekday } from "@/lib/calendar";
import { getIstDateStr } from "@/lib/format";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
const KEYS: Record<string, (day: string) => string> = {
  ArrowLeft: (d) => addDays(d, -1),
  ArrowRight: (d) => addDays(d, 1),
  ArrowUp: (d) => addDays(d, -7),
  ArrowDown: (d) => addDays(d, 7),
  PageUp: (d) => addMonths(d, -1),
  PageDown: (d) => addMonths(d, 1),
};
const WIDTH = 256;
const HEIGHT = 330;
const NAV = "rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white disabled:opacity-30";
const SELECT = "rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-xs font-semibold text-white";

/**
 * A date field with its own calendar. Clicking anywhere on it opens the calendar, in every browser:
 * the built-in one opens only from a tiny icon in Chrome on a Mac.
 */
export function DatePicker({
  label,
  value,
  onChange,
  min = "2015-01-01",
  max,
  only,
  marked,
  markedAs,
  footer,
  id,
  disabled,
  className = "",
}: {
  label: string;
  value: string;
  onChange: (day: string) => void;
  min?: string;
  max?: string;
  /** When given, no other day can be picked. */
  only?: ReadonlySet<string>;
  /** Days with a dot under them, and what the dot means. */
  marked?: ReadonlySet<string>;
  markedAs?: string;
  footer?: (close: () => void) => ReactNode;
  id?: string;
  disabled?: boolean;
  className?: string;
}) {
  const popId = useId();
  const buttonRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const today = getIstDateStr();
  const last = max ?? `${Number(today.slice(0, 4)) + 2}-12-31`;
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(today); // the day the arrow keys are on; its month is shown
  const [place, setPlace] = useState({ top: 0, left: 0 });

  const clamp = (day: string) => (day < min ? min : day > last ? last : day);
  const allowed = (day: string) => day >= min && day <= last && (!only || only.has(day));
  const close = () => popRef.current?.hidePopover();
  const focusDay = useRef(false);
  useEffect(() => {
    if (!open || !focusDay.current) return;
    focusDay.current = false;
    popRef.current?.querySelector<HTMLElement>(`[data-day="${cursor}"]`)?.focus();
  }, [open, cursor]);

  const month = cursor.slice(0, 7);
  const show = (day: string) => setCursor(clamp(day));
  const years = Array.from(
    { length: Number(last.slice(0, 4)) - Number(min.slice(0, 4)) + 1 },
    (_, i) => Number(last.slice(0, 4)) - i
  );

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    // The page has shortcuts of its own on the arrow keys.
    if (e.key !== "Escape") e.stopPropagation();
    const move = KEYS[e.key];
    if (!move || (e.target as HTMLElement).tagName === "SELECT") return;
    e.preventDefault();
    focusDay.current = true;
    show(move(cursor));
  };

  return (
    <>
      <button
        ref={buttonRef}
        id={id}
        type="button"
        popoverTarget={popId}
        disabled={disabled}
        aria-label={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        title={label}
        className={`inline-flex items-center justify-between gap-1.5 whitespace-nowrap text-left font-mono hover:border-teal-500/60 disabled:opacity-50 ${className}`}
      >
        <span>{isDay(value) ? longDay(value) : "Pick a date"}</span>
        <Calendar className="h-3.5 w-3.5 shrink-0 text-teal-400" />
      </button>
      <div
        ref={popRef}
        id={popId}
        popover="auto"
        role="dialog"
        aria-label={`${label}: calendar`}
        style={{ top: place.top, left: place.left, width: WIDTH }}
        // Inside a <label>, a click on an empty spot would press the button again and close the calendar.
        onClick={(e) => e.preventDefault()}
        onKeyDown={onKeyDown}
        onBeforeToggle={(e) => {
          if (e.newState !== "open" || !buttonRef.current) return;
          const r = buttonRef.current.getBoundingClientRect();
          const below = r.bottom + 6;
          setPlace({
            top: Math.max(8, below + HEIGHT <= window.innerHeight ? below : r.top - 6 - HEIGHT),
            left: Math.max(8, Math.min(r.left, window.innerWidth - WIDTH - 8)),
          });
          focusDay.current = true;
          show(isDay(value) ? value : today);
        }}
        onToggle={(e) => setOpen(e.newState === "open")}
        className="fixed inset-auto m-0 rounded-lg border border-slate-700 bg-[#0d1422] p-2 font-sans text-xs whitespace-normal text-slate-200 shadow-2xl"
      >
        {open && (
          <>
            <div className="mb-1.5 flex items-center justify-between gap-1">
              <button type="button" aria-label="Previous month" disabled={month <= min.slice(0, 7)} onClick={() => show(addMonths(cursor, -1))} className={NAV}>
                <ChevronLeft className="h-4 w-4" />
              </button>
              <div className="flex gap-1">
                <select aria-label="Month" value={cursor.slice(5, 7)} onChange={(e) => show(addMonths(cursor, Number(e.target.value) - Number(cursor.slice(5, 7))))} className={SELECT}>
                  {MONTHS.map((m, i) => (
                    <option key={m} value={String(i + 1).padStart(2, "0")}>
                      {m}
                    </option>
                  ))}
                </select>
                <select aria-label="Year" value={cursor.slice(0, 4)} onChange={(e) => show(addMonths(cursor, 12 * (Number(e.target.value) - Number(cursor.slice(0, 4)))))} className={SELECT}>
                  {years.map((y) => (
                    <option key={y}>{y}</option>
                  ))}
                </select>
              </div>
              <button type="button" aria-label="Next month" disabled={month >= last.slice(0, 7)} onClick={() => show(addMonths(cursor, 1))} className={NAV}>
                <ChevronRight className="h-4 w-4" />
              </button>
            </div>
            <div className="grid grid-cols-7 text-center text-[11px] font-semibold text-slate-400" aria-hidden="true">
              {WEEKDAYS.map((d) => (
                <span key={d} className="py-1">
                  {d}
                </span>
              ))}
            </div>
            <div className="grid grid-cols-7 gap-0.5">
              {monthWeeks(month).flat().map((day, i) =>
                day === null ? (
                  <span key={`empty-${i}`} />
                ) : (
                  <button
                    key={day}
                    type="button"
                    data-day={day}
                    tabIndex={day === cursor ? 0 : -1}
                    aria-label={`${longDay(day)}${marked?.has(day) && markedAs ? `, ${markedAs}` : ""}`}
                    aria-pressed={day === value}
                    aria-current={day === today ? "date" : undefined}
                    // Not `disabled`: the arrow keys must be able to pass over it.
                    aria-disabled={!allowed(day)}
                    onClick={() => {
                      if (!allowed(day)) return;
                      close();
                      onChange(day);
                    }}
                    className={`relative h-8 rounded font-mono text-xs focus:outline-none focus-visible:ring-2 focus-visible:ring-teal-400 ${
                      day === value
                        ? "bg-blue-600 font-bold text-white"
                        : allowed(day)
                          ? `hover:bg-slate-700 hover:text-white ${weekday(day) > 4 && !only ? "text-slate-400" : "text-slate-100"}`
                          : "cursor-not-allowed text-slate-600"
                    } ${day === today && day !== value ? "ring-1 ring-inset ring-slate-500" : ""}`}
                  >
                    {Number(day.slice(8))}
                    {marked?.has(day) && (
                      <span className={`absolute inset-x-0 bottom-0.5 mx-auto h-1 w-1 rounded-full ${day === value ? "bg-white" : "bg-teal-400"}`} />
                    )}
                  </button>
                )
              )}
            </div>
            {marked && markedAs && (
              <p className="mt-1.5 flex items-center gap-1.5 text-[11px] text-slate-400">
                <span className="h-1 w-1 rounded-full bg-teal-400" /> {markedAs}
              </p>
            )}
            {footer && <div className="mt-1.5 border-t border-slate-800 pt-1.5">{footer(close)}</div>}
          </>
        )}
      </div>
    </>
  );
}
