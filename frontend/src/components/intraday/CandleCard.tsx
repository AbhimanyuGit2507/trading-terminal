"use client";

import { useEffect, useState } from "react";
import { CARD } from "@/components/ui/panel";
import type { MinuteCandle } from "@/lib/api/types";
import { candleIsCurrent, candleMove, points } from "@/lib/intraday";

function tone(value: number): string {
  return value > 0 ? "text-emerald-400" : value < 0 ? "text-rose-400" : "text-slate-100";
}

function Row({ name, candle, live }: { name: string; candle: MinuteCandle | undefined; live: boolean }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const move = candleIsCurrent(candle, now) ? candleMove(candle) : null;

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
      <div className="text-xs font-semibold text-slate-200">{name}</div>
      {move && candle ? (
        <>
          <div className="mt-1 flex items-baseline gap-2">
            <span className={`font-mono text-2xl font-bold tabular-nums ${tone(move.now)}`}>{points(move.now)}</span>
            <span className="text-[11px] text-slate-400">points from open</span>
          </div>
          <dl className="mt-2 grid grid-cols-3 gap-2 text-[11px]">
            <div>
              <dt className="text-slate-400">Open</dt>
              <dd className="font-mono tabular-nums text-slate-100">{move.open.toFixed(2)}</dd>
            </div>
            <div>
              <dt className="text-slate-400">High from open</dt>
              <dd className={`font-mono tabular-nums ${tone(move.high)}`}>{points(move.high)}</dd>
            </div>
            <div>
              <dt className="text-slate-400">Low from open</dt>
              <dd className={`font-mono tabular-nums ${tone(move.low)}`}>{points(move.low)}</dd>
            </div>
          </dl>
          {!candle.whole && (
            <p className="mt-2 text-[11px] text-amber-300">
              Prices started during this minute, so it counts from the first one seen. The next candle is exact.
            </p>
          )}
        </>
      ) : (
        <p className="mt-1 text-xs text-slate-400">
          {live ? "No trade yet in this minute." : "Needs live prices from Dhan."}
        </p>
      )}
    </div>
  );
}

/** How far the candle now forming has moved from its open, for the index or share and the chosen option. */
export function CandleCard({ rows, live }: { rows: Array<{ name: string; candle: MinuteCandle | undefined }>; live: boolean }) {
  return (
    <section className={CARD} aria-label="Current 1-minute candle">
      <h2 className="text-sm font-bold text-slate-100">Current 1-minute candle</h2>
      <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-1">
        {rows.map((r) => (
          <Row key={r.name} {...r} live={live} />
        ))}
      </div>
    </section>
  );
}
