"use client";

import { Bell, Crosshair, X } from "lucide-react";
import { useState } from "react";
import { Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { removeIntradayLevel } from "@/lib/api/client";
import type { IntradayLevel } from "@/lib/api/types";
import { LEVEL_BUTTONS, type LevelButton, buttonName, doesText, entryText, isWaiting, levelIn, levelNumber, levelText, levelValue, slotLabel, slotsOf, trailText } from "@/lib/intradayLevels";
import { useIntradayStore } from "@/stores/intradayStore";

const roughly = (points: number) => (points >= 10 ? Math.round(points) : Math.round(points * 10) / 10);

/** The levels of all buttons, and what became of them today. */
export function LevelsList({ levels, symbol, spot, mode, boost, onSet }: {
  levels: IntradayLevel[];
  symbol: string;
  spot: number;
  mode: string;
  boost: number;
  onSet: (button: LevelButton) => void;
}) {
  const [problem, setProblem] = useState<string | null>(null);
  const { load, took } = useIntradayStore();
  const remove = async (id: string) => {
    setProblem(null);
    try {
      took(await removeIntradayLevel(id));
    } catch (err) {
      setProblem(errorText(err));
      void load();
    }
  };
  const elsewhere = levels.filter((l) => isWaiting(l) && l.trading_mode === mode && l.symbol && l.symbol !== symbol);
  const otherMode = levels.filter((l) => isWaiting(l) && l.trading_mode !== mode);

  const cross = (l: IntradayLevel) => (
    <button
      type="button"
      aria-label={`Remove ${levelText(l)}`}
      onClick={() => void remove(l.id)}
      className="-my-1 rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
    >
      <X className="h-3.5 w-3.5" />
    </button>
  );

  return (
    <section aria-label="Levels" className="mt-3 border-t border-slate-800 pt-3">
      <h2 className="text-xs font-bold text-slate-100">Levels for {symbol}</h2>
      <ul className="mt-1 divide-y divide-slate-800">
        {LEVEL_BUTTONS.map((button) => {
          const set = slotsOf(button).flatMap((s) => levelIn(levels, button, s, mode, symbol) ?? []);
          return (
            <li key={button} aria-label={`Levels of ${buttonName(button)}`} className="flex items-start gap-2 py-2">
              <span className="w-[4.5rem] shrink-0 pt-1.5 text-xs font-bold text-slate-300">{buttonName(button)}</span>
              <div className="min-w-0 flex-1 space-y-1 text-xs">
                {set.length === 0 && <p className="pt-1.5 text-slate-500">None</p>}
                {set.map((l) => {
                  const Icon = l.trades ? Crosshair : Bell;
                  const more = [
                    l.symbol && l.status === "WAITING" && spot > 0 && !l.passed ? `${levelNumber(roughly(Math.abs(l.level - spot)))} away` : null,
                    trailText(l),
                    l.kind === "ENTRY" && l.trades ? entryText(l, boost) : null,
                  ].filter(Boolean);
                  return isWaiting(l) ? (
                    <div key={l.id} className="flex items-start gap-1.5">
                      <Icon className={`mt-1 h-3.5 w-3.5 shrink-0 ${l.trades ? "text-amber-300" : "text-slate-400"}`} aria-hidden />
                      <p className="min-w-0 flex-1 py-0.5 text-slate-200">
                        {slotLabel(l)} <b className="font-mono tabular-nums text-slate-100">{levelValue(l)}</b>, {l.status === "BUSY" ? "trading now…" : l.status === "CLOSING" ? "closing now…" : doesText(l)}
                        {more.length > 0 && <span className="text-slate-400"> · {more.join(" · ")}</span>}
                      </p>
                      {l.status === "WAITING" && cross(l)}
                    </div>
                  ) : (
                    <div key={l.id} className="flex items-start gap-1.5">
                      <p className={`min-w-0 flex-1 py-0.5 ${l.status === "FAILED" ? "text-rose-300" : "text-slate-400"}`}>
                        {slotLabel(l)}{l.status === "OFF" ? ` ${levelValue(l)} is off. ` : ": "}
                        {l.message}
                      </p>
                      {cross(l)}
                    </div>
                  );
                })}
              </div>
              <button type="button" className={`${QUIET_BUTTON} shrink-0`} aria-label={`Set levels for ${buttonName(button)}`} onClick={() => onSet(button)}>
                Set
              </button>
            </li>
          );
        })}
      </ul>
      {elsewhere.length > 0 && (
        <div className="mt-1 text-xs">
          <h3 className="font-semibold text-slate-400">Also waiting</h3>
          <ul>
            {elsewhere.map((l) => (
              <li key={l.id} className="flex items-center justify-between gap-2 text-slate-200">
                {levelText(l)}
                {cross(l)}
              </li>
            ))}
          </ul>
        </div>
      )}
      {otherMode.length > 0 && (
        <p className="mt-1 text-xs text-amber-300">
          {otherMode.length} {otherMode.length === 1 ? "level is" : "levels are"} also waiting for {otherMode[0]!.trading_mode === "DHAN_LIVE" ? "real money. Entries work only while the app is on Live" : "paper trades"}.
        </p>
      )}
      <Problem text={problem} />
    </section>
  );
}
