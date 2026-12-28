"use client";

import { ArrowDown, ArrowUp, Pencil, Plus, RefreshCw, Save, Trash2, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { BUTTON, FIELD, NumberBox, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { Window } from "@/components/ui/Window";
import { getSavedScreeners, getScreener, saveIntradayStocks, saveScreeners } from "@/lib/api/client";
import type { SavedScreener, Screener, ScreenerField, ScreenerRow } from "@/lib/api/types";
import { formatShortExpiry } from "@/lib/format";
import {
  FIELDS,
  MOST_STOCKS,
  READY_SCREENERS,
  blankScreener,
  buildUpLabel,
  columnsOf,
  isReady,
  rangeText,
  sameFilters,
  screen,
} from "@/lib/screener";
import { BUILD_UPS, type BuildUp } from "@/lib/stocks";
import { useIntradayStore } from "@/stores/intradayStore";

const REFRESH_MS = 6000;
const CHIP = "inline-flex min-h-9 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium";

/** A filter's button with its settings below it. */
function Filter({ label, value, on, onRemove, children }: {
  label: string;
  value?: string;
  on: boolean;
  onRemove?: () => void;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [shift, setShift] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => !box.current?.contains(e.target as Node | null) && setOpen(false);
    window.addEventListener("mousedown", outside);
    return () => window.removeEventListener("mousedown", outside);
  }, [open]);
  return (
    <div
      ref={box}
      className="relative"
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !open) return;
        e.preventDefault(); // only this list, not the whole window
        e.stopPropagation();
        setOpen(false);
      }}
    >
      <span className={`${CHIP} ${on ? "border-blue-500 bg-blue-950/60 text-blue-100" : "border-slate-700 bg-slate-900 text-slate-300"}`}>
        <button
          type="button"
          aria-expanded={open}
          onClick={() => {
            const left = box.current?.getBoundingClientRect().left ?? 0;
            setShift(Math.min(0, document.documentElement.clientWidth - 272 - left));
            setOpen((v) => !v);
          }}
          className="min-h-9"
        >
          {label}
          {value ? <b className="ml-1">{value}</b> : null}
        </button>
        {onRemove && (
          <button type="button" aria-label={`Remove the filter ${label}`} onClick={onRemove} className="text-slate-400 hover:text-white">
            <X className="h-3.5 w-3.5" />
          </button>
        )}
      </span>
      {open && (
        <div style={{ left: shift }} className="terminal-scroll absolute top-full z-20 mt-1 max-h-72 w-64 overflow-auto rounded-lg border border-slate-700 bg-slate-900 p-3 shadow-2xl">
          {children}
        </div>
      )}
    </div>
  );
}

function Ticks<T extends string>({ all, on, name, onChange }: { all: readonly T[]; on: readonly T[]; name?: (v: T) => string; onChange: (on: T[]) => void }) {
  return (
    <ul>
      {all.map((v) => (
        <li key={v}>
          <label className="flex min-h-8 cursor-pointer items-center gap-2 text-xs text-slate-200">
            <input type="checkbox" className="h-4 w-4 accent-blue-500" checked={on.includes(v)} onChange={(e) => onChange(e.target.checked ? [...on, v] : on.filter((x) => x !== v))} />
            {name ? name(v) : v}
          </label>
        </li>
      ))}
    </ul>
  );
}

function Cell({ row, field }: { row: ScreenerRow; field: ScreenerField }) {
  const value = row[field];
  const { show, colored } = FIELDS[field];
  const tone = value === null ? "text-slate-500" : !colored || value === 0 ? "text-slate-200" : value > 0 ? "text-emerald-400" : "text-rose-400";
  return <td className={`whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums ${tone}`}>{value === null ? "--" : show(value)}</td>;
}

/** Find stocks by filters, keep the filters under a name, and tick the stocks for the Intraday list. */
export function ScreenerWindow({ chosen, onClose, onChosen }: { chosen: string[]; onClose: () => void; onChosen: (symbols: string[]) => void }) {
  const saved = useIntradayStore((s) => s.saved);
  const [table, setTable] = useState<Screener | null>(null);
  const [mine, setMine] = useState<SavedScreener[] | null>(null);
  const [now, setNow] = useState<SavedScreener>(READY_SCREENERS[0]!);
  const [ticked, setTicked] = useState<string[]>(chosen);
  const [typed, setTyped] = useState("");
  const [naming, setNaming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const refresh = async () => {
    setAsking(true);
    try {
      setTable(await getScreener());
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setAsking(false);
    }
  };
  useEffect(() => {
    void refresh();
    const timer = setInterval(() => !document.hidden && void refresh(), REFRESH_MS);
    getSavedScreeners().then(
      (s) => setMine(s.screeners as SavedScreener[]),
      (err) => setProblem(`Your saved screeners could not be loaded: ${errorText(err)}`)
    );
    return () => clearInterval(timer);
  }, []);

  const rows = useMemo(() => table?.rows ?? [], [table]);
  const sectors = useMemo(() => [...new Set(rows.map((r) => r.sector).filter(Boolean))].sort(), [rows]);
  const indices = useMemo(() => [...new Set(rows.flatMap((r) => r.indices))].sort(), [rows]);
  const found = useMemo(() => {
    const text = typed.trim().toLowerCase();
    return text ? rows.filter((r) => `${r.symbol} ${r.name}`.toLowerCase().includes(text)) : screen(rows, now);
  }, [rows, now, typed]);
  const columns = columnsOf(now);
  const kept = mine?.find((s) => s.id === now.id);
  const base = kept ?? READY_SCREENERS.find((s) => s.id === now.id);
  const changed = !base || !sameFilters(base, now);
  const allTicked = found.length > 0 && found.every((r) => ticked.includes(r.symbol));
  const missing = found.filter((r) => !ticked.includes(r.symbol));

  const change = (part: Partial<SavedScreener>) => {
    setTyped("");
    setNow((s) => ({ ...s, ...part }));
  };
  const condition = (field: ScreenerField) => now.conditions.find((c) => c.field === field);
  const setRange = (field: ScreenerField, min: number | null, max: number | null) =>
    change({
      conditions: condition(field)
        ? now.conditions.map((c) => (c.field === field ? { field, min, max } : c))
        : [...now.conditions, { field, min, max }],
    });

  const store = async (next: SavedScreener[], then: SavedScreener) => {
    setBusy(true);
    setProblem(null);
    try {
      setMine((await saveScreeners(next)).screeners as SavedScreener[]);
      setNow(then);
      setNaming(null);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const save = (name: string) => {
    const others = (mine ?? []).filter((s) => s.id !== now.id);
    // A ready-made one stays as it is: changes to it are saved as a new screener.
    const next = { ...now, id: kept ? now.id : crypto.randomUUID(), name: name.trim() };
    void store([...others, next], next);
  };
  const done = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const { symbols } = await saveIntradayStocks(ticked);
      saved({ stocks: symbols });
      onChosen(symbols);
    } catch (err) {
      setProblem(errorText(err));
      setBusy(false);
    }
  };

  const range = (field: ScreenerField, removable: boolean) => {
    const c = condition(field);
    const on = c?.min != null || c?.max != null;
    const { label, hint } = FIELDS[field];
    return (
      <Filter
        key={field}
        label={label}
        value={on ? rangeText(field, c?.min, c?.max) : undefined}
        on={on}
        onRemove={on || removable ? () => change({ conditions: now.conditions.filter((x) => x.field !== field) }) : undefined}
      >
        <div className="flex gap-2">
          {(["min", "max"] as const).map((end) => (
            <label key={end} className="text-[11px] text-slate-400">
              {end === "min" ? "From" : "Up to"}
              <NumberBox
                step="any"
                placeholder="Any"
                value={c?.[end]}
                onChange={(v) => setRange(field, end === "min" ? v : (c?.min ?? null), end === "max" ? v : (c?.max ?? null))}
                className={`${FIELD} mt-1 block w-28 py-2`}
              />
            </label>
          ))}
        </div>
        {hint && <p className="mt-1 text-[11px] text-slate-400">In {hint}</p>}
      </Filter>
    );
  };
  const fixed: ScreenerField[] = ["market_cap", "price"];
  const extra = now.conditions.map((c) => c.field).filter((f) => !fixed.includes(f));
  const more = (Object.keys(FIELDS) as ScreenerField[]).filter((f) => !fixed.includes(f) && !extra.includes(f));
  const filtered = now.indices.length + now.sectors.length + now.build_ups.length + now.conditions.length > 0;
  const list = (on: string[]) => (on.length === 0 ? undefined : on.length === 1 ? on[0] : String(on.length));

  return (
    <Window title="Stock screener" onClose={onClose} wide>
      <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 px-4 py-2.5">
        {naming !== null ? (
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (naming.trim()) save(naming);
            }}
          >
            <input autoFocus aria-label="Name of the screener" maxLength={60} value={naming} onChange={(e) => setNaming(e.target.value)} className={`${FIELD} w-52 py-2 text-sm`} />
            <button type="submit" disabled={busy || !naming.trim() || mine === null} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
              Save
            </button>
            <button type="button" className={QUIET_BUTTON} onClick={() => setNaming(null)}>
              Cancel
            </button>
          </form>
        ) : (
          <>
            <select
              aria-label="Screener"
              className={`${FIELD} max-w-60 py-2 text-sm font-bold`}
              value={now.id}
              onChange={(e) => {
                const next = [...READY_SCREENERS, ...(mine ?? [])].find((s) => s.id === e.target.value);
                setTyped("");
                setNow(next ?? blankScreener("new"));
              }}
            >
              <optgroup label="Ready to use">
                {READY_SCREENERS.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </optgroup>
              {(mine ?? []).length > 0 && (
                <optgroup label="My screeners">
                  {(mine ?? []).map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </optgroup>
              )}
              <option value="new">New screener</option>
            </select>
            {kept && (
              <button type="button" aria-label="Rename this screener" className={QUIET_BUTTON} disabled={busy} onClick={() => setNaming(now.name)}>
                <Pencil className="h-3.5 w-3.5" />
              </button>
            )}
            <button
              type="button"
              className={QUIET_BUTTON}
              disabled={busy || mine === null || !changed}
              onClick={() => (kept ? save(now.name) : setNaming(isReady(now.id) || now.id === "new" ? "" : now.name))}
            >
              <Save className="h-3.5 w-3.5" /> {kept ? "Save changes" : "Save as…"}
            </button>
            {kept && (
              <button
                type="button"
                aria-label="Delete this screener"
                className={QUIET_BUTTON}
                disabled={busy}
                onClick={() => window.confirm(`Delete the screener "${kept.name}"?`) && void store((mine ?? []).filter((s) => s.id !== kept.id), READY_SCREENERS[0]!)}
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            )}
          </>
        )}
        <input
          type="search"
          aria-label="Find a stock by name"
          placeholder="Find a stock"
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          className={`${FIELD} ml-auto w-36 py-2`}
        />
        <button type="button" aria-label="Refresh" disabled={asking} className={QUIET_BUTTON} onClick={() => void refresh()}>
          <RefreshCw className={`h-3.5 w-3.5 ${asking && !table ? "animate-spin" : ""}`} />
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2 px-4 py-2.5" role="group" aria-label="Filters">
        <Filter label="Index" value={list(now.indices)} on={now.indices.length > 0} onRemove={now.indices.length ? () => change({ indices: [] }) : undefined}>
          <Ticks all={indices} on={now.indices} onChange={(v) => change({ indices: v })} />
        </Filter>
        <Filter label="Sector" value={list(now.sectors)} on={now.sectors.length > 0} onRemove={now.sectors.length ? () => change({ sectors: [] }) : undefined}>
          <Ticks all={sectors} on={now.sectors} onChange={(v) => change({ sectors: v })} />
        </Filter>
        {fixed.map((f) => range(f, false))}
        {extra.map((f) => range(f, true))}
        {now.build_ups.length > 0 && (
          <Filter label="Build-up" value={now.build_ups.length === 1 ? buildUpLabel(now.build_ups[0]!) : String(now.build_ups.length)} on onRemove={() => change({ build_ups: [] })}>
            <Ticks all={Object.keys(BUILD_UPS) as BuildUp[]} on={now.build_ups} name={buildUpLabel} onChange={(v) => change({ build_ups: v })} />
          </Filter>
        )}
        <label className={`${CHIP} relative cursor-pointer border-dashed border-slate-600 text-slate-200 hover:bg-slate-800`}>
          <Plus className="h-3.5 w-3.5" /> Add filter
          <select
            aria-label="Add a filter"
            value=""
            onChange={(e) =>
              e.target.value === "build_up"
                ? change({ build_ups: ["LONG_BUILDUP"] })
                : change({ conditions: [...now.conditions, { field: e.target.value as ScreenerField, min: null, max: null }] })
            }
            className="absolute inset-0 cursor-pointer opacity-0"
          >
            <option value="" disabled>
              Add filter
            </option>
            {more.map((f) => (
              <option key={f} value={f}>
                {FIELDS[f].label}
              </option>
            ))}
            {now.build_ups.length === 0 && <option value="build_up">Build-up</option>}
          </select>
        </label>
        {filtered && (
          <button type="button" className={QUIET_BUTTON} onClick={() => change({ indices: [], sectors: [], build_ups: [], conditions: [] })}>
            Clear filters
          </button>
        )}
      </div>

      <div className="terminal-scroll min-h-48 flex-1 overflow-auto border-t border-slate-800">
        <table className="w-full text-xs">
          <thead className="sticky top-0 z-10 bg-slate-900 text-[11px] text-slate-400">
            <tr>
              <th className="w-10 px-3 py-2 text-left">
                <input
                  type="checkbox"
                  aria-label="Tick all stocks in this list"
                  className="h-4 w-4 align-middle accent-blue-500"
                  checked={allTicked}
                  disabled={found.length === 0 || (!allTicked && ticked.length + missing.length > MOST_STOCKS)}
                  title={!allTicked && ticked.length + missing.length > MOST_STOCKS ? `At most ${MOST_STOCKS} stocks fit in the Intraday list` : undefined}
                  onChange={() => {
                    const here = new Set(found.map((r) => r.symbol));
                    setTicked(allTicked ? ticked.filter((s) => !here.has(s)) : [...ticked, ...missing.map((r) => r.symbol)]);
                  }}
                />
              </th>
              <th className="px-2 py-2 text-left font-semibold">Name</th>
              {columns.map((f) => (
                <th key={f} className="px-3 py-2 text-right font-semibold" aria-sort={now.sort === f ? (now.descending ? "descending" : "ascending") : undefined}>
                  <button
                    type="button"
                    className={`inline-flex items-center gap-1 whitespace-nowrap hover:text-white ${now.sort === f ? "text-white" : ""}`}
                    onClick={() => change({ sort: f, descending: now.sort === f ? !now.descending : true })}
                  >
                    {FIELDS[f].label}
                    {now.sort === f && (now.descending ? <ArrowDown className="h-3 w-3" /> : <ArrowUp className="h-3 w-3" />)}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {found.map((r) => {
              const on = ticked.includes(r.symbol);
              return (
                <tr
                  key={r.symbol}
                  className={`cursor-pointer ${on ? "bg-blue-950/40" : "hover:bg-slate-800/50"}`}
                  onClick={() => (on || ticked.length < MOST_STOCKS) && setTicked(on ? ticked.filter((s) => s !== r.symbol) : [...ticked, r.symbol])}
                >
                  <td className="px-3 py-2">
                    <input
                      type="checkbox"
                      aria-label={r.symbol}
                      className="h-4 w-4 align-middle accent-blue-500"
                      checked={on}
                      disabled={!on && ticked.length >= MOST_STOCKS}
                      onClick={(e) => e.stopPropagation()}
                      onChange={() => setTicked(on ? ticked.filter((s) => s !== r.symbol) : [...ticked, r.symbol])}
                    />
                  </td>
                  <td className="px-2 py-2">
                    <span className="font-bold text-slate-100">{r.symbol}</span>
                    {r.banned && <span className="ml-1.5 rounded bg-rose-600 px-1 py-px text-[11px] font-bold text-white">BAN</span>}
                    <span className="block max-w-44 truncate text-[11px] text-slate-400">{r.name}</span>
                  </td>
                  {columns.map((f) => (
                    <Cell key={f} row={r} field={f} />
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
        {table && found.length === 0 && (
          <p className="p-4 text-xs text-slate-300">
            {table.problem && !typed ? "Without prices from Dhan nothing can be found by price or change." : "No stock fits."}
          </p>
        )}
        {!table && !problem && <p className="p-4 text-xs text-slate-300">Loading the stocks…</p>}
      </div>

      <div className="border-t border-slate-800 px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" disabled={busy || (ticked.length === 0 && chosen.length === 0)} onClick={() => void done()} className={`${BUTTON} min-h-10 bg-blue-600 hover:bg-blue-500`}>
            {ticked.length === 0 ? (chosen.length === 0 ? "Tick the stocks you want" : "Take all stocks off Intraday") : `Show ${ticked.length} stock${ticked.length === 1 ? "" : "s"} on Intraday`}
          </button>
          {ticked.length > 0 && (
            <button type="button" className={QUIET_BUTTON} onClick={() => setTicked([])}>
              Untick all
            </button>
          )}
          <span className="ml-auto text-[11px] text-slate-400">{table ? `${found.length} of ${rows.length} stocks with options` : ""}</span>
        </div>
        {table && (
          <p className="mt-1 text-[11px] text-slate-400">
            {table.problem ? <span className="text-amber-300">No prices: {table.problem} </span> : table.traded_on ? `Prices of ${formatShortExpiry(table.traded_on)}. ` : "The market is closed: last prices, no change or volume. "}
            Market cap and P/E use NSE&apos;s share counts and earnings of {formatShortExpiry(table.facts_date)}.
          </p>
        )}
        <Problem text={problem} />
      </div>
    </Window>
  );
}
