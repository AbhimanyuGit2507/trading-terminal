"use client";

import { ArrowDown, ArrowUp, Star } from "lucide-react";
import { Fragment, useEffect, useMemo, useState } from "react";
import { BASE, CATEGORY, Chart, GRID, INK, POSITIVE } from "@/components/automation/charts";
import { BUTTON, CARD, FIELD, Fact, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { getStockHistory } from "@/lib/api/client";
import type { StockDay, StockRow } from "@/lib/api/types";
import { formatCompactOi, formatPrice, formatShortExpiry, getIstDateStr } from "@/lib/format";
import { goTo } from "@/lib/navigation";
import { NO_PRICE } from "@/lib/prices";
import { BUILD_UPS, type BuildUp, type StockColumn, expectedMovePct, findStocks, sortStocks } from "@/lib/stocks";
import { switchIndex } from "@/lib/switchIndex";
import { useStocksStore } from "@/stores/stocksStore";
import type { NavMode } from "@/stores/uiStore";

const COLUMNS: Array<{ key: StockColumn; label: string; hint: string }> = [
  { key: "price", label: "Price", hint: "The share's closing price" },
  { key: "change", label: "Change", hint: "From the close of the day before" },
  { key: "build_up", label: "Build-up", hint: "Price and open contracts of the futures read together: who is acting" },
  { key: "oi_change", label: "Futures OI", hint: "Change in open futures contracts on the day" },
  { key: "iv", label: "IV", hint: "Movement the options at the money expect, in per cent a year" },
  { key: "iv_rank", label: "IV rank", hint: "Where that IV stands between its lowest (0) and highest (100) of the stored year" },
  { key: "straddle", label: "Expected move", hint: "Call and put at the money together, as a share of the price: the move expected until expiry" },
  { key: "pcr", label: "PCR", hint: "Open puts for each open call" },
  { key: "lots", label: "Option lots", hint: "Option lots traded on the day. More lots means easier fills" },
  { key: "limit", label: "Limit used", hint: "Open contracts as a share of the exchange's limit. At 95% the stock is banned" },
];
const NUMBER = "px-2 py-2 text-right font-mono tabular-nums";
const signed = (v: number | null | undefined) => (v == null ? NO_PRICE : `${v > 0 ? "+" : ""}${v.toFixed(2)}%`);
const colour = (v: number | null | undefined) => (!v ? "text-slate-300" : v > 0 ? "text-emerald-400" : "text-rose-400");
const show = (v: number | null | undefined, digits: number, unit = "") => (v == null ? NO_PRICE : `${formatPrice(v, digits)}${unit}`);

async function open(symbol: string, page: NavMode): Promise<void> {
  useStocksStore.getState().used(symbol);
  await goTo(page); // first, because leaving the simulator loads a chain of its own
  await switchIndex(symbol);
}

function Line({ label, days, value, unit }: { label: string; days: StockDay[]; value: (d: StockDay) => number | null; unit: string }) {
  const option = useMemo(
    () => ({
      ...BASE,
      xAxis: { ...CATEGORY, boundaryGap: false, data: days.map((d) => d.trade_date) },
      yAxis: { type: "value" as const, scale: true, axisLabel: { color: INK, fontSize: 11 }, splitLine: { lineStyle: { color: GRID } } },
      series: [
        {
          name: label,
          type: "line" as const,
          showSymbol: days.length < 3,
          connectNulls: false,
          lineStyle: { color: POSITIVE, width: 2 },
          itemStyle: { color: POSITIVE },
          tooltip: { valueFormatter: (v: unknown) => (v == null ? NO_PRICE : `${Number(v).toFixed(2)}${unit}`) },
          data: days.map(value),
        },
      ],
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [days, label, unit]
  );
  return (
    <figure className="min-w-0 flex-1 basis-72">
      <figcaption className="text-[11px] font-semibold text-slate-300">{label}</figcaption>
      <Chart label={`${label}, day by day`} option={option} />
    </figure>
  );
}

const spotOf = (d: StockDay) => d.spot;
const ivOf = (d: StockDay) => d.atm_iv;

function Details({ row }: { row: StockRow }) {
  const [days, setDays] = useState<StockDay[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    getStockHistory(row.symbol)
      .then((h) => !gone && setDays(h.days))
      .catch((err) => !gone && setProblem(errorText(err)));
    return () => {
      gone = true;
    };
  }, [row.symbol]);
  const day = row.day;
  return (
    <div className="sticky left-0 w-[calc(100vw-40px)] max-w-[1660px] space-y-3 p-3 lg:w-[calc(100vw-64px)]">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={`${BUTTON} bg-blue-600 hover:bg-blue-500`} onClick={() => void open(row.symbol, "option_chain")}>
          Option chain
        </button>
        <button type="button" className={QUIET_BUTTON} onClick={() => void open(row.symbol, "builder")}>
          Build a strategy
        </button>
        <button type="button" className={QUIET_BUTTON} onClick={() => void open(row.symbol, "intraday")}>
          Intraday trade
        </button>
        <span className="text-xs text-slate-400">
          {row.name}
          {row.industry && `, ${row.industry}`}
        </span>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Fact label="1 lot" value={`${row.lot_size.toLocaleString("en-IN")} shares`} note={day ? `worth about ₹${(row.lot_size * day.spot / 100_000).toFixed(1)} lakh` : undefined} />
        <Fact
          label="IV rank"
          value={row.iv_rank == null ? NO_PRICE : `${row.iv_rank.toFixed(0)} of 100`}
          note={row.iv_rank == null ? `needs 20 stored days, has ${row.iv_days}` : `higher than on ${row.iv_percentile?.toFixed(0)}% of ${row.iv_days} days`}
        />
        <Fact label="IV against real movement" value={`${show(day?.atm_iv, 1, "%")} / ${show(day?.volatility, 1, "%")}`} note="what options expect / what the share really does" />
        <Fact label="Open options" value={day ? `${formatCompactOi(day.call_oi)} calls, ${formatCompactOi(day.put_oi)} puts` : NO_PRICE} note={day?.build_up ? BUILD_UPS[day.build_up].meaning : undefined} />
      </div>
      <Problem text={problem} />
      {days && days.length > 1 && (
        <div className="flex flex-wrap gap-4">
          <Line label="Share price" unit="" days={days} value={spotOf} />
          <Line label="IV at the money" unit="%" days={days} value={ivOf} />
        </div>
      )}
    </div>
  );
}

export function StocksPanel() {
  const { data, problem, starred, load, fetchHistory, toggleStar } = useStocksStore();
  const [typed, setTyped] = useState("");
  const [industry, setIndustry] = useState("");
  const [buildUp, setBuildUp] = useState<"" | BuildUp>("");
  const [onlyStarred, setOnlyStarred] = useState(false);
  const [sort, setSort] = useState<{ by: StockColumn; down: boolean }>({ by: "lots", down: true });
  const [opened, setOpened] = useState<string | null>(null);
  const running = data?.sync.running ?? false;

  useEffect(() => {
    void load(true);
  }, [load]);
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => !document.hidden && void load(true), 5000);
    return () => clearInterval(timer);
  }, [running, load]);

  const industries = useMemo(() => [...new Set((data?.stocks ?? []).map((s) => s.industry).filter(Boolean))].sort(), [data]);
  const rows = useMemo(() => {
    const kept = (typed.trim() ? findStocks(data?.stocks ?? [], typed) : (data?.stocks ?? [])).filter(
      (s) =>
        (!industry || s.industry === industry) &&
        (!buildUp || s.day?.build_up === buildUp) &&
        (!onlyStarred || starred.includes(s.symbol))
    );
    return typed.trim() ? kept : sortStocks(kept, sort.by, sort.down);
  }, [data, typed, industry, buildUp, onlyStarred, starred, sort]);

  if (!data) return problem ? <Problem text={problem} /> : <p className="p-4 text-xs text-slate-400">Loading the stocks…</p>;
  const { sync } = data;
  const banned = data.ban_day && data.ban_day >= getIstDateStr() ? data.stocks.filter((s) => s.banned).map((s) => s.symbol) : [];

  const heading = (key: StockColumn, label: string, hint?: string) => (
    <th
      key={key}
      scope="col"
      aria-sort={sort.by === key && !typed.trim() ? (sort.down ? "descending" : "ascending") : undefined}
      className={key === "symbol" ? "sticky left-0 z-20 bg-[#111827] text-left" : "text-right"}
    >
      <button
        type="button"
        title={hint}
        onClick={() => {
          setTyped("");
          setSort((s) => ({ by: key, down: s.by === key ? !s.down : key !== "symbol" }));
        }}
        className="inline-flex items-center gap-1 whitespace-nowrap px-2 py-2 font-semibold hover:text-white"
      >
        {label}
        {sort.by === key && !typed.trim() && (sort.down ? <ArrowDown className="h-3 w-3" /> : <ArrowUp className="h-3 w-3" />)}
      </button>
    </th>
  );

  return (
    <div className="mx-auto max-w-[1720px] space-y-3">
      <section className={CARD}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-base font-bold text-slate-100">Stocks</h1>
            <p className="mt-0.5 text-xs text-slate-400">
              {data.stocks.length} stocks with options.{" "}
              {data.trade_date
                ? `Closing figures of ${formatShortExpiry(data.trade_date)}, from ${sync.nse_refuses ? "Dhan" : "NSE"}. New ones come every evening.`
                : sync.nse_refuses
                  ? "NSE does not answer this server, so the closing figures come from Dhan, after 4 PM on the next trading day."
                  : "The closing figures are not here yet."}
            </p>
          </div>
          <div className="sm:text-right">
            {running ? (
              <p className="text-xs text-slate-300">
                Fetching past days: {sync.done_days} of {sync.total_days}
              </p>
            ) : (
              data.stored_days < 200 && !sync.nse_refuses && (
                <button type="button" className={QUIET_BUTTON} onClick={() => void fetchHistory()}>
                  Get a year of history
                </button>
              )
            )}
            {!running && data.stored_days < 200 && (
              <p className="mt-1 text-[11px] text-slate-400">{data.stored_days} days stored. IV rank needs a year to mean much.</p>
            )}
          </div>
        </div>
        <Problem text={problem ?? (sync.problem || null)} />
        {!(data.ban_day && data.ban_day >= getIstDateStr()) && (
          <p className="mt-2 text-xs text-amber-200">
            {sync.nse_refuses ? "NSE does not answer this server, so " : "NSE's ban list for today is not here yet, so "}
            banned stocks are not marked. Look at{" "}
            <a className="underline" href="https://nsearchives.nseindia.com/content/fo/fo_secban.csv" target="_blank" rel="noreferrer">
              NSE&apos;s list
            </a>{" "}
            before you trade a stock.
          </p>
        )}
        {banned.length > 0 && (
          <p className="mt-2 rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-100">
            <b>Ban list for {formatShortExpiry(data.ban_day ?? "")}:</b> {banned.join(", ")}. Positions in these can only be closed on that day.
          </p>
        )}
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input
            type="search"
            aria-label="Search stocks by name or symbol"
            placeholder="Name or symbol"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            className={`${FIELD} w-44`}
          />
          <select aria-label="Sector" value={industry} onChange={(e) => setIndustry(e.target.value)} className={`${FIELD} max-w-48`}>
            <option value="">All sectors</option>
            {industries.map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
          <select aria-label="Build-up" value={buildUp} onChange={(e) => setBuildUp(e.target.value as "" | BuildUp)} className={FIELD}>
            <option value="">Any build-up</option>
            {(Object.keys(BUILD_UPS) as BuildUp[]).map((k) => (
              <option key={k} value={k}>
                {BUILD_UPS[k].label}
              </option>
            ))}
          </select>
          <button type="button" aria-pressed={onlyStarred} onClick={() => setOnlyStarred((v) => !v)} className={QUIET_BUTTON}>
            <Star className={`h-3.5 w-3.5 ${onlyStarred ? "fill-amber-300 text-amber-300" : "text-slate-400"}`} />
            Starred
          </button>
          <span className="text-[11px] text-slate-400">{rows.length} shown. Press a stock for more.</span>
        </div>
      </section>

      <section className="terminal-scroll max-h-[75dvh] overflow-auto rounded-xl border border-slate-800 bg-[#111827]" aria-label="All stocks">
        <table className="w-full border-separate border-spacing-0 text-xs text-slate-200">
          <thead className="sticky top-0 z-10 bg-[#111827] text-[11px] text-slate-400 shadow-[0_1px_0_#1e293b]">
            <tr>
              {heading("symbol", "Stock")}
              {COLUMNS.map((c) => heading(c.key, c.label, c.hint))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const day = row.day;
              const build = day?.build_up ? BUILD_UPS[day.build_up] : null;
              const isOpen = opened === row.symbol;
              return (
                <Fragment key={row.symbol}>
                  <tr
                    onClick={() => setOpened(isOpen ? null : row.symbol)}
                    className={`group cursor-pointer [&>td]:border-t [&>td]:border-slate-800/70 ${isOpen ? "bg-slate-800/60" : "hover:bg-slate-800/50"}`}
                  >
                    <td className={`sticky left-0 z-[5] ${isOpen ? "bg-slate-800" : "bg-[#111827] group-hover:bg-slate-800"}`}>
                      <div className="flex items-center">
                        <button
                          type="button"
                          aria-label={`${starred.includes(row.symbol) ? "Remove the star from" : "Star"} ${row.symbol}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            toggleStar(row.symbol);
                          }}
                          className="flex h-9 w-8 shrink-0 items-center justify-center text-slate-600 hover:text-amber-300"
                        >
                          <Star className={`h-3.5 w-3.5 ${starred.includes(row.symbol) ? "fill-amber-300 text-amber-300" : ""}`} />
                        </button>
                        <button type="button" aria-expanded={isOpen} className="min-w-0 py-1.5 pr-2 text-left">
                          <span className="block whitespace-nowrap font-bold text-slate-100">
                            {row.symbol}
                            {row.banned && <span className="ml-1.5 rounded bg-rose-600 px-1 py-px text-[11px] font-bold text-white">BAN</span>}
                          </span>
                          <span className="block max-w-24 truncate text-[11px] text-slate-400 sm:max-w-44">{row.name}</span>
                        </button>
                      </div>
                    </td>
                    <td className={NUMBER}>{show(day?.spot, 2)}</td>
                    <td className={`${NUMBER} ${colour(day?.change_pct)}`}>{signed(day?.change_pct)}</td>
                    <td className="whitespace-nowrap px-2 py-2 text-right" title={build?.meaning}>
                      {build ? <span className={build.tone === "up" ? "text-emerald-400" : "text-rose-400"}>{build.label}</span> : NO_PRICE}
                    </td>
                    <td className={NUMBER}>{signed(day?.future_oi_change_pct)}</td>
                    <td className={NUMBER}>{show(day?.atm_iv, 1, "%")}</td>
                    <td className={NUMBER} title={row.iv_rank == null ? `Needs 20 stored days, has ${row.iv_days}` : `Of ${row.iv_days} stored days`}>
                      {show(row.iv_rank, 0)}
                    </td>
                    <td className={NUMBER}>{day?.straddle ? `±${show(expectedMovePct(day), 1, "%")}` : NO_PRICE}</td>
                    <td className={NUMBER}>{show(day?.pcr, 2)}</td>
                    <td className={NUMBER}>{day ? day.option_lots.toLocaleString("en-IN") : NO_PRICE}</td>
                    <td className={`${NUMBER} ${(day?.position_limit_pct ?? 0) >= 80 ? "text-amber-300" : ""}`}>{show(day?.position_limit_pct, 0, "%")}</td>
                  </tr>
                  {isOpen && (
                    <tr>
                      <td colSpan={COLUMNS.length + 1} className="bg-slate-900/50">
                        <Details row={row} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
        {rows.length === 0 && (
          <p className="p-6 text-center text-xs text-slate-400">
            {onlyStarred && starred.length === 0 ? "Press the star beside a stock to keep it here." : "No stock fits these filters."}
          </p>
        )}
      </section>
      <p className="px-1 text-[11px] text-slate-400">
        These are figures from NSE, not advice. Results dates and board meetings are not included, because NSE offers no free list of them. Check them before
        you hold a stock option overnight.
      </p>
    </div>
  );
}
