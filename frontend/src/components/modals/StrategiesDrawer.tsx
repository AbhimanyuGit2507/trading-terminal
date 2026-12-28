"use client";

import { useEffect, useRef, useState } from "react";
import { Trash2, X } from "lucide-react";
import { deleteStrategy, listStrategies } from "@/lib/api/client";
import type { StrategyResponse } from "@/lib/api/types";
import { formatIstDateTime, formatSignedInr } from "@/lib/format";
import { dropWarning, holdsDhanWork } from "@/lib/orders/book";
import { useMarketStore } from "@/stores/marketStore";
import { goTo } from "@/lib/navigation";
import { useStrategyStore } from "@/stores/strategyStore";
import { useUiStore } from "@/stores/uiStore";

export function StrategiesDrawer() {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const activeDrawer = useUiStore((s) => s.activeDrawer);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const openSavedStrategy = useStrategyStore((s) => s.openSavedStrategy);

  const [items, setItems] = useState<StrategyResponse[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isOpen = activeDrawer === "strategies";

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (isOpen) {
      if (!dialog.open) dialog.showModal();
      setLoading(true);
      setError(null);
      listStrategies()
        .then(setItems)
        .catch((err) => setError(err instanceof Error ? err.message : "Failed to load"))
        .finally(() => setLoading(false));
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

  const handleLoad = async (strat: StrategyResponse) => {
    try {
      setError(null);
      const { legs, strategyId } = useStrategyStore.getState();
      const warning = strat.id !== strategyId && !holdsDhanWork(legs) ? dropWarning(legs) : null;
      if (warning && !window.confirm(warning)) return;
      if (!(await openSavedStrategy(strat.id))) {
        setError(useStrategyStore.getState().lastExecutionNotice ?? "It could not be opened.");
        return;
      }
      handleClose();
      const page = useUiStore.getState().navMode;
      if (page !== "builder" && page !== "simulator") await goTo("builder"); // where its legs are shown
    } catch (err) {
      setError(err instanceof Error ? err.message : "It could not be opened.");
    }
  };

  const handleDelete = async (id: string) => {
    const strat = items.find((item) => item.id === id);
    if (strat && holdsDhanWork(strat.legs)) {
      setError(`"${strat.name}" holds a position at Dhan. Exit it before deleting.`);
      return;
    }
    if (
      typeof window !== "undefined" &&
      !window.confirm("Delete this saved strategy permanently?")
    ) {
      return;
    }
    try {
      await deleteStrategy(id);
      setItems((prev) => prev.filter((item) => item.id !== id));
    } catch (err) {
      setError(`"${strat?.name ?? "It"}" was not deleted: ${err instanceof Error ? err.message : "no answer from the server"}`);
    }
  };

  return (
    <dialog
      ref={dialogRef}
      closedby="any"
      aria-labelledby="saved-strategies-title"
      onClose={() => {
        if (dialogRef.current) dialogRef.current.returnValue = "";
        if (activeDrawer === "strategies") setActiveDrawer(null);
      }}
      className="m-auto w-full max-w-2xl rounded-xl border border-slate-200 bg-white p-5 text-slate-900 shadow-2xl dark:border-slate-700 dark:bg-[#111827] dark:text-slate-100"
    >
      <div className="flex items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-800">
        <h1 id="saved-strategies-title" className="text-base font-semibold text-slate-900 dark:text-white">
          Saved Strategies
        </h1>
        <button
          type="button"
          autoFocus
          aria-label="Close saved strategies"
          onClick={handleClose}
          className="rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-white"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="terminal-scroll mt-3 max-h-[420px] space-y-2 overflow-auto">
        {loading && (
          <p className="py-6 text-center text-xs text-slate-500 dark:text-slate-400">
            Loading strategies…
          </p>
        )}
        {error && <p className="py-4 text-center text-xs text-red-600 dark:text-rose-400">{error}</p>}
        {!loading && !error && items.length === 0 && (
          <p className="py-8 text-center text-xs text-slate-500 dark:text-slate-400">
            No saved strategies yet. Build one in the Builder, give it a name and press Save.
          </p>
        )}

        {items.map((strat) => (
          <div
            key={strat.id}
            className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 text-xs dark:border-slate-800 dark:bg-[#0d1422]"
          >
            <div>
              <div className="flex items-center gap-2">
                <span className="font-semibold text-slate-900 dark:text-slate-100">
                  {strat.name}
                </span>
                <span className="rounded bg-blue-100 px-1.5 py-0.5 text-[11px] font-semibold text-blue-700 dark:bg-blue-600/20 dark:text-blue-300">
                  {strat.symbol}
                </span>
                <span className="text-[11px] text-slate-500 dark:text-slate-400">
                  {strat.legs.length} open leg(s)
                </span>
              </div>
              <div className="mt-1 flex items-center gap-3 text-[11px] text-slate-500 tabular-nums dark:text-slate-400">
                <span>Updated: {formatIstDateTime(strat.updated_at)}</span>
                <span>
                  Realized:{" "}
                  <strong
                    className={
                      Number(strat.realized_pnl) >= 0
                        ? "text-[#16A34A] dark:text-emerald-400"
                        : "text-[#DC2626] dark:text-rose-400"
                    }
                  >
                    {formatSignedInr(Number(strat.realized_pnl), 0)}
                  </strong>
                </span>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void handleLoad(strat)}
                className="rounded-md bg-blue-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-blue-500"
              >
                Load
              </button>
              <button
                type="button"
                aria-label={`Delete ${strat.name}`}
                onClick={() => void handleDelete(strat.id)}
                className="rounded-md border border-slate-300 p-1.5 text-slate-500 hover:border-red-300 hover:bg-red-50 hover:text-red-600 dark:border-slate-700 dark:text-slate-400 dark:hover:bg-rose-600/20 dark:hover:text-rose-400"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        ))}
      </div>
    </dialog>
  );
}
