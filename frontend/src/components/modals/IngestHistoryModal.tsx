"use client";

import { useEffect, useRef, useState } from "react";
import { Download, X } from "lucide-react";
import { ingestDhanHistory } from "@/lib/api/client";
import type { IndexSymbol } from "@/lib/api/types";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useUiStore } from "@/stores/uiStore";

const SYMBOLS: IndexSymbol[] = ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"];

export function IngestHistoryModal() {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const activeDrawer = useUiStore((s) => s.activeDrawer);
  const ingestPrompt = useUiStore((s) => s.ingestPrompt);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const currentSymbol = useMarketStore((s) => s.symbol);
  const loadAvailableDates = useSimulatorStore((s) => s.loadAvailableDates);

  const isOpen = activeDrawer === "ingest";
  const [symbol, setSymbol] = useState<IndexSymbol>(currentSymbol);
  const [fromDate, setFromDate] = useState("2026-10-18");
  const [toDate, setToDate] = useState("2026-11-17");
  const [expiryFlag, setExpiryFlag] = useState<"WEEK" | "MONTH">("WEEK");
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<{ kind: "ok" | "err"; msg: string } | null>(null);

  useEffect(() => {
    if (ingestPrompt) {
      setSymbol(ingestPrompt.symbol);
      setFromDate(ingestPrompt.fromDate);
      setToDate(ingestPrompt.toDate);
    } else {
      setSymbol(currentSymbol);
    }
  }, [currentSymbol, ingestPrompt]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (isOpen) {
      setNotice(null);
      if (!dialog.open) dialog.showModal();
    } else if (dialog.open) {
      dialog.close();
    }
  }, [isOpen]);

  const handleClose = () => {
    if (dialogRef.current) {
      dialogRef.current.returnValue = "";
      if (dialogRef.current.open) dialogRef.current.close();
    }
    setActiveDrawer(null);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setNotice(null);
    try {
      const res = await ingestDhanHistory({
        symbol,
        from_date: fromDate,
        to_date: toDate,
        expiry_flag: expiryFlag,
      });
      await loadAvailableDates(symbol);
      setNotice({
        kind: "ok",
        msg: `Downloaded ${res.bars_written.toLocaleString("en-IN")} 1m bars (${res.files_written} Parquet files) across ${res.available_dates.length} trading days.`,
      });
    } catch (err) {
      setNotice({
        kind: "err",
        msg: err instanceof Error ? err.message : "Failed to ingest historical Dhan data.",
      });
    } finally {
      setLoading(false);
    }
  };

  return (
    <dialog
      ref={dialogRef}
      closedby="any"
      aria-labelledby="ingest-history-title"
      onClose={() => {
        if (dialogRef.current) dialogRef.current.returnValue = "";
        if (isOpen) setActiveDrawer(null);
      }}
      className="m-auto w-full max-w-md rounded-xl border border-slate-700 bg-[#111827] p-0 text-slate-100 shadow-2xl"
    >
      <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
        <div className="flex items-center gap-2">
          <Download className="h-4 w-4 text-teal-400" />
          <h1 id="ingest-history-title" className="text-sm font-bold">
            Download DhanHQ Historical Options Data
          </h1>
        </div>
        <button
          type="button"
          onClick={handleClose}
          aria-label="Close download modal"
          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3 px-5 py-4 text-xs">
        {ingestPrompt?.reason ? (
          <div className="rounded border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-amber-200">
            {ingestPrompt.reason}
          </div>
        ) : (
          <p className="text-slate-400">
            Pulls real 1-minute expired option candles from DhanHQ <code className="text-slate-200">/v2/charts/rollingoption</code> into local DuckDB Parquet for dates beyond the local recent cache.
          </p>
        )}

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label htmlFor="ingest-symbol" className="block text-slate-400">
              Index
            </label>
            <select
              id="ingest-symbol"
              autoFocus
              value={symbol}
              onChange={(e) => setSymbol(e.target.value as IndexSymbol)}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
            >
              {SYMBOLS.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="ingest-flag" className="block text-slate-400">
              Expiry Series
            </label>
            <select
              id="ingest-flag"
              value={expiryFlag}
              onChange={(e) => setExpiryFlag(e.target.value as "WEEK" | "MONTH")}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
            >
              <option value="WEEK">Weekly + Near</option>
              <option value="MONTH">Monthly</option>
            </select>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label htmlFor="ingest-from" className="block text-slate-400">
              From Date
            </label>
            <input
              id="ingest-from"
              type="date"
              value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
            />
          </div>
          <div>
            <label htmlFor="ingest-to" className="block text-slate-400">
              To Date
            </label>
            <input
              id="ingest-to"
              type="date"
              value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-white"
            />
          </div>
        </div>

        {notice && (
          <div
            className={`rounded border px-3 py-2 ${
              notice.kind === "ok"
                ? "border-emerald-500/40 bg-emerald-950/30 text-emerald-200"
                : "border-rose-500/40 bg-rose-950/30 text-rose-200"
            }`}
          >
            {notice.msg}
          </div>
        )}

        <div className="flex justify-end gap-2 pt-1">
          <button
            type="button"
            onClick={handleClose}
            className="rounded border border-slate-700 bg-slate-800 px-3 py-1.5 font-medium text-slate-200 hover:bg-slate-700"
          >
            Close
          </button>
          <button
            type="submit"
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded bg-teal-600 px-3.5 py-1.5 font-semibold text-white hover:bg-teal-500 disabled:opacity-50"
          >
            <Download className="h-3.5 w-3.5" />
            <span>{loading ? "Downloading…" : "Download to Parquet"}</span>
          </button>
        </div>
      </form>
    </dialog>
  );
}

