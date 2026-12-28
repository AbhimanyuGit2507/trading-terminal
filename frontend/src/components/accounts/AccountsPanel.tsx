"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { KeyRound, OctagonAlert, Plus, RefreshCw, Trash2, UserRound } from "lucide-react";
import {
  addAccount,
  closeAccountTrades,
  generateAccountTotp,
  getAccountFunds,
  getAccountPositions,
  removeAccount,
  renewAllTokens,
  saveAccountToken,
  stopAccount,
  unlockAccount,
  updateAccount,
} from "@/lib/api/client";
import type { AccountPositions, BrokerAccount } from "@/lib/api/types";
import { copiesText, hasCopyProblem, loginText, lossLimitText } from "@/lib/accounts";
import { formatInr, formatIstDateTime } from "@/lib/format";
import { NO_PRICE } from "@/lib/prices";
import { DhanQrLogin } from "@/components/accounts/DhanQrLogin";
import { useAccountsStore } from "@/stores/accountsStore";
import { useMarketStore } from "@/stores/marketStore";
import { useRiskStore } from "@/stores/riskStore";
import { useUiStore } from "@/stores/uiStore";
import { BUTTON, CARD, Choice, FIELD, NumberBox, Problem, QUIET_BUTTON, TH, errorText, money } from "../ui/panel";

type Note = { ok: boolean; text: string } | null;

function NoteLine({ note }: { note: Note }) {
  return note ? (
    <p role={note.ok ? "status" : "alert"} className={`text-xs ${note.ok ? "text-emerald-300" : "text-rose-300"}`}>
      {note.text}
    </p>
  ) : null;
}

function Toggle({
  label,
  detail,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  detail: string;
  checked: boolean;
  disabled: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-slate-800 bg-slate-900/60 p-2.5">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
        className="mt-0.5 h-4 w-4 accent-blue-500"
      />
      <span>
        <span className="block text-xs font-semibold text-slate-100">{label}</span>
        <span className="block text-[11px] text-slate-400">{detail}</span>
      </span>
    </label>
  );
}

function LoginForm({ account, onDone }: { account: BrokerAccount; onDone: () => void }) {
  const put = useAccountsStore((s) => s.put);
  const load = useAccountsStore((s) => s.load);
  const [way, setWay] = useState<"qr" | "token" | "totp">("qr");
  const [clientId, setClientId] = useState("");
  const [token, setToken] = useState("");
  const [pin, setPin] = useState("");
  const [totp, setTotp] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const connect = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      const client_id = clientId.trim();
      put(
        way === "token"
          ? await saveAccountToken(account.id, { client_id, access_token: token.trim() })
          : await generateAccountTotp(account.id, { client_id, pin: pin.trim(), totp: totp.trim() })
      );
      onDone();
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const field = (label: string, value: string, set: (v: string) => void, secret = false) => (
    <label className="block text-[11px] text-slate-400">
      {label}
      <input
        required
        type={secret ? "password" : "text"}
        autoComplete="off"
        value={value}
        onChange={(e) => set(e.target.value)}
        className={`${FIELD} mt-1 w-full`}
      />
    </label>
  );

  return (
    <section
      className="space-y-2 rounded-lg border border-slate-700 bg-slate-900 p-3"
      aria-label={`Dhan login of ${account.name}`}
    >
      <p className="text-[11px] text-slate-400">
        {way === "qr"
          ? `${account.name} scans a code and logs in on Dhan's own page. The PIN is never typed here.`
          : way === "token"
            ? `${account.name} makes the token in their own Dhan login: web.dhan.co, Access DhanHQ APIs.`
            : "The Dhan PIN and the 6-digit code from an authenticator app, not from an SMS. Set the app up first: web.dhan.co, Access DhanHQ APIs, Set up TOTP. The PIN is not stored."}{" "}
        The free trading API is enough. Prices come from the main account.
      </p>
      <div className="flex">
        <Choice
          label="How to connect"
          value={way}
          onChange={setWay}
          options={[
            { value: "qr", label: "QR code" },
            { value: "token", label: "Paste a token" },
            { value: "totp", label: "PIN and code" },
          ]}
        />
      </div>
      {way === "qr" ? (
        <DhanQrLogin account={account.id} onDone={() => load().then(onDone)} />
      ) : (
        <form onSubmit={(e) => void connect(e)} className="space-y-2">
        <div className="grid gap-2 sm:grid-cols-2">
          {field("Dhan client ID", clientId, setClientId)}
          {way === "token" ? (
            field("Access token", token, setToken, true)
          ) : (
            <div className="grid grid-cols-2 gap-2">
              {field("PIN", pin, setPin, true)}
              {field("6-digit code", totp, setTotp)}
            </div>
          )}
        </div>
        <div className="flex gap-2">
          <button type="submit" disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
            {busy ? "Checking with Dhan…" : "Connect"}
          </button>
          <button type="button" onClick={onDone} className={QUIET_BUTTON}>
            Cancel
          </button>
        </div>
        <Problem text={problem} />
        </form>
      )}
    </section>
  );
}

function CopiedTrades({
  account,
  live,
  refresh,
  busy,
  onClose,
}: {
  account: BrokerAccount;
  live: boolean;
  refresh: number;
  busy: boolean;
  onClose: (live: boolean, count: number) => void;
}) {
  const [shown, setShown] = useState<AccountPositions | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    const load = async () => {
      try {
        const next = await getAccountPositions(account.id, live);
        if (stopped) return;
        setShown(next);
        setProblem(null);
      } catch (err) {
        if (!stopped) setProblem(errorText(err));
      }
      if (!stopped) timer = window.setTimeout(() => void load(), 10_000);
    };
    void load();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [account.id, live, refresh]);

  const rows = shown?.positions ?? [];
  return (
    <section aria-label={`${live ? "Real" : "Paper"} trades of ${account.name}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-xs font-bold text-slate-200">{live ? "Copied real trades" : "Copied paper trades"}</h3>
        {shown && (
          <div className="text-[11px] text-slate-400">
            Open {shown.open_pnl == null ? NO_PRICE : money(shown.open_pnl)} · Closed today {money(shown.booked_today)}
          </div>
        )}
      </div>
      {shown && rows.length === 0 && <p className="mt-1 text-xs text-slate-400">Nothing open.</p>}
      {rows.length > 0 && (
        <>
          <div className="mt-1 overflow-x-auto">
            <table className="w-full text-left text-xs tabular-nums">
              <thead className="text-[11px] uppercase text-slate-400">
                <tr>
                  <th className={TH}>Contract</th>
                  <th className={`${TH} text-right`}>Lots</th>
                  <th className={`${TH} text-right`}>Avg</th>
                  <th className={`${TH} text-right`}>Now</th>
                  <th className={`${TH} text-right`}>P&amp;L</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => (
                  <tr key={p.contract_id} className="border-t border-slate-800">
                    <td className="px-2 py-1.5">{p.name}</td>
                    <td className="px-2 py-1.5 text-right font-mono">{p.lots}</td>
                    <td className="px-2 py-1.5 text-right font-mono">{p.average_price == null ? NO_PRICE : p.average_price.toFixed(2)}</td>
                    <td className="px-2 py-1.5 text-right font-mono">{p.ltp == null ? NO_PRICE : p.ltp.toFixed(2)}</td>
                    <td className="px-2 py-1.5 text-right font-mono">{p.pnl == null ? NO_PRICE : money(p.pnl)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => onClose(live, rows.length)}
            className={`${QUIET_BUTTON} mt-2`}
          >
            Close these trades
          </button>
        </>
      )}
      {shown?.note && <p className="mt-1 text-[11px] text-slate-400">{shown.note}</p>}
      <Problem text={problem} />
    </section>
  );
}

function AccountCard({ account }: { account: BrokerAccount }) {
  const put = useAccountsStore((s) => s.put);
  const load = useAccountsStore((s) => s.load);
  const mainMode = useRiskStore((s) => s.executionMode);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<Note>(null);
  const [login, setLogin] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [funds, setFunds] = useState<number | null>(null);

  const status = loginText(account);
  const connected = status.ok;

  useEffect(() => {
    if (!connected) return setFunds(null);
    let stopped = false;
    getAccountFunds(account.id)
      .then((f) => !stopped && setFunds(f.available_balance))
      .catch(() => !stopped && setFunds(null));
    return () => {
      stopped = true;
    };
  }, [account.id, connected]);

  const run = async (work: () => Promise<Note>): Promise<boolean> => {
    setBusy(true);
    setNote(null);
    try {
      setNote(await work());
      return true;
    } catch (err) {
      setNote({ ok: false, text: errorText(err) });
      return false;
    } finally {
      setBusy(false);
      setRefresh((n) => n + 1);
    }
  };

  const save = (change: Parameters<typeof updateAccount>[1], text = "Saved.") =>
    run(async () => {
      put(await updateAccount(account.id, change));
      return { ok: true, text };
    });

  const switchRealOrders = (on: boolean) => {
    if (
      on &&
      !window.confirm(
        `REAL MONEY: from now on, every live trade you place is also sent to ${account.name}'s Dhan account at ${account.lot_multiplier}x your lots. Switch it on?`
      )
    ) {
      return;
    }
    void save(
      { live_orders: on, confirmed: on },
      on ? "Real orders are on." : "Real orders are off. Trades already open there can still be closed."
    );
  };

  const closeTrades = (live: boolean, count: number) => {
    if (live && !window.confirm(`REAL MONEY: close ${count} copied trade(s) in ${account.name}'s account now?`)) return;
    void run(async () => {
      const res = await closeAccountTrades(account.id, live);
      return { ok: !hasCopyProblem([res]), text: copiesText([res]) };
    });
  };

  const stop = () => {
    const what = account.loss_limit_on
      ? `cancel every order and close EVERY position in ${account.name}'s Dhan account, including trades placed elsewhere`
      : `block new trades in ${account.name}'s account`;
    if (!window.confirm(`This will ${what}. The other accounts carry on. Go ahead?`)) return;
    void run(async () => {
      const res = await stopAccount(account.id);
      await load();
      return { ok: !hasCopyProblem([res]), text: copiesText([res]) };
    });
  };

  const remove = () => {
    if (!window.confirm(`Remove ${account.name}? The saved Dhan login is deleted. Past orders stay in the order log.`)) return;
    void run(async () => {
      await removeAccount(account.id);
      await load();
      return null;
    });
  };

  const showReal = account.live_orders || account.loss_limit_on;
  return (
    <article className={`${CARD} space-y-3`} aria-label={`Account ${account.name}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="flex items-center gap-1.5 text-sm font-bold text-white">
            <UserRound className="h-4 w-4 text-blue-400" />
            {account.name}
          </h2>
          <p className={`text-xs ${status.ok ? "text-emerald-300" : "text-amber-300"}`}>{status.text}</p>
          {funds != null && <p className="text-[11px] text-slate-400">Funds available: {formatInr(funds, 0)}</p>}
        </div>
        <button type="button" onClick={() => setLogin((o) => !o)} aria-expanded={login} className={QUIET_BUTTON}>
          <KeyRound className="h-3.5 w-3.5" />
          {account.dhan.client_id_masked ? "New token" : "Connect Dhan"}
        </button>
      </div>

      {login && <LoginForm account={account} onDone={() => setLogin(false)} />}

      {account.stopped && (
        <div role="alert" className="space-y-2 rounded-lg border border-rose-500/50 bg-rose-950/50 p-2.5 text-xs text-rose-100">
          <p>
            <strong>New trades are blocked.</strong> {account.stop_reason}. Your trades are not copied here.
            {account.exit_incomplete &&
              " Some positions may still be open. The server keeps trying to close them; check their Dhan app now."}
          </p>
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              window.confirm(`Allow new trades in ${account.name}'s account again?`) &&
              void run(async () => {
                put(await unlockAccount(account.id));
                return { ok: true, text: "Trading is allowed again." };
              })
            }
            className={QUIET_BUTTON}
          >
            Allow trading again
          </button>
        </div>
      )}
      {account.warning && (
        <p role="alert" className="rounded-lg border border-rose-500/50 bg-rose-950/50 p-2.5 text-xs text-rose-100">
          {account.warning}
        </p>
      )}

      <div className="grid gap-2 sm:grid-cols-2">
        <Toggle
          label="Copy my trades here"
          detail="New trades from the main account are repeated in this one."
          checked={account.copy_trades}
          disabled={busy}
          onChange={(on) => void save({ copy_trades: on })}
        />
        <Toggle
          label="Send real orders"
          detail={
            account.live_orders
              ? "ON: live trades here use real money."
              : connected
                ? "Off: only paper trades are copied."
                : "Off. Connect Dhan first."
          }
          checked={account.live_orders}
          disabled={busy || (!connected && !account.live_orders)}
          onChange={switchRealOrders}
        />
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {(
          [
            { key: "lot_multiplier", label: "Size (x your lots)", step: 0.25, min: 0.25 },
            { key: "daily_max_loss_inr", label: "Max loss a day (₹)", step: 500, min: 1 },
            { key: "max_lots_per_order", label: "Max lots per order", step: 1, min: 1 },
            { key: "max_open_lots", label: "Max open lots", step: 1, min: 1 },
          ] as const
        ).map(({ key, label, step, min }) => (
          <label key={key} className="block text-[11px] text-slate-400">
            {label}
            <CommitNumber
              label={`${label}, ${account.name}`}
              step={step}
              min={min}
              value={account[key]}
              onCommit={(value) => save({ [key]: value }, `${label} saved.`)}
            />
          </label>
        ))}
      </div>
      <p className="text-[11px] text-slate-400">
        {lossLimitText(account)}
        {account.net_mtm_inr != null && <> Today in this Dhan account: {money(account.net_mtm_inr)}</>}
      </p>

      {account.last_copy && (
        <p className={`text-xs ${account.last_copy.status === "PROBLEM" ? "text-rose-300" : "text-slate-300"}`}>
          Last copy{account.last_copy_at ? ` (${formatIstDateTime(account.last_copy_at)})` : ""}:{" "}
          {copiesText([account.last_copy]).slice(account.last_copy.name.length + 2)}
        </p>
      )}

      {showReal && <CopiedTrades account={account} live refresh={refresh} busy={busy} onClose={closeTrades} />}
      {(!showReal || mainMode === "PAPER_LIVE") && (
        <CopiedTrades account={account} live={false} refresh={refresh} busy={busy} onClose={closeTrades} />
      )}

      <NoteLine note={note} />
      <div className="flex flex-wrap gap-2 border-t border-slate-800 pt-3">
        {!account.stopped && (
          <button
            type="button"
            disabled={busy}
            onClick={stop}
            className={`${BUTTON} border border-rose-500/60 bg-rose-950/40 text-rose-200 hover:bg-rose-600`}
          >
            <OctagonAlert className="h-3.5 w-3.5" />
            {account.loss_limit_on ? "Stop and close everything" : "Stop this account"}
          </button>
        )}
        <button type="button" disabled={busy} onClick={remove} className={QUIET_BUTTON}>
          <Trash2 className="h-3.5 w-3.5" />
          Remove
        </button>
      </div>
    </article>
  );
}

/** Saves when typing is finished, and puts the old number back if the new one can't be used. */
function CommitNumber({
  label,
  value,
  step,
  min,
  onCommit,
}: {
  label: string;
  value: number;
  step: number;
  min: number;
  onCommit: (value: number) => Promise<boolean>;
}) {
  const [text, setText] = useState(String(value));
  const latest = useRef(value);
  useEffect(() => {
    latest.current = value;
    setText(String(value));
  }, [value]);
  const commit = () => {
    const next = Number(text);
    if (text.trim() === "" || !(next > 0)) setText(String(latest.current));
    else if (next !== latest.current) {
      void onCommit(next).then((saved) => !saved && setText(String(latest.current)));
    }
  };
  return (
    <input
      type="number"
      aria-label={label}
      value={text}
      step={step}
      min={min}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
      className={`${FIELD} mt-1 w-full`}
    />
  );
}

function AddAccount({ onDone }: { onDone: () => void }) {
  const put = useAccountsStore((s) => s.put);
  const [name, setName] = useState("");
  const [size, setSize] = useState<number | null>(1);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      put(await addAccount({ name: name.trim(), lot_multiplier: size ?? 1 }));
      onDone();
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={(e) => void add(e)} className={CARD}>
      <div className="flex flex-wrap items-end gap-2">
        <label className="block text-[11px] text-slate-400">
          Name
          <input
            required
            autoFocus
            maxLength={60}
            placeholder="For example Mum"
            value={name}
            onChange={(e) => setName(e.target.value)}
            className={`${FIELD} mt-1 w-full`}
          />
        </label>
        <label className="block text-[11px] text-slate-400">
          Size (x your lots)
          <NumberBox value={size} onChange={setSize} min={0.25} step={0.25} required className={`${FIELD} mt-1 w-28`} />
        </label>
        <button type="submit" disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          {busy ? "Adding…" : "Add"}
        </button>
        <button type="button" onClick={onDone} className={QUIET_BUTTON}>
          Cancel
        </button>
      </div>
      <p className="mt-2 text-[11px] text-slate-400">
        It starts on paper. You connect Dhan and switch real orders on afterwards.
      </p>
      <Problem text={problem} />
    </form>
  );
}

export function AccountsPanel() {
  const accounts = useAccountsStore((s) => s.accounts);
  const error = useAccountsStore((s) => s.error);
  const load = useAccountsStore((s) => s.load);
  const dhan = useMarketStore((s) => s.dhanStatus);
  const egressIp = useRiskStore((s) => s.egressIp);
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const [adding, setAdding] = useState(false);
  const [renewing, setRenewing] = useState(false);
  const [note, setNote] = useState<Note>(null);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 10_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const renew = useCallback(async () => {
    setRenewing(true);
    try {
      const { accounts: done } = await renewAllTokens();
      await load();
      setNote({ ok: !hasCopyProblem(done), text: copiesText(done) });
    } catch (err) {
      setNote({ ok: false, text: errorText(err) });
    } finally {
      setRenewing(false);
    }
  }, [load]);

  return (
    <div className="mx-auto max-w-6xl space-y-3">
      <section className={CARD}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="max-w-2xl">
            <h1 className="text-base font-bold text-white">Accounts</h1>
            <p className="mt-1 text-xs leading-relaxed text-slate-300">
              Trade once and it is repeated in every account you add here, in the size you choose. Closing a trade closes
              its copies too. The main account supplies the prices for all of them.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={renewing} onClick={() => void renew()} className={QUIET_BUTTON}>
              <RefreshCw className={`h-3.5 w-3.5 ${renewing ? "animate-spin" : ""}`} />
              Renew all tokens
            </button>
            <button
              type="button"
              onClick={() => setAdding(true)}
              disabled={adding}
              className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}
            >
              <Plus className="h-3.5 w-3.5" />
              Add an account
            </button>
          </div>
        </div>
        <NoteLine note={note} />
        <Problem text={error} />
        <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-300">
          <span>
            <strong className="text-slate-100">Main account:</strong>{" "}
            {dhan?.trading_ready ? "connected" : "not connected to Dhan"}
            {dhan?.mode !== "LIVE_DHAN" && ". Paper trades are copied once it supplies live prices"}
          </span>
          <button
            type="button"
            onClick={() => setActiveDrawer("dhan")}
            className="text-blue-300 underline underline-offset-2 hover:text-blue-200"
          >
            Main Dhan login
          </button>
        </div>
      </section>

      {adding && <AddAccount onDone={() => setAdding(false)} />}

      {accounts.length === 0 && !adding && !error && (
        <p className="rounded-xl border border-dashed border-slate-700 p-6 text-center text-xs text-slate-400">
          No extra accounts yet. Add one to try it on paper first.
        </p>
      )}
      <div className="grid items-start gap-3 lg:grid-cols-2">
        {accounts.map((a) => (
          <AccountCard key={a.id} account={a} />
        ))}
      </div>

      <details className={CARD}>
        <summary className="cursor-pointer text-xs font-bold text-slate-200">Before you send real orders</summary>
        <ul className="mt-2 list-disc space-y-1.5 pl-4 text-xs leading-relaxed text-slate-300">
          <li>
            Each person allows this app&apos;s fixed internet address in their own Dhan API settings
            {egressIp?.public_ip ? ` (now ${egressIp.public_ip}; it must be a fixed one)` : ""}. Without it, Dhan
            refuses the order.
          </li>
          <li>Exchange rules let one address place orders for you and close family. Managing money for others needs a licence.</li>
          <li>Dhan tokens last a day. Press Renew all tokens each morning, before they run out.</li>
          <li>
            The kill switch and the main account&apos;s loss limit stop every account. An account&apos;s own limit stops
            only that one.
          </li>
          <li>Each account pays its own brokerage and can get a slightly different price.</li>
          <li>Stops and targets set in the order go to every account. Dhan then handles them separately in each one.</li>
        </ul>
      </details>
    </div>
  );
}
