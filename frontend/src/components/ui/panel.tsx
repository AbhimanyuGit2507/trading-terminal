"use client";

import { AlertTriangle, CheckCircle2, XCircle } from "lucide-react";
import { type InputHTMLAttributes, type ReactNode, useState } from "react";
import type { Verdict } from "@/lib/automation";
import { formatSignedInr } from "@/lib/format";

export const CARD = "rounded-xl border border-slate-800 bg-[#111827] p-3 sm:p-4";
export const BUTTON =
  "inline-flex items-center justify-center gap-1.5 rounded-lg px-3 py-2 text-xs font-bold text-white disabled:opacity-50";
export const QUIET_BUTTON =
  "inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50";
export const FIELD =
  "rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white focus:border-blue-500 focus:outline-none disabled:opacity-40";
export const TH = "px-2 py-2 font-semibold";

export function errorText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Try again.";
}

export function money(value: number) {
  return (
    <span className={value >= 0 ? "text-emerald-400" : "text-rose-400"}>{formatSignedInr(value, 0)}</span>
  );
}

export function Fact({ label, value, note }: { label: string; value: ReactNode; note?: string }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2">
      <div className="text-[11px] text-slate-400">{label}</div>
      <div className="mt-0.5 text-sm font-bold text-slate-100">{value}</div>
      {note && <div className="text-[11px] text-slate-400">{note}</div>}
    </div>
  );
}

export function Problem({ text }: { text: string | null }) {
  return text ? (
    <p role="alert" className="mt-2 text-xs text-rose-400">
      {text}
    </p>
  ) : null;
}

export function Choice<T extends string | number>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: ReadonlyArray<{ value: T; label: string }>;
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="flex rounded-lg border border-slate-800 bg-slate-900 p-0.5">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          aria-pressed={o.value === value}
          onClick={() => onChange(o.value)}
          className={`rounded-md px-2.5 py-1.5 text-[11px] font-semibold ${
            o.value === value ? "bg-blue-600 text-white" : "text-slate-400 hover:text-slate-200"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

const VERDICT_STYLE = {
  good: { box: "border-emerald-500/40 bg-emerald-950/40", icon: <CheckCircle2 className="h-5 w-5 text-emerald-400" /> },
  caution: { box: "border-amber-500/40 bg-amber-950/40", icon: <AlertTriangle className="h-5 w-5 text-amber-400" /> },
  bad: { box: "border-rose-500/40 bg-rose-950/40", icon: <XCircle className="h-5 w-5 text-rose-400" /> },
};

export function VerdictBox({ verdict }: { verdict: Verdict }) {
  const style = VERDICT_STYLE[verdict.tone];
  return (
    <div className={`flex gap-2.5 rounded-lg border p-3 ${style.box}`}>
      <span className="shrink-0">{style.icon}</span>
      <div>
        <div className="text-sm font-bold text-slate-100">{verdict.title}</div>
        <p className="mt-0.5 text-xs leading-relaxed text-slate-300">{verdict.detail}</p>
      </div>
    </div>
  );
}

/** A number that may be left empty (null). Keeps what is typed, so "0." or "-" can be finished. */
export function NumberBox({
  value,
  onChange,
  ...rest
}: { value: number | null | undefined; onChange: (value: number | null) => void } & Omit<
  InputHTMLAttributes<HTMLInputElement>,
  "value" | "onChange" | "type"
>) {
  const [text, setText] = useState(value == null ? "" : String(value));
  const [seen, setSeen] = useState(value ?? null);
  if ((value ?? null) !== seen) {
    // Changed from outside, for example by picking a ready strategy.
    setSeen(value ?? null);
    if ((text.trim() === "" ? null : Number(text)) !== (value ?? null)) setText(value == null ? "" : String(value));
  }
  return (
    <input
      {...rest}
      type="number"
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        const next = e.target.value.trim() === "" ? null : Number(e.target.value);
        setSeen(next);
        onChange(next);
      }}
    />
  );
}
