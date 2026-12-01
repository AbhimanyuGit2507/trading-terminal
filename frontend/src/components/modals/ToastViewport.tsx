"use client";

import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useRiskStore } from "@/stores/riskStore";
import { useStrategyStore } from "@/stores/strategyStore";

interface ToastItem {
  id: number;
  text: string;
  tone: "info" | "ok" | "err";
}

let nextToastId = 1;

export function ToastViewport() {
  const notice = useStrategyStore((s) => s.lastExecutionNotice);
  const noticeSeq = useStrategyStore((s) => s.noticeSeq);
  const riskError = useRiskStore((s) => s.lastRiskError);
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  useEffect(() => {
    if (!notice) return;
    const low = notice.toLowerCase();
    const tone: ToastItem["tone"] =
      low.includes("failed") || low.includes("error") || low.includes("breached") || low.includes("rejected")
        ? "err"
        : low.includes("saved") || low.includes("executed") || low.includes("rolled") || low.includes("submitted") || low.includes("squared") || low.includes("exited")
          ? "ok"
          : "info";
    const id = nextToastId++;
    setToasts((prev) => [...prev.slice(-2), { id, text: notice, tone }]);
    const timer = setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3400);
    return () => clearTimeout(timer);
  }, [notice, noticeSeq]);

  useEffect(() => {
    if (!riskError) return;
    const id = nextToastId++;
    setToasts((prev) => [...prev.slice(-2), { id, text: riskError, tone: "err" }]);
    const timer = setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4200);
    return () => clearTimeout(timer);
  }, [riskError]);

  if (toasts.length === 0) return null;

  return (
    <div
      aria-live="polite"
      className="pointer-events-none fixed bottom-4 right-4 z-50 flex max-w-sm flex-col gap-2"
    >
      {toasts.map((t) => {
        const Icon =
          t.tone === "err" ? AlertCircle : t.tone === "ok" ? CheckCircle2 : Info;
        const cls =
          t.tone === "err"
            ? "border-rose-500/40 bg-[#1a1017]/95 text-rose-200"
            : t.tone === "ok"
              ? "border-emerald-500/40 bg-[#0d1c17]/95 text-emerald-200"
              : "border-blue-500/40 bg-[#0f172a]/95 text-blue-100";

        return (
          <div
            key={t.id}
            className={`pop-enter pointer-events-auto flex items-start gap-2 rounded-lg border px-3 py-2 text-xs shadow-2xl backdrop-blur ${cls}`}
          >
            <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="flex-1 leading-snug">{t.text}</span>
            <button
              type="button"
              onClick={() =>
                setToasts((prev) => prev.filter((item) => item.id !== t.id))
              }
              aria-label="Dismiss notification"
              className="opacity-60 hover:opacity-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
}

