"use client";

import { useState } from "react";
import { BUTTON, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { Window } from "@/components/ui/Window";
import type { RunMode } from "@/lib/api/types";
import { RUN_MODES, runMode } from "@/lib/intradayRuns";

/** What happens when a level of a strategy is reached. Changing it asks first, because it is about your money. */
export function ModeSelect({ name, mode, real, asks, onChange }: {
  name: string;
  mode: RunMode;
  real: boolean;
  /** Automatic, but orders with real money are switched off in Admin. */
  asks: boolean;
  onChange: (mode: RunMode) => Promise<void>;
}) {
  const [wanted, setWanted] = useState<RunMode | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const close = () => {
    setWanted(null);
    setProblem(null);
  };
  const change = async () => {
    setBusy(true);
    setProblem(null);
    try {
      await onChange(wanted!);
      setWanted(null);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <select
        aria-label={`Mode of ${name}`}
        title={runMode(mode).what}
        value={mode}
        onChange={(e) => setWanted(e.target.value as RunMode)}
        className={`h-9 rounded-full border bg-slate-900 px-3 text-xs font-semibold focus:border-blue-500 focus:outline-none ${
          mode === "AUTOMATIC" ? "border-amber-500/60 text-amber-200" : "border-slate-700 text-slate-200"
        }`}
      >
        {RUN_MODES.map((m) => (
          <option key={m.value} value={m.value}>
            {m.label}
          </option>
        ))}
      </select>
      {wanted && (
        <Window title={`Change ${name} to ${runMode(wanted).label}?`} onClose={close}>
          <div className="space-y-3 p-4 text-sm text-slate-200">
            <p>{runMode(wanted).what}</p>
            <p>This counts for the levels on the slider and for the stop loss and target of each option.</p>
            {wanted === "AUTOMATIC" && real && (
              <p className="font-semibold text-amber-300">
                This is real money. The app then sends real orders by itself, but only while “Automatic orders with real money”
                is on in Admin. While that is off, it asks you like Assisted.
              </p>
            )}
            <Problem text={problem} />
            <div className="flex flex-wrap justify-end gap-2">
              <button type="button" className={QUIET_BUTTON} onClick={close}>
                Leave it
              </button>
              <button type="button" disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`} onClick={() => void change()}>
                Change to {runMode(wanted).label}
              </button>
            </div>
          </div>
        </Window>
      )}
      {asks && mode === "AUTOMATIC" && <span className="text-[11px] text-amber-300">asks first: automatic real orders are off in Admin</span>}
    </>
  );
}
