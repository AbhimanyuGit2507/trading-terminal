"use client";

import { useState } from "react";
import { setBrokerLossLimit } from "@/lib/api/client";
import { formatInr } from "@/lib/format";
import { useRiskStore } from "@/stores/riskStore";
import { CommitNumberInput } from "./CommitNumberInput";

const FIELDS = [
  { key: "daily_max_loss_inr", label: "Daily max loss (₹)", step: 1000 },
  { key: "max_lots_per_order", label: "Max lots per order", step: 1 },
  { key: "max_open_lots", label: "Max open lots", step: 1 },
  { key: "max_daily_trades", label: "Max trades a day", step: 1 },
] as const;

/** Limits the server enforces on every Dhan order, even with the browser closed. */
export function RiskLimitsForm() {
  const riskState = useRiskStore((s) => s.riskState);
  const updateRiskLimits = useRiskStore((s) => s.updateRiskLimits);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  if (!riskState) return <p className="text-xs text-slate-400">Loading limits…</p>;

  const save = async (key: (typeof FIELDS)[number]["key"], label: string, value: number | null) => {
    if (value === null) {
      setMessage({ ok: false, text: `${label} can't be empty. The old limit is still active.` });
      return;
    }
    const res = await updateRiskLimits({ [key]: value });
    setMessage(
      res.ok ? { ok: true, text: `${label} saved.` } : { ok: false, text: res.error ?? "Not saved" }
    );
  };

  const copyToDhan = async () => {
    const limit = formatInr(riskState.daily_max_loss_inr, 0);
    if (
      !window.confirm(
        `Set a ${limit} loss limit at Dhan for today? Dhan will close every position in the account, including ones opened elsewhere, when today's loss reaches it.`
      )
    ) {
      return;
    }
    setBusy(true);
    try {
      const res = await setBrokerLossLimit();
      setMessage({ ok: true, text: `Dhan answered: ${res.status}. It is valid for today only.` });
    } catch (err) {
      setMessage({ ok: false, text: err instanceof Error ? err.message : "Dhan refused the limit" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2 text-xs">
      <div className="grid grid-cols-2 gap-2">
        {FIELDS.map(({ key, label, step }) => (
          <label key={key} className="block text-[11px] text-slate-400">
            {label}
            <CommitNumberInput
              label={label}
              step={step}
              value={riskState[key]}
              onCommit={(v) => void save(key, label, v)}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white focus:border-blue-500 focus:outline-none"
            />
          </label>
        ))}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className={message && !message.ok ? "text-rose-300" : "text-slate-400"}>
          {message?.text ?? "A limit is saved when you press Enter or leave its box."}
        </span>
        <button
          type="button"
          disabled={busy}
          onClick={() => void copyToDhan()}
          className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-40"
        >
          {busy ? "Asking Dhan…" : "Also set loss limit at Dhan"}
        </button>
      </div>
    </div>
  );
}
