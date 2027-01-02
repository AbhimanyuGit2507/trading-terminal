"use client";

import { Check, Trash2, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import { SyncTag } from "@/components/ui/SyncTag";
import { Window } from "@/components/ui/Window";
import { BUTTON, FIELD, Problem, QUIET_BUTTON, errorText } from "@/components/ui/panel";
import type { GuardAlert, GuardLeg, GuardMode, StrategyGuard } from "@/lib/api/types";
import { contractSync } from "@/lib/dhanSync";
import { contractName, formatInr } from "@/lib/format";
import { LEVEL_NAME, type LevelKind, MODES, levelText, modeName } from "@/lib/guards";
import { useGuardStore } from "@/stores/guardStore";
import { useDhanSync } from "@/stores/syncStore";

const ICON = "inline-flex h-7 w-7 items-center justify-center rounded border disabled:opacity-50";
const TONE: Record<LevelKind, string> = { stop: "text-rose-300", target: "text-emerald-300" };

/** The mode of a strategy. Changing it asks first, because it decides what happens to your money. */
export function ModeChip({ guard }: { guard: StrategyGuard }) {
  const [wanted, setWanted] = useState<GuardMode | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const save = useGuardStore((s) => s.save);
  const allowed = useGuardStore((s) => s.state?.automatic_real ?? false);

  const change = async () => {
    setBusy(true);
    setProblem(null);
    try {
      await save(guard.strategy_id, { mode: wanted!, confirmed: true });
      setWanted(null);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const close = () => {
    setWanted(null);
    setProblem(null);
  };

  return (
    <>
      <select
        aria-label={`Mode of ${guard.name}`}
        title={MODES.find((m) => m.value === guard.mode)!.what}
        value={guard.mode}
        onChange={(e) => setWanted(e.target.value as GuardMode)}
        className={`h-7 rounded-full border bg-slate-900 px-2 text-[11px] font-semibold focus:border-blue-500 focus:outline-none ${
          guard.mode === "AUTOMATIC" ? "border-amber-500/60 text-amber-200" : "border-slate-700 text-slate-200"
        }`}
      >
        {MODES.map((m) => (
          <option key={m.value} value={m.value}>
            {m.label}
          </option>
        ))}
      </select>
      {wanted && (
        <Window title={`Change ${guard.name} to ${modeName(wanted)}?`} onClose={close}>
          <div className="space-y-3 p-4 text-sm text-slate-200">
            <p>{MODES.find((m) => m.value === wanted)!.what}</p>
            {wanted === "AUTOMATIC" && guard.real && (
              <p className={allowed ? "font-semibold text-amber-300" : "text-amber-300"}>
                {allowed
                  ? "This strategy holds real money. Real orders will be sent without a question."
                  : "Automatic orders with real money are off in Admin. Until you switch them on, this strategy asks you like Assisted."}
              </p>
            )}
            <Problem text={problem} />
            <div className="flex flex-wrap justify-end gap-2">
              <button type="button" className={QUIET_BUTTON} onClick={close}>
                Leave it
              </button>
              <button type="button" disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`} onClick={() => void change()}>
                Change to {modeName(wanted)}
              </button>
            </div>
          </div>
        </Window>
      )}
    </>
  );
}

interface EditProps {
  label: string;
  value: number | null;
  /** Given for the whole strategy, which also takes per cent of the margin. */
  unit?: "INR" | "PCT";
  margin?: number | null;
  onSave: (value: number | null, unit: "INR" | "PCT") => Promise<void>;
  onClose: () => void;
}

/** One number with a save button. Enter saves, Escape leaves it as it was. */
function LevelForm({ label, value, unit, margin, onSave, onClose }: EditProps) {
  const [text, setText] = useState(value == null ? "" : String(value));
  const [chosen, setChosen] = useState<"INR" | "PCT">(unit ?? "INR");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const send = async (next: number | null) => {
    setBusy(true);
    setProblem(null);
    try {
      await onSave(next, chosen);
      onClose();
    } catch (err) {
      setProblem(errorText(err));
      setBusy(false);
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const next = Number(text);
    if (text.trim() === "") void send(null);
    else if (!(next > 0)) setProblem("Enter a number above 0.");
    else void send(next);
  };

  return (
    <form onSubmit={submit} onKeyDown={(e) => e.key === "Escape" && onClose()} className="inline-block whitespace-normal text-left">
      <span className="inline-flex items-center gap-1">
        <input
          autoFocus
          type="number"
          inputMode="decimal"
          min={0}
          step="any"
          aria-label={label}
          value={text}
          onChange={(e) => setText(e.target.value)}
          className={`${FIELD} h-7 w-20 py-0.5 text-right tabular-nums`}
        />
        {unit && (
          <select aria-label={`${label} in`} value={chosen} onChange={(e) => setChosen(e.target.value as "INR" | "PCT")} className={`${FIELD} h-7 py-0.5`}>
            <option value="INR">₹</option>
            <option value="PCT">% of margin</option>
          </select>
        )}
        <button type="submit" disabled={busy} aria-label={`Save ${label}`} title="Save" className={`${ICON} border-blue-500/50 bg-blue-600/25 text-blue-200`}>
          <Check className="h-3.5 w-3.5" />
        </button>
        {value != null && (
          <button type="button" disabled={busy} aria-label={`Remove ${label}`} title="Remove" onClick={() => void send(null)} className={`${ICON} border-slate-700 bg-slate-900 text-slate-300`}>
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        )}
        <button type="button" aria-label="Leave it" title="Leave it" onClick={onClose} className={`${ICON} border-slate-700 bg-slate-900 text-slate-300`}>
          <X className="h-3.5 w-3.5" />
        </button>
      </span>
      {chosen === "PCT" && margin != null && Number(text) > 0 && (
        <span className="block text-[11px] text-slate-400">
          {formatInr((margin * Number(text)) / 100)} of a margin of {formatInr(margin)}
        </span>
      )}
      <Problem text={problem} />
    </form>
  );
}

/** Stop loss or target of the whole strategy. */
function StrategyLevel({ guard, kind }: { guard: StrategyGuard; kind: LevelKind }) {
  const [editing, setEditing] = useState(false);
  const save = useGuardStore((s) => s.save);
  const level = guard[kind];
  const name = `${kind === "stop" ? "Stop loss" : "Target"} of ${guard.name}`;
  if (editing) {
    return (
      <span className="inline-flex items-start gap-1.5">
        <span className="pt-1.5 text-[11px] text-slate-400">{LEVEL_NAME[kind]}</span>
        <LevelForm
          label={name}
          value={level?.value ?? null}
          unit={level?.unit ?? "INR"}
          margin={guard.margin}
          onClose={() => setEditing(false)}
          onSave={(value, unit) => save(guard.strategy_id, { [kind]: value == null ? null : { value, unit } })}
        />
      </span>
    );
  }
  return (
    <button
      type="button"
      onClick={() => setEditing(true)}
      aria-label={`Set ${name}`}
      title={level?.unit === "PCT" && guard.margin ? `${level.value}% of a margin of ${formatInr(guard.margin)}` : `Set the ${name.toLowerCase().split(" of ")[0]} of the whole strategy. It counts before the levels of its options.`}
      className="inline-flex h-7 items-center gap-1.5 rounded border border-slate-700 bg-slate-900 px-2 text-[11px] hover:border-slate-500"
    >
      <span className="text-slate-400">{LEVEL_NAME[kind]}</span>
      <b className={`tabular-nums ${level ? TONE[kind] : "text-slate-400"}`}>{levelText(level)}</b>
    </button>
  );
}

/** Stop loss or target price of one option. */
export function LegLevel({ guard, leg, kind, builder }: { guard: StrategyGuard; leg: GuardLeg; kind: LevelKind; builder?: number | null }) {
  const [editing, setEditing] = useState(false);
  const save = useGuardStore((s) => s.save);
  const value = leg[kind] ?? null;
  const name = `${kind === "stop" ? "Stop loss" : "Target"} of ${contractName(leg.contract_id)}`;
  if (leg.at_dhan) {
    return (
      <span title="This is a super order. Dhan itself watches its stop loss and target. Change them in the Dhan app." className="text-[11px] text-slate-400">
        At Dhan
      </span>
    );
  }
  if (editing) {
    return (
      <LevelForm
        label={name}
        value={value}
        onClose={() => setEditing(false)}
        onSave={(next) =>
          save(guard.strategy_id, {
            legs: { [leg.leg_id]: { stop: leg.stop ?? null, target: leg.target ?? null, [kind]: next } },
          })
        }
      />
    );
  }
  return (
    <span className="inline-block">
      <button
        type="button"
        onClick={() => setEditing(true)}
        aria-label={`Set ${name}`}
        title={`Option price at which ${kind === "stop" ? "to get out with a loss" : "to take the profit"}. Click to change.`}
        className={`min-h-6 rounded border border-dashed border-slate-700 px-1.5 font-semibold tabular-nums hover:border-slate-400 ${value != null ? TONE[kind] : "text-slate-400"}`}
      >
        {value != null ? `₹${value.toFixed(2)}` : "--"}
      </button>
      {builder ? (
        <span title="Set in the Builder. It works only while the strategy is open there in a browser." className="block text-[11px] text-slate-400">
          Builder ₹{builder.toFixed(2)}
        </span>
      ) : null}
    </span>
  );
}

const ALERT_TEXT: Record<GuardAlert["state"], string> = { RINGING: "reached", REACHED: "reached", KEPT: "reached, kept", EXITING: "reached, closing" };

/** What a level says on its line, with the two answers while it asks. */
export function AlertNote({ guard, alert }: { guard: StrategyGuard; alert: GuardAlert }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <span title={alert.text} className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[11px] font-semibold text-amber-200">
        {LEVEL_NAME[alert.kind]} {ALERT_TEXT[alert.state]}
      </span>
      {alert.message && <span className="whitespace-normal text-[11px] text-slate-300">{alert.message}</span>}
      {alert.state === "RINGING" && <AlertAnswers guard={guard} alert={alert} small />}
    </span>
  );
}

/** One click closes. There is no second question. */
export function AlertAnswers({ guard, alert, small = false }: { guard: StrategyGuard; alert: GuardAlert; small?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const answer = useGuardStore((s) => s.answer);
  const give = async (what: "exit" | "keep") => {
    setBusy(true);
    setProblem(null);
    try {
      await answer(guard.strategy_id, alert.level, what);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const size = small ? "px-2 py-1 text-[11px]" : "flex-1 py-2.5";
  const what = `${alert.name}, ${LEVEL_NAME[alert.kind]}`;
  return (
    <span className={small ? "inline-flex flex-wrap items-center gap-1" : "block"}>
      <span className="flex gap-1.5">
        <button type="button" disabled={busy} aria-label={`Exit now: ${what}`} onClick={() => void give("exit")} className={`${BUTTON} ${size} whitespace-nowrap bg-rose-600 hover:bg-rose-500`}>
          {busy ? "Closing…" : "Exit now"}
        </button>
        <button type="button" disabled={busy} aria-label={`Keep it: ${what}`} onClick={() => void give("keep")} className={`${QUIET_BUTTON} ${size} whitespace-nowrap`}>
          Keep it
        </button>
      </span>
      {/* The server writes the same reason on the alert itself. */}
      {problem && problem !== alert.message && <Problem text={problem} />}
    </span>
  );
}

/** Mode, stop loss and target of the whole strategy in one line. */
export function StrategyLevels({ guard }: { guard: StrategyGuard }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <ModeChip guard={guard} />
      <StrategyLevel guard={guard} kind="stop" />
      <StrategyLevel guard={guard} kind="target" />
      {guard.asks_first && (
        <span className="text-[11px] text-amber-300">Automatic orders with real money are off in Admin, so it asks you first.</span>
      )}
      {guard.blind && <span className="text-[11px] font-semibold text-rose-300">Not watched: {guard.blind}</span>}
      {guard.alerts.filter((a) => !a.leg_id).map((a) => (
        <AlertNote key={a.level} guard={guard} alert={a} />
      ))}
    </div>
  );
}

/** The same controls where there is no table of the strategy, as in the order view. */
export function GuardBox({ guard }: { guard: StrategyGuard }) {
  const sync = useDhanSync(guard.real);
  return (
    <div className="mt-2 space-y-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
      <StrategyLevels guard={guard} />
      <ul className="space-y-1.5">
        {guard.legs.map((leg) => {
          const label = guard.real ? contractSync(sync, leg.contract_id) : null;
          return (
            <li key={leg.leg_id} className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-slate-200">
              <b className={leg.side === "BUY" ? "text-emerald-400" : "text-rose-400"}>{leg.side === "BUY" ? "Bought" : "Sold"}</b>
              <span>
                {contractName(leg.contract_id)}{" "}
                <span className="whitespace-nowrap text-slate-400">
                  ({leg.lots} lot{leg.lots === 1 ? "" : "s"})
                </span>
              </span>
              {label && <SyncTag {...label} />}
              {(["stop", "target"] as const).map((kind) => (
                <span key={kind} className="inline-flex items-center gap-1.5">
                  <span className="text-[11px] text-slate-400">{LEVEL_NAME[kind]}</span>
                  <LegLevel guard={guard} leg={leg} kind={kind} />
                </span>
              ))}
              {guard.alerts.filter((a) => a.leg_id === leg.leg_id).map((a) => (
                <AlertNote key={a.level} guard={guard} alert={a} />
              ))}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
