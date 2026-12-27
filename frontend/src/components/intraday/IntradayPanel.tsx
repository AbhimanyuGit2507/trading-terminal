"use client";

import { Settings2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { StockPicker } from "@/components/stocks/StockPicker";
import { BUTTON, CARD, Choice, FIELD, NumberBox, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { accountSizes, copyingAccounts } from "@/lib/accounts";
import { openIntradayTrade, saveIntradaySettings, wasRefused } from "@/lib/api/client";
import type { MarketSymbol, IntradaySettings, IntradayTrade, OptionSide } from "@/lib/api/types";
import { formatInr, formatShortExpiry, getIstDateStr } from "@/lib/format";
import {
  type Level,
  clockText,
  defaultExitTime,
  exitRange,
  exitsText,
  isOpenTrade,
  levelPrice,
  lotsWithin,
  openingProblem,
  resultAt,
} from "@/lib/intraday";
import { isPriced, showPrice } from "@/lib/prices";
import { INDICES, isIndex, spotContractId, stockWarning } from "@/lib/stocks";
import { useAccountsStore } from "@/stores/accountsStore";
import { useIntradayStore } from "@/stores/intradayStore";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { bannedToday, useStocksStore } from "@/stores/stocksStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { CandleCard } from "./CandleCard";
import { PriceExits } from "./PriceExits";
import { TradeList } from "./TradeList";

const LABEL = "text-[11px] font-semibold text-slate-400";

function DefaultsForm({ settings, onDone }: { settings: IntradaySettings; onDone: () => void }) {
  const setSettings = useIntradayStore((s) => s.setSettings);
  const [draft, setDraft] = useState(settings);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      setSettings(await saveIntradaySettings(draft));
      onDone();
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const time = (label: string, key: "exit_time" | "expiry_exit_time") => (
    <label className={`block ${LABEL}`}>
      {label}
      <input
        type="time"
        required
        {...exitRange(key === "expiry_exit_time")}
        value={draft[key]}
        onChange={(e) => setDraft({ ...draft, [key]: e.target.value })}
        className={`${FIELD} mt-1 block`}
      />
    </label>
  );
  const number = (label: string, key: "stop_pct" | "target_pct" | "max_loss_inr", max?: number) => (
    <label className={`block ${LABEL}`}>
      {label}
      <NumberBox
        min={1}
        max={max}
        step="any"
        placeholder="None"
        value={draft[key]}
        onChange={(v) => setDraft({ ...draft, [key]: v })}
        className={`${FIELD} mt-1 block w-28`}
      />
    </label>
  );

  return (
    <form onSubmit={(e) => void save(e)} aria-label="My usual exits" className="mt-3 rounded-lg border border-slate-700 bg-slate-900 p-3">
      <div className="flex flex-wrap items-end gap-3">
        {time("Exit time, normal days", "exit_time")}
        {time("Exit time, expiry day", "expiry_exit_time")}
        {number("Stop loss, %", "stop_pct", 99)}
        {number("Target, %", "target_pct", 1000)}
        {number("Most I will lose, ₹", "max_loss_inr")}
      </div>
      <div className="mt-3 flex gap-2">
        <button type="submit" disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          Save
        </button>
        <button type="button" onClick={onDone} className={QUIET_BUTTON}>
          Cancel
        </button>
      </div>
      <p className="mt-2 text-[11px] text-slate-400">
        Filled in for each new paper trade. A real trade starts without them: switch on what you want for that trade. Trades
        that are already open keep their own.
      </p>
      <Problem text={problem} />
    </form>
  );
}

export function IntradayPanel() {
  const { data, problem: loadProblem, load, put, choose } = useIntradayStore();
  const symbol = useMarketStore((s) => s.symbol);
  const expiry = useMarketStore((s) => s.selectedChainExpiry);
  const expiries = useMarketStore((s) => s.expiries);
  const strikes = useMarketStore((s) => s.strikes);
  const rowsByStrike = useMarketStore((s) => s.rowsByStrike);
  const atm = useMarketStore((s) => s.atmStrike);
  const spot = useMarketStore((s) => s.spot);
  const lotSize = useMarketStore((s) => s.lotSize);
  const candles = useMarketStore((s) => s.candles);
  const live = useMarketStore((s) => s.feedStatus === "LIVE_DHAN" && s.wsStatus === "connected");
  const loadChain = useMarketStore((s) => s.loadChain);
  const loading = useMarketStore((s) => s.isLoadingChain);
  const mode = useRiskStore((s) => s.executionMode);
  const stopped = useRiskStore((s) => Boolean(s.riskState?.daily_kill_switch_active));
  const accounts = useAccountsStore((s) => s.accounts);

  const stocks = useStocksStore((s) => s.data);

  const [kind, setKind] = useState<"CE" | "PE">("CE");
  const [side, setSide] = useState<OptionSide>("BUY");
  const [picked, setPicked] = useState<{ chain: string; strike: number } | null>(null);
  const [lots, setLots] = useState<number | null>(1);
  const [product, setProduct] = useState<"MARGIN" | "INTRADAY">("MARGIN");
  // A choice made on paper never counts for real money, where the timed exit starts switched off.
  const [auto, setAuto] = useState<{ mode: string; on: boolean } | null>(null);
  const [ownTime, setOwnTime] = useState<string | null>(null);
  // Prices of one option mean nothing for another, so a change of option brings the usual ones back.
  const [own, setOwn] = useState<{ of: string; stop?: Level; target?: Level; trail?: number | null }>({ of: "" });
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState<string | null>(null); // the exact order shown for a yes
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // Sent again after a lost answer, the same request must stay the same trade.
  const unanswered = useRef<{ order: string; id: string } | null>(null);

  useEffect(() => {
    void load();
    const timer = setInterval(() => !document.hidden && void load(), 4000);
    return () => {
      clearInterval(timer);
      choose(null);
    };
  }, [load, choose]);

  // The strike starts at the money and then stays put: it must never move under someone's finger.
  const chain = `${symbol}|${expiry}`;
  const strike = picked?.chain === chain ? picked.strike : null;
  useEffect(() => {
    if (strike === null && !loading && strikes.includes(atm)) setPicked({ chain, strike: atm });
  }, [strike, loading, strikes, atm, chain]);

  const row = strike !== null ? rowsByStrike[strike] : undefined;
  const contract = row ? (kind === "CE" ? row.ce_contract_id : row.pe_contract_id) : null;
  const price = row ? (kind === "CE" ? row.ce_ltp : row.pe_ltp) : 0;
  useEffect(() => choose(contract), [choose, contract]);

  const real = mode === "DHAN_LIVE";
  const settings = data?.settings ?? null;
  const autoExit = auto?.mode === mode ? auto.on : !real;
  const usualTime = settings ? defaultExitTime(settings, expiry, product, real) : "";
  const exitTime = ownTime ?? usualTime;
  const refused = stockWarning({ symbol, expiry, today: getIstDateStr(), banned: bannedToday(stocks, symbol) })?.tone === "bad";
  const expiresToday = expiry !== "" && expiry === getIstDateStr(new Date().toISOString());
  const count = lots !== null && Number.isInteger(lots) && lots > 0 ? lots : null;
  const name = `${symbol} ${strike ?? ""} ${kind === "CE" ? "call" : "put"}, ${expiry ? formatShortExpiry(expiry) : ""}`;
  const copyTo = copyingAccounts(accounts, mode);
  const of = `${mode}|${contract}|${side}`;
  const mine = own.of === of ? own : { of };
  // A real trade closes by itself only where the user switched that on for this very trade.
  const usual = (pct: number | null | undefined): Level => (pct && !real ? { pct } : null);
  const stopLevel = mine.stop !== undefined ? mine.stop : usual(settings?.stop_pct);
  const targetLevel = mine.target !== undefined ? mine.target : usual(settings?.target_pct);
  const trail = mine.trail ?? null;
  const stop = isPriced(price) ? levelPrice("stop", side, price, stopLevel) : null;
  const target = isPriced(price) ? levelPrice("target", side, price, targetLevel) : null;
  const firstStop = stop ?? (trail !== null ? (side === "BUY" ? price - trail : price + trail) : null);
  const lossAtStop = firstStop !== null && count !== null ? resultAt(side, price, firstStop, count * lotSize) : null;
  const fits =
    settings?.max_loss_inr && firstStop !== null ? lotsWithin(settings.max_loss_inr, side, price, firstStop, lotSize) : null;
  const order = JSON.stringify([contract, side, count, mode, product, autoExit, exitTime, stopLevel, targetLevel, trail]);
  const asking = confirming === order; // any change to the order takes the question back

  const blocked = stopped
    ? "Trading is stopped. Unlock it at the top first."
    : mode === "DHAN_SANDBOX"
      ? "This page works on Paper or Live. Switch at the top."
      : refused
        ? "New positions are not allowed here today. The line at the top says why."
      : !live
        ? "Live prices are needed to trade here. Connect Dhan, or wait for the market to open."
        : !contract || !isPriced(price)
          ? "This option has no price right now. Choose another strike."
          : count === null
            ? "Enter the number of lots."
            : autoExit && !exitTime
              ? "Enter the exit time."
              : firstStop !== null && resultAt(side, price, firstStop, 1) >= 0
                ? `The stop loss must be ${side === "BUY" ? "below" : "above"} the price now.`
                : target !== null && resultAt(side, price, target, 1) <= 0
                  ? `The target must be ${side === "BUY" ? "above" : "below"} the price now.`
                  : null;

  const show = async (nextSymbol: MarketSymbol, nextExpiry?: string) => {
    setProblem(null);
    try {
      const snap = await loadChain(nextSymbol, nextExpiry);
      useStrategyStore.getState().resetWhatIf(snap.spot, snap.as_of);
    } catch {
      // The page shows the loading problem above.
    }
  };

  const place = async () => {
    if (blocked || !contract || count === null || (mode !== "PAPER_LIVE" && mode !== "DHAN_LIVE")) return;
    if (real && !asking) {
      setConfirming(order);
      return;
    }
    setBusy(true);
    setProblem(null);
    if (unanswered.current?.order !== order) unanswered.current = { order, id: crypto.randomUUID() };
    try {
      const opened = await openIntradayTrade({
          id: unanswered.current.id,
          contract_id: contract,
          side,
          lots: count,
          trading_mode: mode,
          product_type: product,
          auto_exit: autoExit,
          exit_time: autoExit ? exitTime : null,
          stop_price: stop,
          target_price: target,
          trail_by: trail,
          account_ids: copyTo.map((a) => a.id),
      });
      unanswered.current = null;
      put(opened);
      setProblem(openingProblem(opened));
    } catch (err) {
      if (wasRefused(err)) unanswered.current = null;
      setProblem(errorText(err));
    } finally {
      // Whatever the answer was, the list says what is really open.
      void load();
      setConfirming(null);
      setBusy(false);
    }
  };

  const at = strike !== null ? strikes.indexOf(strike) : -1;
  const step = (by: number) => {
    const next = strikes[at + by];
    if (next !== undefined) setPicked({ chain, strike: next });
  };
  const byItself = (t: Pick<IntradayTrade, "auto_exit" | "stop_price" | "target_price" | "trail_by">) =>
    t.auto_exit || exitsText(t) !== "";
  const plan = { auto_exit: autoExit, stop_price: stop, target_price: target, trail_by: trail };
  const openReal = (data?.trades ?? []).some((t) => isOpenTrade(t) && t.trading_mode === "DHAN_LIVE" && byItself(t));

  return (
    <div className="mx-auto grid max-w-5xl items-start gap-3 lg:grid-cols-[3fr_2fr]">
      <div className="space-y-3">
        <section className={CARD} aria-label="New trade">
          <div className="flex items-center justify-between gap-2">
            <h1 className="text-base font-bold text-slate-100">Intraday trade</h1>
            <span className={`rounded px-2 py-1 text-[11px] font-bold text-white ${real ? "bg-rose-600" : "bg-blue-600"}`}>
              {real ? "Real money" : mode === "PAPER_LIVE" ? "Paper" : "Sandbox"}
            </span>
          </div>

          <div className="mt-3 flex flex-wrap gap-3">
            <div>
              <div className={LABEL}>Index or stock</div>
              <div className="mt-1 flex">
                <Choice
                  label="Index"
                  value={isIndex(symbol) ? symbol : ""}
                  onChange={(s) => s !== symbol && void show(s)}
                  options={INDICES.map((s) => ({ value: s as string, label: s as string }))}
                />
                <span className="ml-1 rounded-lg border border-slate-800 bg-slate-900 p-0.5">
                  <StockPicker symbol={symbol} onPick={(s) => void show(s)} className="px-2.5 py-1.5" />
                </span>
              </div>
            </div>
            <label className={LABEL}>
              Expiry
              <select
                className={`${FIELD} mt-1 block py-2`}
                value={expiry}
                onChange={(e) => void show(symbol, e.target.value)}
              >
                {expiries.map((e) => (
                  <option key={e.expiry_date} value={e.expiry_date}>
                    {formatShortExpiry(e.expiry_date)}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="mt-3 flex flex-wrap items-end gap-3">
            <div>
              <div className={LABEL}>Buy or sell</div>
              <div className="mt-1 flex">
                <Choice label="Buy or sell" value={side} onChange={setSide} options={[{ value: "BUY", label: "Buy" }, { value: "SELL", label: "Sell" }]} />
              </div>
            </div>
            <div>
              <div className={LABEL}>Call or put</div>
              <div className="mt-1 flex">
                <Choice label="Call or put" value={kind} onChange={setKind} options={[{ value: "CE", label: "Call (CE)" }, { value: "PE", label: "Put (PE)" }]} />
              </div>
            </div>
            <div>
              <label htmlFor="intraday-strike" className={LABEL}>
                Strike
              </label>
              <div className="mt-1 flex gap-1">
                <button type="button" aria-label="One strike down" className={QUIET_BUTTON} disabled={at <= 0} onClick={() => step(-1)}>
                  −
                </button>
                <select
                  id="intraday-strike"
                  className={`${FIELD} font-mono`}
                  value={strike ?? ""}
                  onChange={(e) => setPicked({ chain, strike: Number(e.target.value) })}
                >
                  {at < 0 && <option value={strike ?? ""}>{strike ?? "--"}</option>}
                  {strikes.map((k) => (
                    <option key={k} value={k}>
                      {k}
                      {k === atm ? " (ATM)" : ""}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  aria-label="One strike up"
                  className={QUIET_BUTTON}
                  disabled={at < 0 || at >= strikes.length - 1}
                  onClick={() => step(1)}
                >
                  +
                </button>
              </div>
            </div>
            <label className={LABEL}>
              Lots
              <NumberBox min={1} step={1} value={lots} onChange={setLots} className={`${FIELD} mt-1 block w-20 py-2`} />
            </label>
          </div>

          <div className="mt-3 flex flex-wrap items-baseline justify-between gap-2 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2">
            <span className="text-xs text-slate-300">
              {name}
              <span className="text-slate-400"> · {symbol} at {showPrice(spot)}</span>
            </span>
            <span className="text-right">
              <span className="font-mono text-lg font-bold tabular-nums text-slate-100">{isPriced(price) ? `₹${price.toFixed(2)}` : "--"}</span>
              {isPriced(price) && count !== null && (
                <span className="ml-2 text-[11px] text-slate-400">
                  {side === "BUY" ? "costs about" : "brings in about"} {formatInr(price * lotSize * count)}
                </span>
              )}
            </span>
          </div>
          {side === "SELL" && (
            <p className="mt-2 text-xs text-amber-300">A sold option without a hedge can lose far more than it brings in.</p>
          )}

          <div className="mt-3 rounded-lg border border-slate-800 bg-slate-900/60 p-3">
            <div className="flex flex-wrap items-center gap-2">
              <label className="flex min-h-9 cursor-pointer items-center gap-2 text-sm font-semibold text-slate-100">
                <input type="checkbox" className="h-4 w-4 accent-blue-500" checked={autoExit} onChange={(e) => setAuto({ mode, on: e.target.checked })} />
                Close by itself at
              </label>
              <input
                type="time"
                aria-label="Exit time for this trade"
                className={FIELD}
                {...exitRange(expiresToday)}
                value={exitTime}
                disabled={!autoExit}
                onChange={(e) => setOwnTime(e.target.value)}
              />
              {ownTime !== null && ownTime !== usualTime && (
                <button type="button" className={QUIET_BUTTON} onClick={() => setOwnTime(null)}>
                  Back to {clockText(usualTime)}
                </button>
              )}
              <button
                type="button"
                className={`${QUIET_BUTTON} ml-auto`}
                aria-expanded={editing}
                disabled={!settings}
                onClick={() => setEditing((v) => !v)}
              >
                <Settings2 className="h-3.5 w-3.5" />
                My usual exits
              </button>
            </div>
            {settings && !editing && (
              <p className="mt-1 text-[11px] text-slate-400">
                Usually {clockText(settings.exit_time)}, and {clockText(settings.expiry_exit_time)} on the day the option
                expires{expiresToday ? ", which is today" : ""}.
              </p>
            )}
            {settings && editing && <DefaultsForm settings={settings} onDone={() => setEditing(false)} />}
            <PriceExits
              stop={stop}
              target={target}
              trail={trail}
              stopPct={stopLevel && "pct" in stopLevel ? stopLevel.pct : null}
              usualStopPct={settings?.stop_pct}
              usualTargetPct={settings?.target_pct}
              targetPct={targetLevel && "pct" in targetLevel ? targetLevel.pct : null}
              onStop={(level) => setOwn({ ...mine, stop: level })}
              onTarget={(level) => setOwn({ ...mine, target: level })}
              onTrail={(value) => setOwn({ ...mine, trail: value })}
            />
            {lossAtStop !== null && lossAtStop < 0 && (
              <p className="mt-2 text-xs text-slate-300">
                At the stop you lose about <b className="text-rose-400">{formatInr(-lossAtStop, 0)}</b>
                {target !== null && count !== null && (
                  <>
                    , at the target you make about{" "}
                    <b className="text-emerald-400">{formatInr(resultAt(side, price, target, count * lotSize), 0)}</b>
                  </>
                )}
                . A fast market can fill at a worse price.
                {settings?.max_loss_inr && fits !== null && fits !== count && (
                  <span className="mt-1 flex flex-wrap items-center gap-2">
                    {fits > 0
                      ? `Your limit of ${formatInr(settings.max_loss_inr, 0)} fits ${fits} lot${fits === 1 ? "" : "s"}.`
                      : `Even 1 lot can lose more than your limit of ${formatInr(settings.max_loss_inr, 0)}.`}
                    {fits > 0 && (
                      <button type="button" className={QUIET_BUTTON} onClick={() => setLots(fits)}>
                        Use {fits}
                      </button>
                    )}
                  </span>
                )}
              </p>
            )}
            {real && (
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <Choice
                  label="Product"
                  value={product}
                  onChange={setProduct}
                  options={[{ value: "MARGIN", label: "NRML" }, { value: "INTRADAY", label: "MIS" }]}
                />
                <span className="flex-1 text-[11px] text-slate-400">
                  {product === "INTRADAY"
                    ? "Dhan also closes MIS trades itself at 3:25 PM for a fee, so this app closes by 3:20 PM."
                    : "If the app can't close an NRML trade, it stays open overnight. MIS has Dhan's own exit at 3:25 PM as a backup."}
                </span>
              </div>
            )}
          </div>

          {copyTo.length > 0 && <p className="mt-2 text-xs text-slate-300">Also placed for {accountSizes(copyTo)}, and closed with it.</p>}
          {blocked && <p className="mt-3 text-xs text-amber-300">{blocked}</p>}
          {asking && !blocked && (
            <div role="alert" className="mt-3 rounded-lg border border-rose-500/50 bg-rose-950/40 p-3 text-xs text-slate-100">
              <b>This is a real order.</b> {side === "BUY" ? "Buy" : "Sell"} {count} lot{count === 1 ? "" : "s"} ({(count ?? 0) * lotSize}) of {name}.{" "}
              {autoExit
                ? `The app will send a real exit order at ${clockText(exitTime)}.`
                : byItself(plan)
                  ? ""
                  : "It has no exit set, so you close it yourself."}{" "}
              {exitsText(plan) && `The app will${autoExit ? " also" : ""} send a real exit order at a price: ${exitsText(plan)}.`}
            </div>
          )}
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              disabled={busy || blocked !== null}
              onClick={() => void place()}
              className={`${BUTTON} min-h-11 flex-1 text-sm ${side === "BUY" ? "bg-emerald-700 hover:bg-emerald-600" : "bg-rose-600 hover:bg-rose-500"}`}
            >
              {busy ? "Placing…" : asking ? "Yes, place the real order" : `${side === "BUY" ? "Buy" : "Sell"} ${strike ?? ""} ${kind}`}
            </button>
            {asking && !busy && (
              <button type="button" className={QUIET_BUTTON} onClick={() => setConfirming(null)}>
                Cancel
              </button>
            )}
          </div>
          <Problem text={problem} />
        </section>
      </div>

      <div className="space-y-3">
        <CandleCard
          live={live}
          rows={[
            { name: symbol, candle: candles[spotContractId(symbol)] },
            ...(contract ? [{ name: `${strike} ${kind}`, candle: candles[contract] }] : []),
          ]}
        />
        {data ? <TradeList trades={data.trades} /> : <p className="text-xs text-slate-400">{loadProblem ?? "Loading your trades…"}</p>}
        {data && loadProblem && <Problem text={`Your trades could not be refreshed: ${loadProblem}`} />}
        {(openReal || (real && byItself(plan))) && (
          <p className="rounded-lg border border-amber-500/40 bg-amber-950/40 p-3 text-xs text-slate-200">
            These exits are sent by this app&apos;s server, not kept at Dhan. If the server or the internet fails, nothing closes
            the trade, so look at it now and then. You get a message when it is closed, and when something is wrong.
          </p>
        )}
      </div>
    </div>
  );
}
