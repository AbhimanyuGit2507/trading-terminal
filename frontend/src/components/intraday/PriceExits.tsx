"use client";

import { FIELD, NumberBox } from "@/components/ui/panel";
import type { Level } from "@/lib/intraday";

const LABEL = "text-[11px] font-semibold text-slate-400";
const STOPS = [20, 30];
const TARGETS = [30, 50];

const withUsual = (offers: number[], usual?: number | null) =>
  usual && !offers.includes(usual) ? [usual, ...offers] : offers;

/** Stop loss, target and trailing stop. Percentages are only offered while a trade is not open yet. */
export function PriceExits(props: {
  stop: number | null;
  target: number | null;
  trail: number | null;
  stopPct?: number | null;
  targetPct?: number | null;
  /** The user's own percentages, offered as buttons beside the common ones. */
  usualStopPct?: number | null;
  usualTargetPct?: number | null;
  onStop: (level: Level) => void;
  onTarget: (level: Level) => void;
  onTrail: (value: number | null) => void;
  offerPct?: boolean;
  disabled?: boolean;
}) {
  const box = (
    label: string,
    value: number | null,
    set: (level: Level) => void,
    chosen: number | null | undefined,
    offers: number[]
  ) => (
    <div>
      <label className={`block ${LABEL}`}>
        {label}, ₹
        <NumberBox
          min={0.05}
          step={0.05}
          placeholder="None"
          value={value}
          disabled={props.disabled}
          onChange={(v) => set(v === null ? null : { price: v })}
          className={`${FIELD} mt-1 block w-28 py-2`}
        />
      </label>
      {props.offerPct !== false && (
        <div className="mt-1 flex gap-1">
          {offers.map((pct) => (
            <button
              key={pct}
              type="button"
              aria-label={`${label} at ${pct}%`}
              aria-pressed={chosen === pct}
              onClick={() => set(chosen === pct ? null : { pct })}
              className={`min-h-8 rounded px-2.5 text-[11px] font-semibold ${
                chosen === pct ? "bg-blue-600 text-white" : "bg-slate-800 text-slate-300 hover:bg-slate-700"
              }`}
            >
              {pct}%
            </button>
          ))}
        </div>
      )}
    </div>
  );

  return (
    <div className="mt-3 flex flex-wrap items-start gap-3">
      {box("Stop loss", props.stop, props.onStop, props.stopPct, withUsual(STOPS, props.usualStopPct))}
      {box("Target", props.target, props.onTarget, props.targetPct, withUsual(TARGETS, props.usualTargetPct))}
      <label className={`block ${LABEL}`}>
        Trailing stop, ₹
        <NumberBox
          min={0.05}
          step={0.05}
          placeholder="None"
          value={props.trail}
          disabled={props.disabled}
          onChange={props.onTrail}
          className={`${FIELD} mt-1 block w-28 py-2`}
        />
        <span className="mt-1 block w-36 font-normal">Stays this far behind the best price.</span>
      </label>
    </div>
  );
}
