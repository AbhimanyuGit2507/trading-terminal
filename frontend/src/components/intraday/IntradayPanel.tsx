"use client";

import { useEffect, useMemo, useState } from "react";
import { BUTTON, CARD, Choice, FIELD, Problem, QUIET_BUTTON } from "@/components/ui/panel";
import type { MarketSymbol } from "@/lib/api/types";
import { formatShortExpiry, getIstDateStr } from "@/lib/format";
import { isOpenTrade } from "@/lib/intraday";
import { showPrice } from "@/lib/prices";
import { INDICES, isIndex, spotContractId, stockWarning } from "@/lib/stocks";
import { useAtm } from "@/stores/atm";
import { useIntradayStore } from "@/stores/intradayStore";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { bannedToday, useStocksStore } from "@/stores/stocksStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { LiveCharts } from "@/components/charts/live/LiveCharts";
import { errorText } from "@/components/ui/panel";
import { setIntradayMarker } from "@/lib/api/client";
import { currentRun, markerLabel, keyOf, markersOf, stepOf, toStep } from "@/lib/intradayRuns";
import { BigButtons } from "./BigButtons";
import { CandleCard } from "./CandleCard";
import { PracticeTab } from "./PracticeTab";
import { RulesTab } from "./RulesTab";
import { ScreenerWindow } from "./ScreenerWindow";
import { TradeList } from "./TradeList";

const LABEL = "text-[11px] font-semibold text-slate-400";
const CHOOSE = "choose-stocks"; // an entry of the list that is not an instrument

export function IntradayPanel() {
  const { data, problem: loadProblem, load, choose } = useIntradayStore();
  const symbol = useMarketStore((s) => s.symbol);
  const expiry = useMarketStore((s) => s.selectedChainExpiry);
  const expiries = useMarketStore((s) => s.expiries);
  const strikes = useMarketStore((s) => s.strikes);
  const rows = useMarketStore((s) => s.rowsByStrike);
  const spot = useMarketStore((s) => s.spot);
  const lotSize = useMarketStore((s) => s.lotSize);
  const candles = useMarketStore((s) => s.candles);
  const live = useMarketStore((s) => s.feedStatus === "LIVE_DHAN" && s.wsStatus === "connected");
  const loadChain = useMarketStore((s) => s.loadChain);
  const loading = useMarketStore((s) => s.isLoadingChain);
  const { strike: atm } = useAtm();
  const mode = useRiskStore((s) => s.executionMode);
  const stopped = useRiskStore((s) => Boolean(s.riskState?.daily_kill_switch_active));
  const stocks = useStocksStore((s) => s.data);

  const [tab, setTab] = useState<"trade" | "rules" | "learning">("trade");
  const [screening, setScreening] = useState(false);

  useEffect(() => {
    void load();
    const timer = setInterval(() => !document.hidden && void load(), 4000);
    return () => {
      clearInterval(timer);
      choose([]);
    };
  }, [load, choose]);

  const chain = useMemo(() => ({ atm, strikes, rows }), [atm, strikes, rows]);
  const real = mode === "DHAN_LIVE";
  const refused = stockWarning({ symbol, expiry, today: getIstDateStr(), banned: bannedToday(stocks, symbol) })?.tone === "bad";
  const blocked = stopped
    ? "Trading is stopped. Unlock it at the top first."
    : mode === "DHAN_SANDBOX"
      ? "This page works on Paper or Live. Switch at the top."
      : refused
        ? "New positions are not allowed here today. The line at the top says why."
        : !live
          ? "Live prices are needed to trade here. Connect Dhan, or wait for the market to open."
          : loading
            ? "Loading the prices…"
            : null;

  const show = async (nextSymbol: MarketSymbol, nextExpiry?: string) => {
    if (!isIndex(nextSymbol)) useStocksStore.getState().used(nextSymbol);
    try {
      const snap = await loadChain(nextSymbol, nextExpiry);
      useStrategyStore.getState().resetWhatIf(snap.spot, snap.as_of);
    } catch {
      // The page shows the loading problem above.
    }
  };

  const mine = data?.stocks ?? [];
  // A stock opened on another page is shown here too, although it was not ticked.
  const listed = isIndex(symbol) || mine.includes(symbol) ? mine : [symbol, ...mine];
  const chosen = useIntradayStore((s) => s.chosen);
  const openRealByRule = (data?.trades ?? []).some((t) => isOpenTrade(t) && t.trading_mode === "DHAN_LIVE" && (t.auto_exit || t.follows_rules || t.stop_price != null || t.target_price != null || t.trail_by != null));

  const { took } = useIntradayStore();
  const [moveProblem, setMoveProblem] = useState<string | null>(null);
  const run = data ? currentRun(data.runs, { symbol, expiry, mode }) : null;
  const set = Object.values(markersOf(data?.levels ?? [], run?.id)).filter((l) => l.symbol && l.kind !== "ENTRY");
  const marks = set.map((l) => ({
    id: l.id,
    kind: l.kind === "TARGET" ? ("TARGET" as const) : ("STOP" as const),
    label: markerLabel(keyOf(l)),
    price: l.level,
  }));
  // The chart and the slider show the same markers, so moving one here moves it there.
  const moveMark = async (id: string, price: number) => {
    const level = set.find((l) => l.id === id);
    if (!level || !run || (mode !== "PAPER_LIVE" && mode !== "DHAN_LIVE")) return;
    setMoveProblem(null);
    try {
      took(
        await setIntradayMarker({
          trading_mode: mode,
          symbol,
          expiry: run.expiry,
          atm_basis: "spot",
          account_ids: [],
          id: crypto.randomUUID(),
          run_id: run.id,
          kind: level.kind,
          button: null,
          unit: "INDEX",
          level: toStep(price, stepOf("INDEX", spot)),
          boost: false,
          match_premium: false,
        })
      );
    } catch (err) {
      setMoveProblem(errorText(err));
      void load();
    }
  };

  return (
    <div className="mx-auto max-w-[1700px] space-y-3">
      <div className="flex items-center justify-between gap-2">
        <Choice label="Assisted Execution" value={tab} onChange={setTab} options={[{ value: "trade", label: "Trade" }, { value: "rules", label: "Rules" }, { value: "learning", label: "Learning" }]} />
        <span className={`rounded px-2 py-1 text-[11px] font-bold text-white ${real ? "bg-rose-600" : "bg-blue-600"}`}>
          {real ? "Real money" : mode === "PAPER_LIVE" ? "Paper" : "Sandbox"}
        </span>
      </div>

      {!data ? (
        <div className={CARD}>
          <p className="text-xs text-slate-300">{loadProblem ?? "Loading your trades…"}</p>
          {loadProblem && (
            <button type="button" className={`${BUTTON} mt-2 bg-blue-600 hover:bg-blue-500`} onClick={() => void load()}>
              Try again
            </button>
          )}
        </div>
      ) : tab === "rules" ? (
        <RulesTab book={data.rules} />
      ) : tab === "learning" ? (
        <PracticeTab />
      ) : (
        <div className="grid items-start gap-3 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
          <div className="space-y-3">
          <section className={CARD} aria-label="New trade">
            <h1 className="sr-only">Assisted Execution</h1>
            <div className="flex flex-wrap items-end gap-3">
              <label className={LABEL}>
                Index or stock
                <select
                  aria-label="Index or stock"
                  className={`${FIELD} mt-1 block w-36 py-2 text-sm font-bold`}
                  value={symbol}
                  onChange={(e) => (e.target.value === CHOOSE ? setScreening(true) : void show(e.target.value))}
                >
                  <optgroup label="Index">
                    {INDICES.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </optgroup>
                  <optgroup label="Stock">
                    {listed.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                    <option value={CHOOSE}>Choose stocks…</option>
                  </optgroup>
                </select>
              </label>
              {!isIndex(symbol) && (
                <button type="button" className={QUIET_BUTTON} onClick={() => setScreening(true)}>
                  Screener
                </button>
              )}
              <label className={LABEL}>
                Expiry
                <select aria-label="Expiry" className={`${FIELD} mt-1 block py-2 text-sm`} value={expiry} onChange={(e) => void show(symbol, e.target.value)}>
                  {expiries.map((e) => (
                    <option key={e.expiry_date} value={e.expiry_date}>
                      {formatShortExpiry(e.expiry_date)}
                    </option>
                  ))}
                </select>
              </label>
              <span className="ml-auto text-right">
                <span className="block font-mono text-lg font-bold tabular-nums text-slate-100">{showPrice(spot)}</span>
                <span className="block text-[11px] text-slate-400">1 lot is {lotSize || "--"}</span>
              </span>
            </div>
            <div className="mt-3">
              <BigButtons data={data} chain={chain} symbol={symbol} spot={spot} expiry={expiry} live={live} blocked={blocked} />
            </div>
          </section>

            <TradeList trades={data.trades} runs={data.runs} mode={mode} />
            {loadProblem && <Problem text={`Your trades could not be refreshed: ${loadProblem}`} />}
            {openRealByRule && (
              <p className="rounded-lg border border-amber-500/40 bg-amber-950/40 p-3 text-xs text-slate-200">
                Automatic exits are sent by this app&apos;s server, not kept at Dhan. If the server or the internet fails, nothing
                closes the trade, so look at it now and then. You get a message when it is closed, and when something is wrong.
              </p>
            )}
          </div>

          <div className="space-y-3">
            <LiveCharts symbol={symbol} marks={marks} onMoveMark={(id, price) => void moveMark(id, price)} />
            <Problem text={moveProblem} />
            <CandleCard
              live={live}
              main={{ name: symbol, candle: candles[spotContractId(symbol)] }}
              options={chosen
                .split("|")
                .filter(Boolean)
                .map((id) => ({ name: id.split(":").slice(3).join(" "), candle: candles[id] }))}
            />
          </div>
        </div>
      )}
      {screening && data && (
        <ScreenerWindow
          chosen={mine}
          onClose={() => setScreening(false)}
          onChosen={(symbols) => {
            setScreening(false);
            const first = symbols.find((s) => !mine.includes(s)) ?? symbols[0];
            if (isIndex(symbol) && first) void show(first);
          }}
        />
      )}
    </div>
  );
}
