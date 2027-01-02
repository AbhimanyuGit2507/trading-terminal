"use client";

import { useEffect, useRef, useState } from "react";
import { CalendarOff, Clock, Download, Plus, Sliders, X } from "lucide-react";
import { DatePicker } from "@/components/ui/DatePicker";
import {
  getMarketSchedule,
  triggerAutoIngestNow,
  updateMarketSchedule,
} from "@/lib/api/client";
import { formatDay } from "@/lib/format";
import type { MarketScheduleResponse } from "@/lib/api/types";
import { AutomaticRealChoice } from "@/components/modals/AutomaticRealChoice";
import { RiskLimitsForm } from "@/components/ui/RiskLimitsForm";
import { useMarketStore } from "@/stores/marketStore";
import { useSimulatorStore } from "@/stores/simulatorStore";
import { useUiStore } from "@/stores/uiStore";

const WEEKDAYS: Array<{ id: number; label: string }> = [
  { id: 0, label: "Mon" },
  { id: 1, label: "Tue" },
  { id: 2, label: "Wed" },
  { id: 3, label: "Thu" },
  { id: 4, label: "Fri" },
  { id: 5, label: "Sat" },
  { id: 6, label: "Sun" },
];

export function AdminMarketModal() {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const activeDrawer = useUiStore((s) => s.activeDrawer);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const isOpen = activeDrawer === "admin";

  const [loading, setLoading] = useState(false);
  const [loaded, setLoaded] = useState(false); // saving before that would wipe the holidays
  const [saving, setSaving] = useState(false);
  const [runningIngest, setRunningIngest] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [marketOpenIst, setMarketOpenIst] = useState("09:15");
  const [marketCloseIst, setMarketCloseIst] = useState("15:45");
  const [tradingWeekdays, setTradingWeekdays] = useState<number[]>([0, 1, 2, 3, 4]);
  const [holidays, setHolidays] = useState<string[]>([]);
  const [newHoliday, setNewHoliday] = useState("");
  const [freezeOffHours, setFreezeOffHours] = useState(true);
  const [autoIngestEnabled, setAutoIngestEnabled] = useState(true);
  const [autoIngestTimeIst, setAutoIngestTimeIst] = useState("17:00");
  const [statusMeta, setStatusMeta] = useState<Pick<
    MarketScheduleResponse,
    "is_market_open_now" | "market_status_reason" | "last_auto_ingest_date" | "last_auto_ingest_status"
  > | null>(null);

  const applyResponse = (res: MarketScheduleResponse) => {
    setLoaded(true);
    setMarketOpenIst(res.market_open_ist);
    setMarketCloseIst(res.market_close_ist);
    setTradingWeekdays(res.trading_weekdays);
    setHolidays(res.holidays);
    setFreezeOffHours(res.freeze_off_market_hours);
    setAutoIngestEnabled(res.auto_ingest_enabled);
    setAutoIngestTimeIst(res.auto_ingest_time_ist);
    setStatusMeta({
      is_market_open_now: res.is_market_open_now,
      market_status_reason: res.market_status_reason,
      last_auto_ingest_date: res.last_auto_ingest_date,
      last_auto_ingest_status: res.last_auto_ingest_status,
    });
  };

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (isOpen) {
      if (!dialog.open) dialog.showModal();
      setLoading(true);
      setLoaded(false);
      setError(null);
      setNotice(null);
      void getMarketSchedule()
        .then(applyResponse)
        .catch((err) => {
          setError(err instanceof Error ? err.message : "Failed to load market schedule");
        })
        .finally(() => setLoading(false));
    } else if (dialog.open) {
      dialog.close();
    }
  }, [isOpen]);

  const handleClose = () => {
    if (dialogRef.current?.open) dialogRef.current.close();
    setActiveDrawer(null);
  };

  const toggleWeekday = (dayId: number) => {
    setTradingWeekdays((prev) =>
      prev.includes(dayId)
        ? prev.length > 1
          ? prev.filter((d) => d !== dayId)
          : prev
        : [...prev, dayId].sort((a, b) => a - b)
    );
  };

  const handleAddHoliday = () => {
    const clean = newHoliday.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(clean)) return;
    if (!holidays.includes(clean)) {
      setHolidays((prev) => [...prev, clean].sort());
    }
    setNewHoliday("");
  };

  const handleSave = async () => {
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await updateMarketSchedule({
        market_open_ist: marketOpenIst,
        market_close_ist: marketCloseIst,
        trading_weekdays: tradingWeekdays,
        holidays,
        freeze_off_market_hours: freezeOffHours,
        auto_ingest_enabled: autoIngestEnabled,
        auto_ingest_time_ist: autoIngestTimeIst,
      });
      applyResponse(updated);
      useMarketStore.getState().setMarketSchedule(updated);
      void useMarketStore.getState().loadChain(useMarketStore.getState().symbol);
      setNotice("Market hours, holidays & auto-ingest settings saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save settings");
    } finally {
      setSaving(false);
    }
  };

  const handleRunAutoIngest = async () => {
    setRunningIngest(true);
    setError(null);
    setNotice(null);
    try {
      const res = await triggerAutoIngestNow();
      setNotice(
        res.status
          ? String(res.status)
          : `Daily download finished (${res.total_bars ?? 0} bars for ${formatDay(res.date)}).`
      );
      const refreshed = await getMarketSchedule();
      applyResponse(refreshed);
      useMarketStore.getState().setMarketSchedule(refreshed);
      const sym = useMarketStore.getState().symbol;
      void useSimulatorStore.getState().loadAvailableDates(sym);
      window.dispatchEvent(new CustomEvent("tradefastly-history-ingested", { detail: { symbol: sym } }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Daily download failed");
    } finally {
      setRunningIngest(false);
    }
  };

  return (
    <dialog
      ref={dialogRef}
      closedby="any"
      onClose={() => {
        if (activeDrawer === "admin") setActiveDrawer(null);
      }}
      aria-labelledby="admin-market-title"
      className="m-auto w-full max-w-2xl rounded-xl border border-slate-700 bg-[#111827] p-5 text-slate-100 shadow-2xl"
    >
      <div className="flex items-center justify-between border-b border-slate-800 pb-3">
        <div className="flex items-center gap-2">
          <Sliders className="h-4 w-4 text-teal-400" />
          <h2 id="admin-market-title" className="text-sm font-semibold text-white">
            Admin · Market Hours, Holidays &amp; Daily Auto-Download
          </h2>
          {statusMeta && (
            <span
              className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                statusMeta.is_market_open_now
                  ? "bg-emerald-500/20 text-emerald-300"
                  : "bg-amber-500/20 text-amber-300"
              }`}
            >
              {statusMeta.is_market_open_now
                ? "MARKET OPEN"
                : `CLOSED (${statusMeta.market_status_reason})`}
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={handleClose}
          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
          aria-label="Close Admin modal"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="mt-4 space-y-4 text-xs">
        {loading && <div className="text-slate-400">Loading schedule configuration…</div>}
        {error && (
          <div className="rounded border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-rose-200">
            {error}
          </div>
        )}
        {notice && (
          <div className="rounded border border-emerald-500/40 bg-emerald-950/40 px-3 py-2 text-emerald-200">
            {notice}
          </div>
        )}

        {/* Market Hours */}
        <div className="grid grid-cols-1 gap-3 rounded-lg border border-slate-800 bg-slate-900/60 p-3 sm:grid-cols-2">
          <div>
            <label className="mb-1 flex items-center gap-1 text-[11px] font-semibold text-slate-300">
              <Clock className="h-3.5 w-3.5 text-teal-400" />
              Market Open (IST)
            </label>
            <input
              type="time"
              value={marketOpenIst}
              onChange={(e) => setMarketOpenIst(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-white"
            />
          </div>
          <div>
            <label className="mb-1 flex items-center gap-1 text-[11px] font-semibold text-slate-300">
              <Clock className="h-3.5 w-3.5 text-amber-400" />
              Market Close (IST)
            </label>
            <input
              type="time"
              value={marketCloseIst}
              onChange={(e) => setMarketCloseIst(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-white"
            />
          </div>

          <div className="sm:col-span-2">
            <div className="mb-1.5 text-[11px] font-semibold text-slate-300">Trading Days</div>
            <div className="flex flex-wrap gap-1.5">
              {WEEKDAYS.map((wd) => {
                const active = tradingWeekdays.includes(wd.id);
                return (
                  <button
                    key={wd.id}
                    type="button"
                    onClick={() => toggleWeekday(wd.id)}
                    className={`rounded border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                      active
                        ? "border-teal-500/50 bg-teal-600/25 text-teal-200"
                        : "border-slate-700 bg-slate-950 text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {wd.label}
                  </button>
                );
              })}
            </div>
          </div>

          <label className="sm:col-span-2 flex cursor-pointer items-center gap-2 pt-1 text-slate-200">
            <input
              type="checkbox"
              checked={freezeOffHours}
              onChange={(e) => setFreezeOffHours(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-slate-600 accent-teal-500"
            />
            <span>
              Freeze live feed &amp; disable continuous ticks outside market hours / on holidays
            </span>
          </label>
        </div>

        {/* Holidays */}
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-300">
              <CalendarOff className="h-3.5 w-3.5 text-rose-400" />
              Market Holidays ({holidays.length})
            </span>
            <div className="flex items-center gap-1.5">
              <DatePicker
                label="New market holiday"
                value={newHoliday}
                onChange={setNewHoliday}
                className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-white"
              />
              <button
                type="button"
                onClick={handleAddHoliday}
                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] font-semibold text-slate-200 hover:bg-slate-700"
              >
                <Plus className="h-3 w-3" />
                Add
              </button>
            </div>
          </div>
          <div className="terminal-scroll flex max-h-28 flex-wrap gap-1.5 overflow-y-auto">
            {holidays.map((d) => (
              <span
                key={d}
                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-[11px] text-slate-300"
              >
                {formatDay(d)}
                <button
                  type="button"
                  onClick={() => setHolidays((prev) => prev.filter((x) => x !== d))}
                  className="text-slate-500 hover:text-rose-400"
                  aria-label={`Remove holiday ${d}`}
                >
                  <X className="h-2.5 w-2.5" />
                </button>
              </span>
            ))}
          </div>
        </div>

        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
          <h2 className="mb-2 font-semibold text-slate-200">Trading limits for Dhan orders</h2>
          <RiskLimitsForm />
        </div>

        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
          <AutomaticRealChoice />
        </div>

        {/* Daily Auto-Download */}
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="flex cursor-pointer items-center gap-2 font-semibold text-slate-200">
              <input
                type="checkbox"
                checked={autoIngestEnabled}
                onChange={(e) => setAutoIngestEnabled(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-600 accent-teal-500"
              />
              <Download className="h-3.5 w-3.5 text-blue-400" />
              <span>Auto-download daily 1m data after market close</span>
            </label>
            <div className="flex items-center gap-2">
              <span className="text-[11px] text-slate-400">Run at (IST):</span>
              <input
                type="time"
                value={autoIngestTimeIst}
                onChange={(e) => setAutoIngestTimeIst(e.target.value)}
                className="rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
              />
              <button
                type="button"
                disabled={runningIngest}
                onClick={() => void handleRunAutoIngest()}
                className="rounded border border-blue-500/40 bg-blue-600/20 px-2.5 py-1 text-[11px] font-semibold text-blue-200 hover:bg-blue-600/35 disabled:opacity-40"
              >
                {runningIngest ? "Downloading…" : "Run Today Now"}
              </button>
            </div>
          </div>
          {statusMeta?.last_auto_ingest_status && (
            <div className="mt-2 text-[11px] text-slate-400">
              Last run ({statusMeta.last_auto_ingest_date ?? "—"}):{" "}
              <span className="text-slate-200">{statusMeta.last_auto_ingest_status}</span>
            </div>
          )}
        </div>
      </div>

      <div className="mt-4 flex items-center justify-end gap-2 border-t border-slate-800 pt-3">
        <button
          type="button"
          onClick={handleClose}
          className="rounded border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-slate-800"
        >
          Close
        </button>
        <button
          type="button"
          disabled={saving || !loaded}
          title={loaded ? undefined : "The present settings could not be loaded. Close this and open it again."}
          onClick={() => void handleSave()}
          className="rounded border border-teal-500/50 bg-teal-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-teal-500 disabled:opacity-40"
        >
          {saving ? "Saving…" : "Save Schedule"}
        </button>
      </div>
    </dialog>
  );
}

