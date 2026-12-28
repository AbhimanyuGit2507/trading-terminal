"use client";

import { ChevronDown, Search, Star } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { StockRow } from "@/lib/api/types";
import { formatPrice, formatShortExpiry } from "@/lib/format";
import { findStocks, isIndex } from "@/lib/stocks";
import { useStocksStore } from "@/stores/stocksStore";

const WIDTH = 320; // w-80
const SHOWN = 60; // more than anyone scrolls; typing two letters is quicker

/** A button that opens a searchable list of the stocks with options. */
export function StockPicker({
  symbol,
  onPick,
  className = "px-2 py-1",
}: {
  /** What is on screen now. An index leaves the button saying "Stocks". */
  symbol: string;
  onPick: (symbol: string) => void;
  className?: string;
}) {
  const { data, problem, starred, recent, load, used, toggleStar } = useStocksStore();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [at, setAt] = useState(0);
  const [shift, setShift] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const id = useId();
  const chosen = !isIndex(symbol);

  useEffect(() => {
    if (!open) return;
    void load();
    const outside = (e: MouseEvent) => {
      if (!box.current?.contains(e.target as Node | null)) setOpen(false);
    };
    window.addEventListener("mousedown", outside);
    return () => window.removeEventListener("mousedown", outside);
  }, [open, load]);

  const all = data?.stocks ?? [];
  let rows: StockRow[];
  if (typed.trim()) rows = findStocks(all, typed);
  else {
    const first = [...new Set([...starred, ...recent])];
    const known = new Map(all.map((s) => [s.symbol, s]));
    rows = [...first.flatMap((s) => known.get(s) ?? []), ...all.filter((s) => !first.includes(s.symbol))];
  }
  rows = rows.slice(0, SHOWN);

  const close = () => {
    setOpen(false);
    setTyped("");
    setAt(0);
  };
  const show = () => {
    // Worked out before it opens: a list that sticks out for a moment moves the whole page on a phone.
    const wide = document.documentElement.clientWidth;
    const left = box.current?.getBoundingClientRect().left ?? 0;
    setShift(Math.min(0, wide - 8 - Math.min(WIDTH, wide - 16) - left));
    setOpen(true);
  };
  const pick = (row: StockRow | undefined) => {
    if (!row) return;
    close();
    used(row.symbol);
    if (row.symbol !== symbol) onPick(row.symbol);
    button.current?.focus();
  };
  const move = (to: number) => {
    const next = Math.max(0, Math.min(rows.length - 1, to));
    setAt(next);
    const item = list.current?.children[next] as HTMLElement | undefined;
    if (item && list.current) {
      // scrollIntoView would also move the page on a phone.
      const top = item.offsetTop - list.current.offsetTop;
      if (top < list.current.scrollTop) list.current.scrollTo({ top });
      else if (top + item.offsetHeight > list.current.scrollTop + list.current.clientHeight)
        list.current.scrollTo({ top: top + item.offsetHeight - list.current.clientHeight });
    }
  };

  return (
    <div ref={box} className="relative">
      <button
        ref={button}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        title="Choose a stock"
        onClick={() => (open ? close() : show())}
        className={`inline-flex items-center gap-1 rounded-md text-[11px] font-semibold transition-colors ${className} ${
          chosen ? "bg-blue-600 text-white shadow-sm" : "text-slate-400 hover:bg-slate-800 hover:text-slate-200"
        }`}
      >
        {chosen ? symbol : "Stocks"}
        <ChevronDown className="h-3 w-3 opacity-80" />
      </button>
      {open && (
        <div
          style={{ left: shift }}
          className="absolute top-full z-50 mt-1 w-80 max-w-[calc(100vw-16px)] rounded-lg border border-slate-700 bg-[#111827] shadow-2xl"
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              close();
              button.current?.focus();
            }
          }}
        >
          <label className="flex items-center gap-2 border-b border-slate-800 px-3 py-2">
            <Search className="h-3.5 w-3.5 shrink-0 text-slate-400" />
            <input
              autoFocus
              role="combobox"
              aria-expanded
              aria-controls={`${id}-list`}
              aria-activedescendant={rows[at] ? `${id}-${rows[at].symbol}` : undefined}
              aria-label="Search stocks by name or symbol"
              placeholder="Name or symbol, like Reliance"
              value={typed}
              onChange={(e) => {
                setTyped(e.target.value);
                setAt(0);
                list.current?.scrollTo({ top: 0 });
              }}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                  e.preventDefault();
                  move(at + (e.key === "ArrowDown" ? 1 : -1));
                } else if (e.key === "Enter") {
                  e.preventDefault();
                  pick(rows[at]);
                }
              }}
              className="w-full bg-transparent text-base text-white placeholder:text-slate-500 focus:outline-none sm:text-xs"
            />
          </label>
          <ul ref={list} id={`${id}-list`} role="listbox" aria-label="Stocks" className="terminal-scroll max-h-72 overflow-auto p-1">
            {rows.map((row, i) => {
              const change = row.day?.change_pct;
              return (
                <li
                  key={row.symbol}
                  id={`${id}-${row.symbol}`}
                  role="option"
                  aria-selected={row.symbol === symbol}
                  className={`flex items-center rounded ${i === at ? "bg-slate-800" : ""}`}
                  onMouseMove={() => i !== at && setAt(i)}
                >
                  <button type="button" tabIndex={-1} onClick={() => pick(row)} className="flex min-h-10 min-w-0 flex-1 items-center gap-2 px-2 text-left">
                    <span className="min-w-0 flex-1">
                      <span className={`block text-xs font-bold ${row.symbol === symbol ? "text-blue-300" : "text-slate-100"}`}>
                        {row.symbol}
                        {row.banned && <span className="ml-1.5 rounded bg-rose-600 px-1 py-px text-[11px] font-bold text-white">BAN</span>}
                      </span>
                      <span className="block truncate text-[11px] text-slate-400">{row.name}</span>
                    </span>
                    {row.day && (
                      <span className="text-right font-mono text-[11px] tabular-nums text-slate-200">
                        {formatPrice(row.day.spot, 2)}
                        {change != null && (
                          <span className={`block ${change >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                            {change >= 0 ? "+" : ""}
                            {change.toFixed(2)}%
                          </span>
                        )}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    tabIndex={-1}
                    aria-label={`${starred.includes(row.symbol) ? "Remove the star from" : "Star"} ${row.symbol}`}
                    onClick={() => toggleStar(row.symbol)}
                    className="flex h-10 w-9 shrink-0 items-center justify-center text-slate-500 hover:text-amber-300"
                  >
                    <Star className={`h-3.5 w-3.5 ${starred.includes(row.symbol) ? "fill-amber-300 text-amber-300" : ""}`} />
                  </button>
                </li>
              );
            })}
          </ul>
          <p className="border-t border-slate-800 px-3 py-1.5 text-[11px] text-slate-400">
            {!data
              ? (problem ?? "Loading the stocks…")
              : rows.length === 0
                ? "No stock with options has that name."
                : data.trade_date
                  ? `Closing prices of ${formatShortExpiry(data.trade_date)}. The live price shows once you pick one.`
                  : `${all.length} stocks with options.`}
          </p>
        </div>
      )}
    </div>
  );
}
