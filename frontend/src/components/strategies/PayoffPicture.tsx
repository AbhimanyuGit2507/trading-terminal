import { useId } from "react";
import type { Shape } from "@/lib/strategyShape";

const W = 200;
const H = 84;
const EDGE = 6;

/** The form of the result at expiry: left is a fall of the price, right a rise. Without numbers, so it is no forecast. */
export function PayoffPicture({ shape, label }: { shape: Shape; label: string }) {
  const id = useId();
  const all = shape.curves.flat();
  const [x0, x1] = [Math.min(...all.map((p) => p[0])), Math.max(...all.map((p) => p[0]))];
  const [y0, y1] = [Math.min(0, ...all.map((p) => p[1])), Math.max(0, ...all.map((p) => p[1]))];
  const x = (v: number) => ((v - x0) / (x1 - x0 || 1)) * W;
  const y = (v: number) => EDGE + ((y1 - v) / (y1 - y0 || 1)) * (H - 2 * EDGE);
  const zero = y(0);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={label} className="block h-24 w-full rounded-lg bg-[#0b1120]">
      <clipPath id={`${id}-win`}>
        <rect x="0" y="0" width={W} height={zero} />
      </clipPath>
      <clipPath id={`${id}-lose`}>
        <rect x="0" y={zero} width={W} height={H - zero} />
      </clipPath>
      {shape.curves.map((curve, i) => {
        const line = curve.map(([a, b]) => `${x(a).toFixed(1)},${y(b).toFixed(1)}`).join(" ");
        const area = `0,${zero} ${line} ${W},${zero}`;
        return (["win", "lose"] as const).map((part) => (
          <g key={`${i}-${part}`} clipPath={`url(#${id}-${part})`} className={part === "win" ? "fill-emerald-500 stroke-emerald-400" : "fill-rose-500 stroke-rose-400"}>
            <polygon points={area} fillOpacity={i === 0 ? 0.22 : 0.1} stroke="none" />
            <polyline points={line} fill="none" strokeWidth="2" strokeDasharray={i === 0 ? undefined : "5 4"} vectorEffect="non-scaling-stroke" />
          </g>
        ));
      })}
      <line x1="0" x2={W} y1={zero} y2={zero} className="stroke-slate-500" strokeWidth="1" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
