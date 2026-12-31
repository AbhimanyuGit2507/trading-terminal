"use client";

import { ListOrdered, Search, Trash2 } from "lucide-react";
import { type ReactNode, useEffect, useMemo, useState } from "react";
import { PayoffPicture } from "@/components/strategies/PayoffPicture";
import { BUTTON, CARD, Choice, FIELD, Problem, QUIET_BUTTON, errorText, money } from "@/components/ui/panel";
import { deleteStrategy, deleteStrategyRule, getIntraday, listStrategies, listStrategyRules, saveIntradayButtons } from "@/lib/api/client";
import type { IntradayPlan, StrategyResponse, StrategyRule } from "@/lib/api/types";
import { applyPreset } from "@/lib/applyPreset";
import { formatIstShort, getIstDateStr } from "@/lib/format";
import { READY_PLANS, planFromStrategy } from "@/lib/intradayPlan";
import { goTo } from "@/lib/navigation";
import { dropWarning, holdsDhanWork, isPlan, isRealMoney } from "@/lib/orders/book";
import { PRESET_LEGS, STRATEGY_PRESETS } from "@/lib/presets";
import { READY_STRATEGIES, applyReady, describeStrategy } from "@/lib/strategies";
import { type MarketView, type Shape, shapeOf, shapeOfRules, shapeOfSaved } from "@/lib/strategyShape";
import { useIntradayStore } from "@/stores/intradayStore";
import { useLabStore } from "@/stores/labStore";
import { useMarketStore } from "@/stores/marketStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { useUiStore } from "@/stores/uiStore";

const VIEWS: ReadonlyArray<{ value: "all" | MarketView; label: string }> = [
  { value: "all", label: "Any market" },
  { value: "rise", label: "Rise" },
  { value: "fall", label: "Fall" },
  { value: "quiet", label: "Quiet" },
  { value: "move", label: "Big move" },
];
const EARNS: Record<MarketView, string> = {
  rise: "Earns when it rises",
  fall: "Earns when it falls",
  quiet: "Earns when it stays quiet",
  move: "Earns on a big move",
};
const MAIN = `${BUTTON} bg-blue-600 hover:bg-blue-500`;

interface Item {
  id: string;
  name: string;
  about: string;
  shape: Shape | null;
  mine: boolean;
  state?: ReactNode;
  actions: ReactNode;
  onDelete?: () => void;
}

/** The Builder shows one strategy. What was not saved there is gone once another one opens. */
function mayLeaveBuilder(): boolean {
  const { legs, strategyId } = useStrategyStore.getState();
  if (strategyId || dropWarning(legs) || !legs.some(isPlan)) return true; // nothing unsaved, or it is asked later
  return window.confirm("The Builder holds options you have not saved. Replace them?");
}

function Card({ item, busy }: { item: Item; busy: boolean }) {
  const { shape } = item;
  return (
    <article className={`${CARD} flex flex-col`}>
      {shape ? (
        <PayoffPicture shape={shape} label={`Result at expiry of ${item.name}: ${EARNS[shape.view].toLowerCase()}`} />
      ) : (
        <div className="grid h-24 place-items-center rounded-lg bg-[#0b1120] text-[11px] text-slate-400">No options in it</div>
      )}
      <div className="mt-2 flex items-start justify-between gap-2">
        <h3 className="min-w-0 break-words text-sm font-bold text-slate-100">{item.name}</h3>
        <span className="flex shrink-0 items-center gap-1">
          {item.state}
          {item.onDelete && (
            <button type="button" disabled={busy} aria-label={`Delete ${item.name}`} onClick={item.onDelete} className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-rose-300 disabled:opacity-50">
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          )}
        </span>
      </div>
      {shape && (
        <p className="mt-0.5 text-[11px] font-semibold text-slate-300">
          {EARNS[shape.view]}. {shape.lossLimited ? "The loss has a limit." : <span className="text-amber-300">The loss has no limit.</span>}
        </p>
      )}
      <p className="mt-1 flex-1 break-words text-xs leading-relaxed text-slate-400">{item.about}</p>
      <div className="mt-3 flex flex-wrap gap-2">{item.actions}</div>
    </article>
  );
}

function Section({ title, about, items, busy, empty }: { title: string; about: string; items: Item[]; busy: boolean; empty?: ReactNode }) {
  if (items.length === 0 && !empty) return null;
  return (
    <section aria-label={title}>
      <h2 className="text-sm font-bold text-slate-100">
        {title} <span className="font-normal text-slate-400">{items.length > 0 && items.length}</span>
      </h2>
      <p className="mt-0.5 text-xs text-slate-400">{about}</p>
      {items.length > 0 ? (
        <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {items.map((item) => (
            <Card key={item.id} item={item} busy={busy} />
          ))}
        </div>
      ) : (
        <div className={`${CARD} mt-2 text-xs text-slate-300`}>{empty}</div>
      )}
    </section>
  );
}

const Badge = ({ tone, children }: { tone: string; children: ReactNode }) => (
  <span className={`shrink-0 whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-semibold ${tone}`}>{children}</span>
);

function stateOf(saved: StrategyResponse): ReactNode {
  const placed = saved.legs.filter((l) => l.status === "OPEN" && (l.placed_mode || l.pending_action));
  const today = getIstDateStr();
  if (placed.some((l) => l.expiry >= today)) {
    const real = placed.some((l) => isRealMoney(l.placed_mode));
    return <Badge tone={real ? "bg-rose-600/25 text-rose-200" : "bg-blue-600/25 text-blue-200"}>{real ? "Open, real" : "Open"}</Badge>;
  }
  if (saved.legs.length === 0 && saved.closed_legs.length > 0) {
    return <Badge tone="bg-slate-800 text-slate-200">Closed {money(Number(saved.realized_pnl))}</Badge>;
  }
  if (saved.legs.length > 0 && saved.legs.every((l) => l.expiry < today)) return <Badge tone="bg-slate-800 text-slate-300">Expired</Badge>;
  return null;
}

function legsText(saved: StrategyResponse): string {
  const list = saved.legs.length > 0 ? saved.legs.map((l) => ({ ...l, n: l.lots })) : saved.closed_legs.map((l) => ({ ...l, n: l.lots_closed }));
  const first = list.slice(0, 4).map((l) => `${l.side === "BUY" ? "buy" : "sell"} ${l.option_type === "FUT" ? "future" : `${l.strike} ${l.option_type}`}${l.n > 1 ? ` × ${l.n}` : ""}`);
  return [...first, ...(list.length > 4 ? [`${list.length - 4} more`] : [])].join(", ");
}

/** All strategies, your own and the ready-made ones, each with the form of its result. */
export function StrategiesPanel() {
  const symbol = useMarketStore((s) => s.symbol);
  const hasChain = useMarketStore((s) => s.spot > 0 && s.strikes.length > 0);
  const instruments = useMarketStore((s) => s.instruments);
  const active = useIntradayStore((s) => s.data?.buttons.active ?? null);
  const say = useStrategyStore((s) => s.setLastExecutionNotice);
  const [saved, setSaved] = useState<StrategyResponse[] | null>(null);
  const [rules, setRules] = useState<StrategyRule[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [view, setView] = useState<"all" | MarketView>("all");
  const [whose, setWhose] = useState<"all" | "mine" | "ready">("all");
  const [search, setSearch] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let gone = false;
    const failed = (what: string) => (err: unknown) => !gone && setProblem(`${what} could not be loaded: ${errorText(err)}`);
    listStrategies().then((all) => !gone && setSaved(all), failed("Your saved strategies"));
    listStrategyRules().then((all) => !gone && setRules(all), failed("Your tested strategies"));
    void useIntradayStore.getState().load();
    return () => {
      gone = true;
    };
  }, []);

  const act = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setProblem(null);
    try {
      await action();
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const useOnIntraday = (plan: IntradayPlan) =>
    act(async () => {
      const { buttons } = await getIntraday();
      const known = buttons.plans.some((p) => p.id === plan.id); // keeps the links chosen before
      if (buttons.active !== plan.id) {
        if (!window.confirm(`From now on UP, DOWN and SIDEWAYS trade "${plan.name}". Nothing is ordered now. Go on?`)) return;
        const next = { id: plan.id, name: plan.name, legs: plan.legs };
        const stored = await saveIntradayButtons({ ...buttons, active: plan.id, plans: known ? buttons.plans : [...buttons.plans, next] });
        useIntradayStore.getState().saved({ buttons: stored });
      }
      await goTo("intraday");
    });

  const onIntraday = (id: string, plan: () => IntradayPlan | null, main = false) => (
    <button
      type="button"
      disabled={busy}
      className={main ? MAIN : QUIET_BUTTON}
      onClick={() => {
        const made = plan();
        if (made) void useOnIntraday(made);
      }}
    >
      {active === id ? "On the Intraday buttons" : "Use on Intraday"}
    </button>
  );

  const openSaved = (s: StrategyResponse) =>
    act(async () => {
      const { legs, strategyId, openSavedStrategy } = useStrategyStore.getState();
      const warning = s.id !== strategyId && !holdsDhanWork(legs) ? dropWarning(legs) : null;
      if (warning ? !window.confirm(warning) : !mayLeaveBuilder()) return;
      if (await openSavedStrategy(s.id)) await goTo("builder");
    });

  const removeSaved = (s: StrategyResponse) => {
    if (holdsDhanWork(s.legs)) return setProblem(`"${s.name}" holds a position at Dhan. Exit it before deleting.`);
    const open = dropWarning(s.legs) ? " Its open paper trade is deleted with it." : "";
    if (!window.confirm(`Delete "${s.name}"?${open} This can't be undone.`)) return;
    void act(async () => {
      await deleteStrategy(s.id);
      if (useStrategyStore.getState().strategyId === s.id) useStrategyStore.setState({ strategyId: null, savedOriginName: "" });
      setSaved((all) => (all ?? []).filter((x) => x.id !== s.id));
    });
  };

  const mine: Item[] = useMemo(
    () => (saved ?? []).map((s) => ({ id: s.id, name: s.name, about: `${s.symbol}: ${legsText(s) || "empty"}. Changed ${formatIstShort(s.updated_at)}.`, shape: shapeOfSaved(s), mine: true, state: stateOf(s), actions: null })),
    [saved]
  );
  const tested: Item[] = useMemo(
    () =>
      (rules ?? []).map((r) => ({
        id: r.id,
        name: r.name,
        about: `${r.request.symbol}. ${describeStrategy(r.request).join(" ")}`,
        shape: shapeOfRules(r.request),
        mine: true,
        state: r.paper ? <Badge tone="bg-emerald-600/25 text-emerald-200">Trading on paper</Badge> : null,
        actions: null,
      })),
    [rules]
  );
  const ready = useMemo(
    () => ({
      presets: STRATEGY_PRESETS.map((p) => ({ ...p, shape: shapeOf(PRESET_LEGS[p.key]) })),
      plans: READY_PLANS.map((p) => ({ ...p, shape: shapeOf(p.legs) })),
      tests: READY_STRATEGIES.map((r) => ({ ...r, shape: shapeOfRules(applyReady(r, useLabStore.getState().request)) })),
    }),
    []
  );

  const words = search.trim().toLowerCase();
  const fits = (item: Item) =>
    (view === "all" || item.shape?.view === view) &&
    (whose === "all" || item.mine === (whose === "mine")) &&
    (!words || `${item.name} ${item.about}`.toLowerCase().includes(words));

  const sections = {
    mine: mine.filter(fits).map((item) => {
      const s = saved!.find((x) => x.id === item.id)!;
      return {
        ...item,
        onDelete: () => removeSaved(s),
        actions: (
          <>
            <button type="button" disabled={busy} className={MAIN} onClick={() => void openSaved(s)}>
              Open
            </button>
            {onIntraday(s.id, () => {
              const made = planFromStrategy(s, instruments.find((i) => i.symbol === s.symbol)?.strike_step ?? 0);
              if (!made.plan) setProblem(`"${s.name}" can't be used on the Intraday page. ${made.note}`);
              else if (made.note) say(made.note);
              return made.plan;
            })}
            <button
              type="button"
              className={QUIET_BUTTON}
              onClick={() => {
                useUiStore.getState().setOrdersView({ tab: "orders", strategy: s.id });
                void goTo("orders");
              }}
            >
              <ListOrdered className="h-3.5 w-3.5" />
              Orders
            </button>
          </>
        ),
      };
    }),
    tested: tested.filter(fits).map((item) => {
      const r = rules!.find((x) => x.id === item.id)!;
      return {
        ...item,
        onDelete: () => {
          if (!window.confirm(`Delete "${r.name}" with all its paper trades and notes?`)) return;
          void act(async () => {
            await deleteStrategyRule(r.id);
            setRules((all) => (all ?? []).filter((x) => x.id !== r.id));
          });
        },
        actions: (
          <>
            <button
              type="button"
              className={MAIN}
              onClick={() => {
                useLabStore.getState().open(r.name, r.request);
                void goTo("backtest");
              }}
            >
              Open in Backtest
            </button>
            <button type="button" className={QUIET_BUTTON} onClick={() => void goTo("automation")}>
              Paper trading
            </button>
          </>
        ),
      };
    }),
    presets: ready.presets
      .map((p): Item => ({
        id: p.key,
        name: p.label,
        about: p.about,
        shape: p.shape,
        mine: false,
        actions: (
          <button
            type="button"
            disabled={busy || !hasChain}
            title={hasChain ? undefined : "There are no option prices right now"}
            className={MAIN}
            onClick={() => void act(async () => mayLeaveBuilder() && (await applyPreset(p.key, p.label)) && (await goTo("builder")))}
          >
            Build it on {symbol}
          </button>
        ),
      }))
      .filter(fits),
    plans: ready.plans
      .map((p): Item => ({ id: p.id, name: p.name, about: p.about, shape: p.shape, mine: false, actions: onIntraday(p.id, () => p, true) }))
      .filter(fits),
    tests: ready.tests
      .map((r): Item => ({
        id: r.id,
        name: r.name,
        about: `${r.idea} ${r.risk}`,
        shape: r.shape,
        mine: false,
        actions: (
          <button
            type="button"
            className={MAIN}
            onClick={() => {
              const lab = useLabStore.getState();
              lab.patch(applyReady(r, lab.request));
              useLabStore.setState({ name: r.name, result: null, tested: null });
              void goTo("backtest");
            }}
          >
            Test on past prices
          </button>
        ),
      }))
      .filter(fits),
  };
  const nothing = Object.values(sections).every((s) => s.length === 0);
  const unfiltered = view === "all" && !words;

  return (
    <div className="mx-auto max-w-7xl space-y-4">
      <section className={`${CARD} space-y-2`}>
        <h1 className="text-base font-bold text-slate-100">Strategies</h1>
        <p className="text-xs text-slate-300">
          The picture shows the result at expiry: <span className="text-emerald-400">green above the line is profit</span>,{" "}
          <span className="text-rose-400">red below it is loss</span>. Left is a fall, right a rise. Opening a strategy never places an order.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Choice label="What do you expect from the market?" options={VIEWS} value={view} onChange={setView} />
          <Choice
            label="Whose strategies"
            options={[{ value: "all", label: "All" }, { value: "mine", label: "My own" }, { value: "ready", label: "Ready-made" }] as const}
            value={whose}
            onChange={setWhose}
          />
          <label className="relative min-w-40 flex-1 sm:max-w-64">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
            <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find by name" aria-label="Find a strategy" className={`${FIELD} w-full py-2 pl-7`} />
          </label>
        </div>
        <Problem text={problem} />
      </section>

      {whose !== "ready" && (
        <Section
          title="My strategies"
          about="Saved in the Builder."
          items={sections.mine}
          busy={busy}
          empty={
            !unfiltered || (saved === null && problem) ? undefined : saved === null ? (
              "Loading…"
            ) : (
              <span className="flex flex-wrap items-center gap-3">
                Nothing saved yet. Build one, give it a name and press Save.
                <button type="button" className={QUIET_BUTTON} onClick={() => void goTo("builder")}>
                  Go to the Builder
                </button>
              </span>
            )
          }
        />
      )}
      <Section title="My tested strategies" about="Saved from the Backtest page, with fixed times and stops. They trade only with play money." items={sections.tested} busy={busy} />
      <Section title="Ready-made" about="Built at the prices now. Change anything in the Builder before you place it." items={sections.presets} busy={busy} />
      <Section title="For the Intraday buttons" about="UP and DOWN trade one half of it, SIDEWAYS all of it." items={sections.plans} busy={busy} />
      <Section title="To test on past prices" about="Fixed rules for a whole day. A dashed line is the trade after a fall, when it differs from the one after a rise." items={sections.tests} busy={busy} />
      {nothing && !(whose !== "ready" && unfiltered) && <p className={`${CARD} text-xs text-slate-300`}>No strategy fits. Choose All, or clear the search.</p>}
    </div>
  );
}
