"use client";

import { Bell, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { DhanAccount } from "@/components/orders/DhanAccount";
import { GuardBox } from "@/components/portfolio/GuardControls";
import { DatePicker } from "@/components/ui/DatePicker";
import { Slippage } from "@/components/ui/Slippage";
import { SyncTag } from "@/components/ui/SyncTag";
import { CARD, Choice, FIELD, Problem, QUIET_BUTTON, errorText, money } from "@/components/ui/panel";
import { getOrderHistory } from "@/lib/api/client";
import type { DhanSync, MoneyKind, OrderHistory, OrderLine, StrategyGuard } from "@/lib/api/types";
import { longDay } from "@/lib/calendar";
import { orderSync } from "@/lib/dhanSync";
import { contractName, formatInr, formatIstDateTime, getIstDateStr } from "@/lib/format";
import { modeName } from "@/lib/guards";
import { MONEY_NAME, type Period, STEP_NAME, byPress, daysOf, statusText } from "@/lib/orderHistory";
import { inUse } from "@/lib/rest";
import { useGuardStore } from "@/stores/guardStore";
import { useDhanSync } from "@/stores/syncStore";
import { useUiStore } from "@/stores/uiStore";

const PAGE = 50;
const MOST = 1000;
const REFRESH_MS = 15_000;
const PERIODS: ReadonlyArray<{ value: Period; label: string }> = [
  { value: "today", label: "Today" },
  { value: "week", label: "This week" },
  { value: "month", label: "This month" },
  { value: "all", label: "All" },
  { value: "dates", label: "Dates" },
];
const MONEY_TONE: Record<MoneyKind, string> = {
  real: "bg-rose-600/25 text-rose-200",
  paper: "bg-blue-600/25 text-blue-200",
  sandbox: "bg-amber-600/25 text-amber-200",
  practice: "bg-slate-800 text-slate-300",
};
const STEP_TONE: Record<NonNullable<OrderLine["step"]>, string> = {
  OPENED: "text-emerald-300",
  ADJUSTED: "text-amber-300",
  PART_CLOSED: "text-sky-300",
  CLOSED: "text-slate-300",
};
const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit" });

export function OrdersPanel() {
  const tab = useUiStore((s) => s.ordersView.tab);
  const setView = useUiStore((s) => s.setOrdersView);
  return (
    <div className="mx-auto max-w-5xl space-y-2">
      <div className="flex">
        <Choice
          label="Which list"
          options={[{ value: "orders", label: "All orders" }, { value: "dhan", label: "Dhan account now" }] as const}
          value={tab}
          onChange={(next) => setView({ tab: next })}
        />
      </div>
      {tab === "dhan" ? (
        <section className={CARD}>
          <DhanAccount />
        </section>
      ) : (
        <AllOrders />
      )}
    </div>
  );
}

function AllOrders() {
  const strategy = useUiStore((s) => s.ordersView.strategy);
  const setView = useUiStore((s) => s.setOrdersView);
  const today = getIstDateStr();
  // Coming from one strategy, its whole history is wanted, not only today.
  const [period, setPeriod] = useState<Period>(strategy ? "all" : "today");
  const [dates, setDates] = useState({ from: today, to: today });
  const [kind, setKind] = useState<"all" | MoneyKind>("all");
  const [openOnly, setOpenOnly] = useState(false);
  const [limit, setLimit] = useState(PAGE);
  const [data, setData] = useState<OrderHistory | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [again, setAgain] = useState(0);
  const asked = useRef(0);
  const guards = useGuardStore((s) => s.state?.guards);
  const sync = useDhanSync(data?.orders.some((o) => o.money === "real") ?? false);
  useEffect(() => void useGuardStore.getState().load(), []);

  const { since, until } = daysOf(period, today, dates);
  useEffect(() => {
    const load = async () => {
      const mine = ++asked.current;
      setLoading(true);
      try {
        const found = await getOrderHistory({ since, until, money: kind, strategy, openOnly, limit });
        if (mine !== asked.current) return;
        setData(found);
        setProblem(null);
      } catch (err) {
        if (mine === asked.current) setProblem(`The orders could not be loaded: ${errorText(err)}`);
      }
      if (mine === asked.current) setLoading(false);
    };
    void load();
    const timer = setInterval(() => inUse() && void load(), REFRESH_MS);
    return () => {
      asked.current++; // an answer to the old filters must not replace the new ones
      clearInterval(timer);
    };
  }, [since, until, kind, strategy, openOnly, limit, again]);

  const change = (action: () => void) => {
    setLimit(PAGE);
    action();
  };
  const group = data?.groups.find((g) => g.id === strategy);
  const filtered = period !== "all" || kind !== "all" || strategy !== null || openOnly;
  const openGuard = (id: string | null) => guards?.find((g) => g.strategy_id === id && g.legs.length > 0);
  const chosen = openGuard(strategy);
  const presses = byPress(data?.orders ?? []);
  const days = [...new Set(presses.map((p) => getIstDateStr(p[0]!.at)))];

  return (
    <>
      <section className={`${CARD} space-y-3`} aria-label="Filters">
        <div className="flex flex-wrap items-center gap-2">
          <Choice label="Period" options={PERIODS} value={period} onChange={(p) => change(() => setPeriod(p))} />
          {period === "dates" && (
            <span className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
              <DatePicker label="From" value={dates.from} max={today} onChange={(from) => change(() => setDates((d) => ({ ...d, from })))} className={`${FIELD} py-2`} />
              to
              <DatePicker label="To" value={dates.to} max={today} onChange={(to) => change(() => setDates((d) => ({ ...d, to })))} className={`${FIELD} py-2`} />
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="Kind of money" value={kind} onChange={(e) => change(() => setKind(e.target.value as "all" | MoneyKind))} className={`${FIELD} py-2`}>
            <option value="all">Real and paper</option>
            {(Object.keys(MONEY_NAME) as MoneyKind[]).map((k) => (
              <option key={k} value={k}>
                {MONEY_NAME[k]} only
              </option>
            ))}
          </select>
          <select
            aria-label="Strategy"
            value={strategy ?? ""}
            onChange={(e) => change(() => setView({ strategy: e.target.value || null }))}
            className={`${FIELD} max-w-full py-2 sm:max-w-64`}
          >
            <option value="">All strategies</option>
            {strategy && !group && <option value={strategy}>The chosen strategy (0)</option>}
            {data?.groups.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name} ({g.orders}){g.open ? ", open" : ""}
              </option>
            ))}
          </select>
          <label className="flex min-h-9 cursor-pointer items-center gap-2 text-xs font-semibold text-slate-200">
            <input type="checkbox" className="h-4 w-4 accent-blue-500" checked={openOnly} onChange={(e) => change(() => setOpenOnly(e.target.checked))} />
            Open strategies only
          </label>
          <button type="button" aria-label="Load again" onClick={() => setAgain((n) => n + 1)} className={`${QUIET_BUTTON} ml-auto`}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
        {data && data.totals.length > 0 && (
          <ul className="space-y-1.5 border-t border-slate-800 pt-3 text-xs text-slate-300">
            {data.totals.map((t) => (
              <li key={t.money} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <Tag money={t.money} />
                <b className="text-slate-100">
                  {t.orders} order{t.orders === 1 ? "" : "s"}
                </b>
                {t.not_filled > 0 && <span className="text-amber-300">{t.not_filled} not filled</span>}
                <span>Bought for {formatInr(Number(t.bought))}</span>
                <span>Sold for {formatInr(Number(t.sold))}</span>
                <span>
                  Slippage <Slippage pct={t.slippage_pct} />
                </span>
              </li>
            ))}
          </ul>
        )}
        {group?.earned != null && (
          <p className="text-xs text-slate-300">
            {group.name} has booked {money(Number(group.earned))} so far, from what is closed. Slippage <Slippage pct={group.slippage_pct} />
          </p>
        )}
        {chosen && <GuardBox guard={chosen} />}
        <Problem text={problem} />
      </section>

      {data === null && !problem && <p className={`${CARD} text-xs text-slate-300`}>Loading…</p>}
      {data?.total === 0 && (
        <div className={`${CARD} flex flex-wrap items-center gap-3 text-xs text-slate-300`}>
          {filtered ? "No orders fit these filters." : "No orders yet. What you trade in this app shows up here."}
          {period !== "all" && (
            <button type="button" className={QUIET_BUTTON} onClick={() => change(() => setPeriod("all"))}>
              Show all days
            </button>
          )}
        </div>
      )}
      {days.map((day) => (
        <section key={day} aria-label={longDay(day)} className={CARD}>
          <h2 className="text-xs font-bold text-slate-100">{day === today ? `Today, ${longDay(day)}` : longDay(day)}</h2>
          <ul className="mt-1 divide-y divide-slate-800">
            {presses
              .filter((p) => getIstDateStr(p[0]!.at) === day)
              .map((legs) => (
                <Press key={legs[0]!.id} legs={legs} sync={sync} guard={strategy ? undefined : openGuard(legs[0]!.group_id)} onPick={(id) => change(() => setView({ strategy: id }))} />
              ))}
          </ul>
        </section>
      ))}
      {data && data.total > 0 && (
        <div className="flex flex-wrap items-center justify-center gap-3 py-2 text-xs text-slate-300">
          Showing {data.orders.length} of {data.total}
          {data.orders.length < data.total && limit < MOST && (
            <button type="button" disabled={loading} className={QUIET_BUTTON} onClick={() => setLimit((n) => n + PAGE)}>
              Show {Math.min(PAGE, data.total - data.orders.length)} more
            </button>
          )}
          {data.orders.length < data.total && limit >= MOST && <span>Choose shorter dates to see the older ones.</span>}
        </div>
      )}
    </>
  );
}

function Tag({ money: kind }: { money: MoneyKind }) {
  return <span className={`rounded px-1.5 py-0.5 text-[11px] font-semibold ${MONEY_TONE[kind]}`}>{MONEY_NAME[kind]}</span>;
}

/** Everything sent with one press. */
function Press({ legs, sync, guard, onPick }: { legs: OrderLine[]; sync: DhanSync | null; guard?: StrategyGuard; onPick: (strategy: string) => void }) {
  const [levels, setLevels] = useState(false);
  const first = legs[0]!;
  const step = legs.find((l) => l.step)?.step;
  return (
    <li className="py-2.5">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs">
        <time dateTime={first.at} className="font-mono tabular-nums text-slate-400">
          {clock.format(new Date(first.at))}
        </time>
        <Tag money={first.money} />
        {step && <b className={STEP_TONE[step]}>{STEP_NAME[step]}</b>}
        <button type="button" title="Show only these orders" onClick={() => onPick(first.group_id)} className="min-w-0 break-words text-left font-semibold text-slate-100 hover:underline">
          {first.group_name}
        </button>
        {first.account_name && <span className="text-blue-300">Account {first.account_name}</span>}
        {first.reason && <span className="text-slate-400">{first.reason}</span>}
        {first.replayed_at && <span className="text-slate-400">at the prices of {formatIstDateTime(first.replayed_at)}</span>}
        {guard && (
          <button
            type="button"
            aria-expanded={levels}
            title="Stop loss, target and mode of this open strategy"
            onClick={() => setLevels(!levels)}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[11px] font-semibold text-slate-200 hover:border-slate-500"
          >
            <Bell className={`h-3 w-3 ${guard.alerts.length > 0 ? "text-amber-300" : ""}`} aria-hidden />
            SL, target, {modeName(guard.mode)}
          </button>
        )}
      </div>
      {levels && guard && <GuardBox guard={guard} />}
      <ul className="mt-1.5 space-y-1.5">
        {legs.map((o) => (
          <Line key={o.id} order={o} sync={sync} />
        ))}
      </ul>
    </li>
  );
}

function Line({ order: o, sync }: { order: OrderLine; sync: DhanSync | null }) {
  const label = orderSync(sync, o);
  // The label of a real order says the same, unless Dhan is not known.
  const status = label && label.status !== "UNKNOWN" ? null : statusText(o);
  const price = o.price == null ? null : Number(o.price);
  return (
    <li className="grid grid-cols-[2.75rem_1fr_auto] items-baseline gap-x-2 text-xs sm:grid-cols-[2.75rem_26rem_6rem_7rem]">
      <b className={o.side === "BUY" ? "text-emerald-400" : "text-rose-400"}>{o.side === "BUY" ? "Buy" : "Sell"}</b>
      <span className="min-w-0 text-slate-200">
        <span className="break-words">{contractName(o.contract_id)}</span>{" "}
        <span className="whitespace-nowrap text-slate-400">
          {o.quantity}
          {o.lots ? ` (${o.lots} lot${o.lots === 1 ? "" : "s"})` : ""}
        </span>
        {label && (
          <span className="mt-0.5 block">
            <SyncTag {...label} />
          </span>
        )}
        {status && (
          <span className="block text-amber-300">
            {status}
            {o.problem ? `: ${o.problem}` : ""}
          </span>
        )}
        {(o.broker_order_id || o.parts > 1) && (
          <span className="block text-[11px] text-slate-400">
            {[o.broker_order_id && `Dhan order ${o.broker_order_id}`, o.parts > 1 && `sent in ${o.parts} parts`].filter(Boolean).join(", ")}
          </span>
        )}
      </span>
      <span className="text-right tabular-nums text-slate-100">
        {price != null ? (
          <>
            ₹{price.toFixed(2)}
            <span className="block text-[11px] text-slate-400">{formatInr(price * o.filled)}</span>
          </>
        ) : o.limit_price != null ? (
          <span className="text-slate-400">limit ₹{Number(o.limit_price).toFixed(2)}</span>
        ) : (
          "--"
        )}
      </span>
      <span className="col-start-2 text-[11px] text-slate-400 sm:col-start-auto sm:text-right">
        Slippage <Slippage pct={o.slippage_pct} />
      </span>
    </li>
  );
}
