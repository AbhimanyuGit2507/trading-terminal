"use client";

import { Download } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { BASE, CATEGORY, Chart, GRID, INK, POSITIVE } from "@/components/automation/charts";
import { RulesForm } from "@/components/journal/RulesForm";
import { BUTTON, CARD, Choice, errorText, Fact, FIELD, money, Problem, QUIET_BUTTON, TH } from "@/components/ui/panel";
import { getFillQuality, getJournal, getRules, saveJournalNote, saveRules, syncTrades } from "@/lib/api/client";
import type { DisciplineRules, DisciplineState, FillQuality, Journal, TradeBookName } from "@/lib/api/types";
import { formatInr, formatIstDateTime, formatIstShort, formatSignedInr } from "@/lib/format";
import { calendarWeeks, habitSentence, NO_RULES, tradeName, withHabitRule, worstHabit } from "@/lib/journal";

const PERIODS = [
  { value: 30, label: "30 days" },
  { value: 90, label: "90 days" },
  { value: 365, label: "1 year" },
  { value: 1095, label: "3 years" },
] as const;
const BOOKS = [
  { value: "LIVE", label: "Dhan account" },
  { value: "PAPER", label: "Paper" },
] as const;
const SHOWN = 25;

function held(minutes: number | null): string {
  if (minutes === null) return "none";
  if (minutes < 90) return `${minutes} min`;
  return minutes < 2880 ? `${Math.round(minutes / 60)} hours` : `${Math.round(minutes / 1440)} days`;
}

function Calendar({ journal, onPick }: { journal: Journal; onPick: (day: string) => void }) {
  const weeks = calendarWeeks(journal, 13);
  const most = Math.max(1, ...journal.days.map((d) => Math.abs(d.net)));
  const noted = new Set(journal.notes.map((n) => n.day));
  return (
    <div>
      <div className="grid grid-flow-col grid-rows-5 gap-1">
        {weeks.flat().map((cell, i) =>
          cell === null ? (
            <span key={i} />
          ) : (
            <button
              key={cell.day}
              type="button"
              onClick={() => onPick(cell.day)}
              aria-label={`${cell.day}: ${cell.net === null ? "no closed trades" : `${formatSignedInr(cell.net, 0)}, ${cell.trades} trades`}`}
              title={`${cell.day}: ${cell.net === null ? "no closed trades" : `${formatSignedInr(cell.net, 0)}, ${cell.trades} trades`}`}
              className="relative h-7 min-w-0 rounded border border-slate-800 hover:border-slate-400"
              style={{
                backgroundColor:
                  cell.net === null
                    ? "#0f172a"
                    : `rgba(${cell.net >= 0 ? "57,135,229" : "217,89,38"},${0.25 + 0.75 * Math.sqrt(Math.abs(cell.net) / most)})`,
              }}
            >
              {noted.has(cell.day) && <span className="absolute right-0.5 top-0.5 h-1 w-1 rounded-full bg-white" />}
            </button>
          )
        )}
      </div>
      <p className="mt-1 text-[11px] text-slate-400">
        The last 13 weeks, Monday to Friday. Blue days made money, orange days lost it. Press a day to write a note.
      </p>
    </div>
  );
}

function DayNote({ day, note, onSaved }: { day: string; note: string; onSaved: () => void }) {
  const [text, setText] = useState(note);
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    try {
      await saveJournalNote(day, text);
      setError(null);
      onSaved();
    } catch (err) {
      setError(errorText(err));
    }
  };
  return (
    <div className="mt-2">
      <label className="block text-xs font-semibold text-slate-200">
        Note for {day}
        <textarea
          value={text}
          maxLength={4000}
          rows={3}
          onChange={(e) => setText(e.target.value)}
          placeholder="What was the plan? Did you follow it?"
          className={`${FIELD} mt-1 w-full font-normal`}
        />
      </label>
      <button type="button" disabled={text === note} onClick={() => void save()} className={`${QUIET_BUTTON} mt-1`}>
        Save note
      </button>
      <Problem text={error} />
    </div>
  );
}

export function JournalPanel() {
  const [book, setBook] = useState<TradeBookName>("LIVE");
  const [days, setDays] = useState(90);
  const [journal, setJournal] = useState<Journal | null>(null);
  const [fills, setFills] = useState<FillQuality | null>(null);
  const [rules, setRules] = useState<DisciplineState | null>(null);
  const [draft, setDraft] = useState<DisciplineRules>(NO_RULES);
  const [error, setError] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [syncNote, setSyncNote] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);

  const asked = useRef(0);
  const load = useCallback(async () => {
    const mine = ++asked.current; // a slow answer for the other book must not land under this one
    try {
      const [j, f] = await Promise.all([getJournal(book, days), getFillQuality(days)]);
      if (mine !== asked.current) return;
      setJournal(j);
      setFills(f);
      setError(null);
    } catch (err) {
      if (mine === asked.current) setError(errorText(err));
    }
  }, [book, days]);
  useEffect(() => {
    setJournal(null);
    void load();
  }, [load]);
  useEffect(() => {
    getRules()
      .then((state) => {
        setRules(state);
        setDraft(state.from_tomorrow ?? state.rules);
      })
      .catch((err) => setError(errorText(err)));
  }, []);

  const sync = async () => {
    setSyncing(true);
    setSyncNote(null);
    try {
      const res = await syncTrades(days);
      setSyncNote(`${res.new_trades} new fills copied from Dhan.`);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSyncing(false);
    }
  };

  const summary = journal?.summary;
  const worst = journal ? worstHabit(journal.habits) : null;
  let running = 0;
  const curve = journal?.days.map((d) => ({ day: d.day, total: Math.round((running += d.net)) })) ?? [];

  return (
    <div className="mx-auto max-w-6xl space-y-3">
      <div className={`${CARD} flex flex-wrap items-center justify-between gap-3`}>
        <div className="min-w-0 flex-1 basis-64">
          <h2 className="text-sm font-bold text-slate-100">Journal</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            {book === "PAPER"
              ? "Your paper trades in this app."
              : journal?.synced_at
                ? `Futures and options trades from your Dhan account since ${journal.synced_from}. Last checked ${formatIstDateTime(journal.synced_at)}.`
                : "Copy your trade history from Dhan to start. This only reads; it can't place orders."}
            {journal && journal.ignored_trades > 0 && ` ${journal.ignored_trades} share and stock option fills are left out.`}
            {journal && (journal.unreadable_trades ?? 0) > 0 &&
              ` ${journal.unreadable_trades} fills came without contract details and are missing here.`}
          </p>
          {syncNote && <p className="text-xs text-emerald-400">{syncNote}</p>}
          <Problem text={error} />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Choice label="Which trades" options={BOOKS} value={book} onChange={setBook} />
          <Choice label="Period" options={PERIODS} value={days} onChange={setDays} />
          {book === "LIVE" && (
            <button type="button" disabled={syncing} onClick={() => void sync()} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
              <Download className="h-3.5 w-3.5" />
              {syncing ? "Copying…" : "Get trades from Dhan"}
            </button>
          )}
        </div>
      </div>

      {journal && summary && (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
            <Fact label="Result after charges" value={money(summary.net)} note={`${summary.trades} closed trades`} />
            <Fact label="Won" value={summary.trades ? `${Math.round((100 * summary.won) / summary.trades)}%` : "none"} note={`${summary.won} of ${summary.trades}`} />
            <Fact label="Average win" value={summary.average_win === null ? "none" : formatInr(summary.average_win)} note={`held ${held(summary.winners_held_min)}`} />
            <Fact label="Average loss" value={summary.average_loss === null ? "none" : formatInr(-summary.average_loss)} note={`held ${held(summary.losers_held_min)}`} />
            <Fact label="Charges" value={formatInr(summary.charges)} note={`before them ${formatSignedInr(summary.gross, 0)}`} />
            <Fact label="Deepest fall" value={formatInr(summary.worst_fall)} note="from a high point" />
          </div>
          {summary.unknown_trades > 0 && (
            <p className="text-xs text-amber-300">
              {summary.unknown_trades} trade{summary.unknown_trades === 1 ? " was" : "s were"} held to expiry, and the
              closing price that decides the result is not stored, so {summary.unknown_trades === 1 ? "it is" : "they are"} not counted.
              NIFTY closes come from the download under Automation. Stock closes come every evening. Other indices are not covered yet.
            </p>
          )}

          <div className="grid gap-3 lg:grid-cols-2">
            <section className={CARD}>
              <h3 className="text-sm font-bold text-slate-100">What your habits cost</h3>
              <p className="mt-0.5 text-xs text-slate-400">
                {worst
                  ? `Start here: ${worst.title.toLowerCase()} cost you ${formatInr(-worst.net)}.`
                  : "Worked out from your own trades. One trade can show more than one habit."}
              </p>
              <ul className="mt-2 divide-y divide-slate-800">
                {journal.habits.map((h) => (
                  <li key={h.key} className="flex items-start justify-between gap-3 py-2">
                    <div className="min-w-0">
                      <div className="text-xs font-semibold text-slate-100">{h.title}</div>
                      <div className="text-[11px] text-slate-400">{h.detail}</div>
                      <div className="text-[11px] text-slate-300">{habitSentence(h)}</div>
                      {rules && h.net < 0 && Object.keys(h.rule).length > 0 && (
                        <button
                          type="button"
                          onClick={() => {
                            setDraft(withHabitRule(draft, h));
                            document.getElementById("journal-rules")?.scrollIntoView({ behavior: "smooth" });
                          }}
                          className="mt-1 text-[11px] font-semibold text-blue-300 underline"
                        >
                          Add a rule against this
                        </button>
                      )}
                    </div>
                    <div className="shrink-0 text-sm font-bold">{money(h.net)}</div>
                  </li>
                ))}
              </ul>
              {journal.habits.length === 0 && (
                <p className="mt-2 text-xs text-slate-400">Nothing to show for this period yet.</p>
              )}
            </section>

            <section id="journal-rules" className={CARD}>
              <h3 className="mb-2 text-sm font-bold text-slate-100">Your trading rules</h3>
              {rules && (
                <RulesForm
                  draft={draft}
                  state={rules}
                  book={book}
                  days={days}
                  onChange={setDraft}
                  onSave={async (wanted) => {
                    const state = await saveRules(wanted);
                    setRules(state);
                    setDraft(state.from_tomorrow ?? state.rules);
                  }}
                />
              )}
            </section>

            <section className={CARD}>
              <h3 className="text-sm font-bold text-slate-100">Result over time</h3>
              {curve.length > 1 ? (
                <Chart
                  label="Running result after charges, day by day"
                  option={{
                    ...BASE,
                    xAxis: { ...CATEGORY, boundaryGap: false, data: curve.map((p) => p.day) },
                    yAxis: {
                      type: "value",
                      axisLabel: { color: INK, fontSize: 10, formatter: (v: number) => `${v / 1000}k` },
                      splitLine: { lineStyle: { color: GRID } },
                    },
                    series: [
                      {
                        name: "Result so far",
                        type: "line",
                        showSymbol: false,
                        lineStyle: { color: POSITIVE, width: 2 },
                        itemStyle: { color: POSITIVE },
                        tooltip: { valueFormatter: (v: unknown) => formatInr(Number(v)) },
                        data: curve.map((p) => p.total),
                      },
                    ],
                  }}
                />
              ) : (
                <p className="mt-2 text-xs text-slate-400">The line appears once trades have closed on two days.</p>
              )}
              {journal.time_of_day.length > 0 && (
                <table className="mt-2 w-full text-left text-xs tabular-nums">
                  <thead className="text-[11px] text-slate-400">
                    <tr>
                      <th className={TH}>Opened</th>
                      <th className={`${TH} text-right`}>Trades</th>
                      <th className={`${TH} text-right`}>Won</th>
                      <th className={`${TH} text-right`}>Result</th>
                    </tr>
                  </thead>
                  <tbody>
                    {journal.time_of_day.map((t) => (
                      <tr key={t.label} className="border-t border-slate-800">
                        <td className="px-2 py-1.5">{t.label}</td>
                        <td className="px-2 py-1.5 text-right">{t.trades}</td>
                        <td className="px-2 py-1.5 text-right">{t.won}</td>
                        <td className="px-2 py-1.5 text-right">{money(t.net)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>

            <section className={CARD}>
              <h3 className="mb-2 text-sm font-bold text-slate-100">Calendar and notes</h3>
              <Calendar journal={journal} onPick={setPicked} />
              {picked && (
                <DayNote
                  key={picked}
                  day={picked}
                  note={journal.notes.find((n) => n.day === picked)?.note ?? ""}
                  onSaved={() => void load()}
                />
              )}
            </section>
          </div>

          {book === "LIVE" && fills && (
            <section className={CARD}>
              <h3 className="text-sm font-bold text-slate-100">Real fills against what the tests assume</h3>
              {fills.overall === null ? (
                <p className="mt-1 text-xs text-slate-400">
                  Each live order placed here is compared with the market at that moment. Nothing to compare yet.
                </p>
              ) : (
                <>
                  <p className="mt-1 text-xs text-slate-300">
                    Your fills cost {formatInr(fills.overall.real_cost)} against the middle price. The tests assume{" "}
                    {formatInr(fills.overall.assumed_cost)} for the same orders.
                    {!fills.enough && " Too few fills to judge yet."}
                  </p>
                  <div className="mt-2 overflow-x-auto">
                    <table className="w-full text-left text-xs tabular-nums">
                      <thead className="text-[11px] text-slate-400">
                        <tr>
                          <th className={TH}>Fills</th>
                          <th className={`${TH} text-right`}>Count</th>
                          <th className={`${TH} text-right`}>Real, points</th>
                          <th className={`${TH} text-right`}>Assumed, points</th>
                        </tr>
                      </thead>
                      <tbody>
                        {[fills.overall, ...fills.groups].map((g) => (
                          <tr key={g.label} className="border-t border-slate-800">
                            <td className="px-2 py-1.5">{g.label}</td>
                            <td className="px-2 py-1.5 text-right">{g.fills}</td>
                            <td className="px-2 py-1.5 text-right">{g.real_points.toFixed(2)}</td>
                            <td className="px-2 py-1.5 text-right">{g.assumed_points.toFixed(2)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </section>
          )}

          <section className={CARD}>
            <h3 className="text-sm font-bold text-slate-100">Trades</h3>
            {journal.trades.length === 0 ? (
              <p className="mt-1 text-xs text-slate-400">No trades in this period.</p>
            ) : (
              <div className="mt-1 overflow-x-auto">
                <table className="w-full text-left text-xs tabular-nums">
                  <thead className="text-[11px] text-slate-400">
                    <tr>
                      <th className={TH}>Opened</th>
                      <th className={TH}>Trade</th>
                      <th className={`${TH} text-right`}>Lots</th>
                      <th className={TH}>Habits</th>
                      <th className={`${TH} text-right`}>Result</th>
                    </tr>
                  </thead>
                  <tbody>
                    {journal.trades.slice(0, showAll ? undefined : SHOWN).map((t, i) => (
                      <tr key={`${t.opened_at}-${i}`} className="border-t border-slate-800 align-top">
                        <td className="whitespace-nowrap px-2 py-1.5 text-slate-300">{formatIstShort(t.opened_at)}</td>
                        <td className="min-w-48 px-2 py-1.5">{tradeName(t)}</td>
                        <td className="px-2 py-1.5 text-right">{t.lots}</td>
                        <td className="px-2 py-1.5 text-[11px] text-slate-400">
                          {t.habits.map((k) => journal.habits.find((h) => h.key === k)?.title ?? "").filter(Boolean).join(", ")}
                        </td>
                        <td className="whitespace-nowrap px-2 py-1.5 text-right font-semibold">
                          {t.status === "CLOSED" ? money(t.net) : t.status === "OPEN" ? "Open" : "Not known"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {!showAll && journal.trades.length > SHOWN && (
                  <button type="button" onClick={() => setShowAll(true)} className={`${QUIET_BUTTON} mt-2`}>
                    Show all {journal.trades.length}
                  </button>
                )}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
