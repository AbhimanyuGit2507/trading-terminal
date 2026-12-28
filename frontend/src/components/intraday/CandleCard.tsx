"use client";

import { useEffect, useState } from "react";
import { CARD } from "@/components/ui/panel";
import { formatPrice } from "@/lib/format";
import type { MinuteCandle } from "@/lib/api/types";
import { candleIsCurrent, candleMove, points } from "@/lib/intraday";

function tone(value: number): string {
  return value > 0 ? "text-emerald-400" : value < 0 ? "text-rose-400" : "text-slate-100";
}

function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

function Row({ name, candle, live, now }: { name: string; candle: MinuteCandle | undefined; live: boolean; now: number }) {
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
              <dd className="font-mono tabular-nums text-slate-100">{formatPrice(move.open, 2)}</dd>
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

function Line({ name, candle, now }: { name: string; candle: MinuteCandle | undefined; now: number }) {
  const move = candleIsCurrent(candle, now) ? candleMove(candle) : null;
  const cell = (value: number | undefined) => (
    <td className={`py-1.5 pl-3 text-right font-mono tabular-nums ${value === undefined ? "text-slate-500" : tone(value)}`}>
      {value === undefined ? "--" : points(value)}
    </td>
  );
  return (
    <tr>
      <th scope="row" className="py-1.5 text-left font-semibold text-slate-200">
        {name}
      </th>
      {cell(move?.now)}
      {cell(move?.high)}
      {cell(move?.low)}
    </tr>
  );
}

/** How far the candle now forming has moved from its open: the index or share, and the options of the buttons. */
export function CandleCard({ main, options, live }: {
  main: { name: string; candle: MinuteCandle | undefined };
  options: Array<{ name: string; candle: MinuteCandle | undefined }>;
  live: boolean;
}) {
  const now = useNow();
  return (
    <section className={CARD} aria-label="Current 1-minute candle">
      <h2 className="mb-2 text-sm font-bold text-slate-100">Current 1-minute candle</h2>
      <Row {...main} live={live} now={now} />
      {options.length > 0 && live && (
        <table className="mt-2 w-full text-xs">
          <thead className="text-[11px] text-slate-400">
            <tr>
              <th className="text-left font-normal">Points from open</th>
              <th className="pl-3 text-right font-normal">Now</th>
              <th className="pl-3 text-right font-normal">High</th>
              <th className="pl-3 text-right font-normal">Low</th>
            </tr>
          </thead>
          <tbody>
            {options.map((o) => (
              <Line key={o.name} {...o} now={now} />
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
