"use client";

import { Activity, Lock, Moon, RefreshCw, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { useBackendStore } from "@/stores/backendStore";

export function TerminalAuthGate() {
  const phase = useBackendStore((s) => s.phase);
  const wakeAttempts = useBackendStore((s) => s.wakeAttempts);
  const wakeElapsedSec = useBackendStore((s) => s.wakeElapsedSec);
  const authError = useBackendStore((s) => s.authError);
  const unlockWithPasscode = useBackendStore((s) => s.unlockWithPasscode);

  const [passcode, setPasscode] = useState("");
  const [remember, setRemember] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  if (phase === "ready") return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!passcode.trim()) return;
    setSubmitting(true);
    await unlockWithPasscode(passcode, remember);
    setSubmitting(false);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-[#070b12]/95 p-4 backdrop-blur-sm">
      <div className="w-full max-w-md rounded-xl border border-slate-800 bg-[#111827] p-6 shadow-2xl">
        <div className="mb-4 flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-teal-500/40 bg-teal-500/15 text-teal-400">
            <Activity className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-base font-bold tracking-tight text-white">
              TradeFastly{" "}
              <span className="ml-1 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-teal-300">
                PRO F&amp;O
              </span>
            </h1>
            <p className="text-[11px] text-slate-400">
              Single-User F&amp;O Execution &amp; Strategy Terminal
            </p>
          </div>
        </div>

        {(phase === "checking" || phase === "waking") && (
          <div className="space-y-3 rounded-lg border border-slate-800 bg-[#0b0f17] p-4">
            <div className="flex items-center gap-2 text-xs font-semibold text-teal-300">
              <RefreshCw className="h-4 w-4 animate-spin" />
              <span>
                {phase === "checking"
                  ? "Connecting to TradeFastly Backend…"
                  : "Waking TradeFastly Backend Engine…"}
              </span>
            </div>
            <p className="text-[11px] leading-relaxed text-slate-400">
              {phase === "waking"
                ? `Backend cold-start detected (Render free tier wakes in ~30–50s). Attempt #${wakeAttempts} · ${wakeElapsedSec}s elapsed.`
                : "Verifying backend readiness and single-user session security."}
            </p>
          </div>
        )}

        {phase === "resting" && (
          <div className="space-y-2 rounded-lg border border-slate-800 bg-[#0b0f17] p-4">
            <p className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Moon className="h-4 w-4 text-teal-300" /> Paused while not in use
            </p>
            <p className="text-xs leading-relaxed text-slate-400">
              This saves the server&apos;s free hours. Your work is still here. The server may take up to a minute
              to wake.
            </p>
            <button
              type="button"
              className="w-full rounded-lg bg-teal-600 px-4 py-2 text-sm font-semibold text-white hover:bg-teal-500"
            >
              Tap anywhere to continue
            </button>
          </div>
        )}

        {phase === "locked" && (
          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3">
            <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
              <Lock className="h-3.5 w-3.5 text-amber-400" />
              <span>Enter Terminal Passcode</span>
            </div>

            <input
              type="password"
              autoFocus
              required
              placeholder="TERMINAL_ACCESS_KEY"
              value={passcode}
              onChange={(e) => setPasscode(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 font-mono text-xs text-white focus:border-teal-500 focus:outline-none"
            />

            <label className="flex cursor-pointer items-center gap-2 text-[11px] text-slate-400">
              <input
                type="checkbox"
                checked={remember}
                onChange={(e) => setRemember(e.target.checked)}
                className="accent-teal-500"
              />
              <span>Remember on this browser</span>
            </label>

            {authError && (
              <div className="rounded border border-rose-500/40 bg-rose-950/40 px-3 py-1.5 text-[11px] text-rose-300">
                {authError}
              </div>
            )}

            <button
              type="submit"
              disabled={submitting || !passcode.trim()}
              className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-teal-600 px-4 py-2 text-xs font-semibold text-white hover:bg-teal-500 disabled:opacity-40"
            >
              <ShieldCheck className="h-4 w-4" />
              {submitting ? "Verifying…" : "Unlock Terminal"}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}

