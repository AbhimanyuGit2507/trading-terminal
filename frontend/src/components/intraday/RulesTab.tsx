"use client";

import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { BUTTON, CARD, FIELD, NumberBox, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import { saveIntradayRules } from "@/lib/api/client";
import type { IntradayRule, IntradayRules } from "@/lib/api/types";
import { RULE_DAYS, RULE_KINDS, exitRange, ruleText } from "@/lib/intraday";
import { useIntradayStore } from "@/stores/intradayStore";

const LABEL = "text-[11px] font-semibold text-slate-400";
type Kind = IntradayRule["kind"];

const fresh = (kind: Kind): IntradayRule => ({
  id: crypto.randomUUID(),
  kind,
  on: true,
  days: "ALL",
  unit: "INR",
  time: RULE_KINDS[kind].needs === "time" ? "15:00" : null,
  value: null,
});

function RuleForm({ start, busy, isNew, onSave, onCancel }: {
  start: IntradayRule;
  busy: boolean;
  isNew: boolean;
  onSave: (rule: IntradayRule) => void;
  onCancel: () => void;
}) {
  const [rule, setRule] = useState(start);
  const about = RULE_KINDS[rule.kind];
  return (
    <form
      aria-label={isNew ? "New rule" : `Change ${about.label}`}
      onSubmit={(e) => {
        e.preventDefault();
        onSave(rule);
      }}
      className="rounded-lg border border-slate-700 bg-slate-900 p-3"
    >
      <div className="flex flex-wrap items-end gap-3">
        <label className={LABEL}>
          Rule
          <select
            aria-label="Rule"
            className={`${FIELD} mt-1 block py-2`}
            value={rule.kind}
            disabled={!isNew}
            onChange={(e) => setRule({ ...fresh(e.target.value as Kind), id: rule.id })}
          >
            {(Object.keys(RULE_KINDS) as Kind[]).map((k) => (
              <option key={k} value={k}>
                {RULE_KINDS[k].label}
              </option>
            ))}
          </select>
        </label>
        {about.needs === "time" ? (
          <>
            <label className={LABEL}>
              Time
              <input
                type="time"
                required
                {...exitRange(rule.kind === "CLOSE_AT" && rule.days === "EXPIRY")}
                value={rule.time ?? ""}
                onChange={(e) => setRule({ ...rule, time: e.target.value })}
                className={`${FIELD} mt-1 block`}
              />
            </label>
            <label className={LABEL}>
              On
              <select
                aria-label="On"
                className={`${FIELD} mt-1 block py-2`}
                value={rule.days}
                onChange={(e) => setRule({ ...rule, days: e.target.value as IntradayRule["days"] })}
              >
                {Object.entries(RULE_DAYS).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </>
        ) : (
          <label className={LABEL}>
            {about.needs === "count" ? "Trades" : "Amount"}
            <span className="mt-1 flex gap-1">
              <NumberBox
                required
                min={1}
                step={about.needs === "count" ? 1 : "any"}
                value={rule.value}
                onChange={(value) => setRule({ ...rule, value })}
                className={`${FIELD} w-28 py-2`}
              />
              {rule.kind.startsWith("SET_") && (
                <select
                  aria-label="Counted in"
                  className={FIELD}
                  value={rule.unit}
                  onChange={(e) => setRule({ ...rule, unit: e.target.value as IntradayRule["unit"] })}
                >
                  <option value="INR">₹</option>
                  <option value="PCT">% of the premium</option>
                </select>
              )}
            </span>
          </label>
        )}
        <button type="submit" disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          {isNew ? "Add rule" : "Save"}
        </button>
        <button type="button" onClick={onCancel} className={QUIET_BUTTON}>
          Cancel
        </button>
      </div>
      <p className="mt-2 text-[11px] text-slate-400">{about.about}</p>
    </form>
  );
}

export function RulesTab({ book }: { book: IntradayRules }) {
  const saved = useIntradayStore((s) => s.saved);
  const [editing, setEditing] = useState<string | null>(null); // a rule's id, or "new"
  const [draft, setDraft] = useState<IntradayRule | null>(null);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const save = async (next: IntradayRules) => {
    setBusy(true);
    setProblem(null);
    try {
      saved({ rules: await saveIntradayRules(next) });
      setEditing(null);
      setAsking(false);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const change = (rule: IntradayRule) => void save({ ...book, rules: book.rules.map((r) => (r.id === rule.id ? rule : r)) });

  return (
    <section className={`${CARD} mx-auto max-w-3xl`} aria-label="Rules">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-bold text-slate-100">Rules for trades from this page</h2>
        <button
          type="button"
          disabled={busy || editing === "new"}
          className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}
          onClick={() => {
            setDraft(fresh("CLOSE_AT"));
            setEditing("new");
          }}
        >
          <Plus className="h-3.5 w-3.5" /> Add rule
        </button>
      </div>

      {editing === "new" && draft && (
        <div className="mt-3">
          <RuleForm start={draft} busy={busy} isNew onCancel={() => setEditing(null)} onSave={(rule) => void save({ ...book, rules: [...book.rules, rule] })} />
        </div>
      )}
      <Problem text={problem} />

      {book.rules.length === 0 ? (
        <p className="mt-3 text-xs text-amber-300">There are no rules, so nothing closes by itself.</p>
      ) : (
        <ul className="mt-2 divide-y divide-slate-800">
          {book.rules.map((rule) => (
            <li key={rule.id} className="py-2">
              {editing === rule.id ? (
                <RuleForm start={rule} busy={busy} isNew={false} onSave={change} onCancel={() => setEditing(null)} />
              ) : (
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <label className="flex min-h-10 min-w-0 flex-1 cursor-pointer items-center gap-3">
                    <input
                      type="checkbox"
                      className="h-4 w-4 shrink-0 accent-blue-500"
                      aria-label={`${RULE_KINDS[rule.kind].label}, ${ruleText(rule)}`}
                      checked={rule.on !== false}
                      disabled={busy}
                      onChange={(e) => change({ ...rule, on: e.target.checked })}
                    />
                    <span className={rule.on === false ? "opacity-50" : ""}>
                      <span className="block text-xs text-slate-300">{RULE_KINDS[rule.kind].label}</span>
                      <span className="block text-sm font-bold text-slate-100">{ruleText(rule)}</span>
                    </span>
                  </label>
                  <button type="button" disabled={busy} className={QUIET_BUTTON} onClick={() => setEditing(rule.id)}>
                    Change
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`Delete ${RULE_KINDS[rule.kind].label}, ${ruleText(rule)}`}
                    className={QUIET_BUTTON}
                    onClick={() => void save({ ...book, rules: book.rules.filter((r) => r.id !== rule.id) })}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      <div className="mt-3 rounded-lg border border-slate-800 bg-slate-900/60 p-3">
        <label className="flex min-h-9 cursor-pointer items-center gap-2 text-sm font-semibold text-slate-100">
          <input
            type="checkbox"
            className="h-4 w-4 accent-rose-500"
            checked={book.real}
            disabled={busy}
            onChange={(e) => (e.target.checked ? setAsking(true) : void save({ ...book, real: false }))}
          />
          Use these rules for real money too
        </label>
        {asking && !book.real && (
          <div role="alert" className="mt-2 rounded-lg border border-rose-500/50 bg-rose-950/40 p-3 text-xs text-slate-100">
            For real trades you open after this, the app sends real exit orders by itself at these times and amounts.
            <div className="mt-2 flex gap-2">
              <button type="button" disabled={busy} className={`${BUTTON} bg-rose-600 hover:bg-rose-500`} onClick={() => void save({ ...book, real: true })}>
                Yes, use them for real money
              </button>
              <button type="button" className={QUIET_BUTTON} onClick={() => setAsking(false)}>
                Cancel
              </button>
            </div>
          </div>
        )}
        <p className="mt-1 text-[11px] text-slate-400">
          {book.real
            ? "Real trades close by these rules. The app's server sends the exits, not Dhan: if the server or the internet fails, nothing closes, so look at it now and then."
            : "Now only paper trades close by themselves. “No new trades after” and “Most trades in a day” hold for real money in any case."}
        </p>
      </div>
      <p className="mt-2 text-[11px] text-slate-400">
        A trade that is already open keeps its closing time; you can change it at the trade itself. Loss and profit rules count at
        once. All amounts are before charges, and a fast market can fill at a worse price.
      </p>
    </section>
  );
}
