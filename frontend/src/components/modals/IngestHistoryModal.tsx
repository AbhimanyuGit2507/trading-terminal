"use client";

import { useEffect, useRef, useState } from "react";
import { Download, Square, X } from "lucide-react";
import { DatePicker } from "@/components/ui/DatePicker";
import {
  cancelDhanHistoryIngest,
  getDhanIngestStatus,
  startDhanHistoryIngest,
} from "@/lib/api/client";
import type { HistoryIngestFlag, IndexSymbol, IngestJobStatus } from "@/lib/api/types";
import { getIstDateStr, shiftIstDateStr, shiftIstMonthsStr } from "@/lib/format";
import { noteUse } from "@/lib/rest";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useUiStore } from "@/stores/uiStore";

const SYMBOLS: IndexSymbol[] = ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"];

function isoYearsAgo(years: number): string {
  return shiftIstDateStr(getIstDateStr(), -365 * years);
}

function isoMonthsAgo(months: number): string {
  return shiftIstMonthsStr(getIstDateStr(), -months);
}

function todayIso(): string {
  return getIstDateStr();
}

export function IngestHistoryModal() {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const activeDrawer = useUiStore((s) => s.activeDrawer);
  const ingestPrompt = useUiStore((s) => s.ingestPrompt);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const currentSymbol = useMarketStore((s) => s.symbol);
  const loadAvailableDates = useSimulatorStore((s) => s.loadAvailableDates);

  const isOpen = activeDrawer === "ingest";
  const [symbol, setSymbol] = useState<IndexSymbol>(currentSymbol);
  const [fromDate, setFromDate] = useState(""); // filled in on opening: the page is built on another day
  const [toDate, setToDate] = useState("");
  const [expiryFlag, setExpiryFlag] = useState<HistoryIngestFlag>("ALL");
  const [job, setJob] = useState<IngestJobStatus | null>(null);
  const [starting, setStarting] = useState(false);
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
      setFromDate((day) => day || isoMonthsAgo(1));
      setToDate((day) => day || todayIso());
      if (!dialog.open) dialog.showModal();
      void getDhanIngestStatus()
        .then((st) => setJob(st))
        .catch(() => undefined);
    } else if (dialog.open) {
      dialog.close();
    }
  }, [isOpen]);

  const isRunning = job?.status === "running";

  useEffect(() => {
    if (!isOpen || !isRunning) return;
    const timer = setInterval(() => {
      noteUse(); // the server must not sleep in the middle of a download
      void getDhanIngestStatus()
        .then(async (st) => {
          setJob(st);
          if (st.status === "completed") {
            await loadAvailableDates(st.symbol);
            window.dispatchEvent(new CustomEvent("tradefastly-history-ingested", { detail: { symbol: st.symbol } }));
            if (st.bars_written === 0) {
              setNotice({
                kind: "err",
                msg: `DhanHQ returned 0 1-minute bars for this date range${
                  st.skipped_windows > 0 ? ` (${st.skipped_windows} unsupported/empty day(s) skipped)` : ""
                }. Note: Dhan rolling-option API may not serve today's or holiday bars.`,
              });
            } else {
              setNotice({
                kind: "ok",
                msg: `Saved ${st.bars_written.toLocaleString("en-IN")} 1m bars (${st.files_written} partitions, ${st.available_dates.length} trading days)${
                  st.skipped_windows > 0 ? ` · skipped ${st.skipped_windows} empty/unsupported day(s)` : ""
                }.`,
              });
            }
          } else if (st.status === "failed") {
            setNotice({
              kind: "err",
              msg: st.error || "DhanHQ historical ingestion failed.",
            });
          } else if (st.status === "cancelled") {
            await loadAvailableDates(st.symbol);
            setNotice({
              kind: "ok",
              msg: `Stopped early — kept ${st.bars_written.toLocaleString("en-IN")} downloaded 1m bars.`,
            });
          }
        })
        .catch(() => undefined);
    }, 4000);
    return () => clearInterval(timer);
  }, [isOpen, isRunning, loadAvailableDates]);

  const handleClose = () => {
    if (dialogRef.current) {
      dialogRef.current.returnValue = "";
      if (dialogRef.current.open) dialogRef.current.close();
    }
    setActiveDrawer(null);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setStarting(true);
    setNotice(null);
    try {
      const st = await startDhanHistoryIngest({
        symbol,
        from_date: fromDate,
        to_date: toDate,
        expiry_flag: expiryFlag,
      });
      setJob(st);
    } catch (err) {
      setNotice({
        kind: "err",
        msg: err instanceof Error ? err.message : "Failed to start historical ingestion.",
      });
    } finally {
      setStarting(false);
    }
  };

  const handleCancel = async () => {
    try {
      const st = await cancelDhanHistoryIngest();
      setJob(st);
    } catch {
      // ignore
    }
  };

  const pct =
    job && job.windows_total > 0
      ? Math.min(100, Math.round((job.windows_done / job.windows_total) * 100))
      : 0;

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
            Downloads real 1m expired options via <code className="text-slate-200">/v2/charts/rollingoption</code> into Parquet &amp; persists partitions in Postgres.
          </p>
        )}

        {/* Quick Multi-Year Presets */}
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Range:
          </span>
          {[
            { label: "1 Month", fn: () => isoMonthsAgo(1) },
            { label: "1 Year", fn: () => isoYearsAgo(1) },
            { label: "5 Years", fn: () => isoYearsAgo(5) },
          ].map((p) => (
            <button
              key={p.label}
              type="button"
              disabled={isRunning}
              onClick={() => {
                setFromDate(p.fn());
                setToDate(todayIso());
              }}
              className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-medium text-slate-200 hover:border-teal-500/60 hover:text-white disabled:opacity-40"
            >
              {p.label}
            </button>
          ))}
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label htmlFor="ingest-symbol" className="block text-slate-400">
              Index
            </label>
            <select
              id="ingest-symbol"
              autoFocus
              disabled={isRunning}
              value={symbol}
              onChange={(e) => setSymbol(e.target.value as IndexSymbol)}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white disabled:opacity-50"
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
              disabled={isRunning}
              value={expiryFlag}
              onChange={(e) => setExpiryFlag(e.target.value as HistoryIngestFlag)}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white disabled:opacity-50"
            >
              <option value="ALL">All (Weekly + Monthly)</option>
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
            <DatePicker
              id="ingest-from"
              label="From date"
              disabled={isRunning}
              value={fromDate}
              max={getIstDateStr()}
              onChange={setFromDate}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
            />
          </div>
          <div>
            <label htmlFor="ingest-to" className="block text-slate-400">
              To Date
            </label>
            <DatePicker
              id="ingest-to"
              label="To date"
              disabled={isRunning}
              value={toDate}
              max={getIstDateStr()}
              onChange={setToDate}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-white"
            />
          </div>
        </div>

        {isRunning && job && (
          <div className="space-y-1.5 rounded border border-teal-500/30 bg-teal-950/20 px-3 py-2">
            <div className="flex items-center justify-between text-[11px] font-medium text-teal-200">
              <span>{job.current_window || "Downloading…"}</span>
              <span className="font-mono">{pct}% ({job.windows_done}/{job.windows_total})</span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                className="h-full bg-teal-500 transition-all duration-300"
                style={{ width: `${pct}%` }}
              />
            </div>
            <div className="text-[10px] text-slate-400">
              Bars written: <strong className="text-slate-200">{job.bars_written.toLocaleString("en-IN")}</strong>
              {job.skipped_windows > 0 && ` · Skipped days: ${job.skipped_windows}`}
            </div>
          </div>
        )}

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
          {isRunning ? (
            <button
              type="button"
              onClick={() => void handleCancel()}
              className="inline-flex items-center gap-1.5 rounded bg-rose-600 px-3.5 py-1.5 font-semibold text-white hover:bg-rose-500"
            >
              <Square className="h-3 w-3" />
              <span>Stop &amp; Save</span>
            </button>
          ) : (
            <button
              type="submit"
              disabled={starting}
              className="inline-flex items-center gap-1.5 rounded bg-teal-600 px-3.5 py-1.5 font-semibold text-white hover:bg-teal-500 disabled:opacity-50"
            >
              <Download className="h-3.5 w-3.5" />
              <span>{starting ? "Starting…" : "Download to Server"}</span>
            </button>
          )}
        </div>
      </form>
    </dialog>
  );
}
