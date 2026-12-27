"use client";

import { FIELD, NumberBox } from "@/components/ui/panel";

type Set = (value: number | null) => void;

/** Stop loss, target and trailing stop of one option, as prices. */
export function PriceExits(props: {
  stop: number | null;
  target: number | null;
  trail: number | null;
  onStop: Set;
  onTarget: Set;
  onTrail: Set;
  disabled?: boolean;
}) {
  const box = (label: string, value: number | null, set: Set, note?: string) => (
    <label className="block text-[11px] font-semibold text-slate-400">
      {label}, ₹
      <NumberBox
        min={0.05}
        step={0.05}
        placeholder="None"
        value={value}
        disabled={props.disabled}
        onChange={set}
        className={`${FIELD} mt-1 block w-28 py-2`}
      />
      {note && <span className="mt-1 block w-36 font-normal">{note}</span>}
    </label>
  );
  return (
    <div className="mt-3 flex flex-wrap items-start gap-3">
      {box("Stop loss", props.stop, props.onStop)}
      {box("Target", props.target, props.onTarget)}
      {box("Trailing stop", props.trail, props.onTrail, "Stays this far behind the best price.")}
    </div>
  );
}
