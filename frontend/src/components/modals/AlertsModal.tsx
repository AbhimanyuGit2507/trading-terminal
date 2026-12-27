"use client";

import { Trash2, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { BUTTON, errorText, FIELD, Problem, QUIET_BUTTON } from "@/components/ui/panel";
import {
  connectTelegram,
  createPriceAlert,
  deletePriceAlert,
  disconnectTelegram,
  findTelegramPeople,
  getAlertSettings,
  listAlerts,
  listPriceAlerts,
  sendTestAlert,
  updateAlertSettings,
} from "@/lib/api/client";
import type { AlertItem, AlertSettings, PriceAlert } from "@/lib/api/types";
import { formatIstShort } from "@/lib/format";
import { ALERT_KINDS } from "@/lib/journal";
import { legLabel } from "@/lib/orders/book";
import { useMarketStore } from "@/stores/marketStore";
import { useStrategyStore } from "@/stores/strategyStore";
import { isIndex, spotContractId } from "@/lib/stocks";
import { useUiStore } from "@/stores/uiStore";

const DELIVERY = { PENDING: "sending", SENT: "sent", FAILED: "not delivered", OFF: "shown here only" } as const;
const HEADING = "text-xs font-bold text-slate-100";

function contractLabel(id: string): string {
  const [, symbol, expiry, strike, kind] = id.split(":");
  return expiry === "SPOT" ? symbol : [symbol, expiry, strike, kind].filter(Boolean).join(" ");
}

export function AlertsModal() {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const isOpen = useUiStore((s) => s.activeDrawer === "alerts");
  const setActiveDrawer = useUiStore((s) => s.setActiveDrawer);
  const symbol = useMarketStore((s) => s.symbol);
  const spot = useMarketStore((s) => s.spot);
  const legs = useStrategyStore((s) => s.legs);

  const [settings, setSettings] = useState<AlertSettings | null>(null);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [prices, setPrices] = useState<PriceAlert[]>([]);
  const [token, setToken] = useState("");
  const [target, setTarget] = useState("spot");
  const [direction, setDirection] = useState<PriceAlert["direction"]>("ABOVE");
  const [level, setLevel] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [s, a, p] = await Promise.all([getAlertSettings(), listAlerts(), listPriceAlerts()]);
    setSettings(s);
    setAlerts(a);
    setPrices(p);
  }, []);
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (!isOpen) {
      if (dialog.open) dialog.close();
      return;
    }
    if (!dialog.open) dialog.showModal();
    setError(null);
    setDone(null);
    load().catch((err) => setError(errorText(err)));
  }, [isOpen, load]);

  const run = async (step: () => Promise<string | void>) => {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      setDone((await step()) ?? null);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const options = legs.filter((l) => l.status === "OPEN" && l.enabled);
  const targets = [
    { value: "spot", label: isIndex(symbol) ? `${symbol} index` : `${symbol} share`, ids: [spotContractId(symbol)] },
    ...options.map((l) => ({ value: l.leg_id, label: legLabel(l), ids: [l.contract_id] })),
    ...(options.length > 1 && options.length <= 8
      ? [{ value: "all", label: "Prices of all legs added up", ids: options.map((l) => l.contract_id) }]
      : []),
  ];
  const chosen = targets.find((t) => t.value === target) ?? targets[0];

  const addPrice = () =>
    run(async () => {
      const made = await createPriceAlert({ contract_ids: chosen.ids, direction, level: Number(level) });
      setPrices((all) => [made, ...all]);
      setLevel("");
    });

  return (
    <dialog
      ref={dialogRef}
      closedby="any"
      aria-labelledby="alerts-title"
      onClose={() => {
        if (useUiStore.getState().activeDrawer === "alerts") setActiveDrawer(null);
      }}
      className="m-auto w-full max-w-2xl rounded-xl border border-slate-700 bg-[#111827] p-4 text-slate-100 shadow-2xl sm:p-5"
    >
      <div className="flex items-center justify-between border-b border-slate-800 pb-3">
        <h1 id="alerts-title" className="text-base font-semibold">
          Alerts
        </h1>
        <button
          type="button"
          autoFocus
          aria-label="Close alerts"
          onClick={() => setActiveDrawer(null)}
          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
      <Problem text={error} />
      {done && <p className="mt-2 text-xs text-emerald-400">{done}</p>}

      <section className="mt-3 space-y-2 text-xs">
        <h2 className={HEADING}>Telegram</h2>
        {settings && (
          <div
            className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 ${
              settings.paused ? "border-amber-500/40 bg-amber-950/40" : "border-slate-800 bg-slate-900/60"
            }`}
          >
            <p className="min-w-0 flex-1 text-slate-300">
              {settings.paused
                ? "Paused. Nothing is sent to Telegram, not even loss limit warnings. Alerts still show in this list."
                : settings.people.length
                  ? "Telegram alerts are on."
                  : "Telegram is not connected, so nothing is sent there."}
            </p>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                void run(async () => setSettings(await updateAlertSettings({ paused: !settings.paused })))
              }
              className={QUIET_BUTTON}
            >
              {settings.paused ? "Turn alerts back on" : "Pause all"}
            </button>
          </div>
        )}
        {settings?.bot_name ? (
          <>
            <p className="text-slate-300">
              {settings.people.length
                ? `@${settings.bot_name} sends alerts to ${settings.people.join(", ")}.`
                : `Open @${settings.bot_name} in Telegram, press Start, then press "I pressed Start".`}
            </p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => void run(async () => setSettings(await findTelegramPeople()))}
                className={settings.people.length ? QUIET_BUTTON : `${BUTTON} bg-blue-600 hover:bg-blue-500`}
              >
                {settings.people.length ? "Add another person" : "I pressed Start"}
              </button>
              {settings.people.length > 0 && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void run(async () => sendTestAlert().then(() => "Test alert sent."))}
                  className={QUIET_BUTTON}
                >
                  Send a test
                </button>
              )}
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  if (window.confirm("Disconnect Telegram? Alerts will only show in this app.")) {
                    void run(async () => setSettings(await disconnectTelegram()));
                  }
                }}
                className={QUIET_BUTTON}
              >
                Disconnect
              </button>
            </div>
            {settings.people.length > 0 && (
              <p className="text-[11px] text-slate-400">
                To add someone, ask them to open @{settings.bot_name} and press Start first. Anyone added sees every alert.
              </p>
            )}
            {settings.people.length > 0 && (
              <label className="flex flex-wrap items-center gap-2 text-slate-300">
                Who approves large orders
                <select
                  value={settings.approver ?? ""}
                  disabled={busy}
                  onChange={(e) => {
                    const approver = e.target.value;
                    if (approver) void run(async () => setSettings(await updateAlertSettings({ approver })));
                  }}
                  className={FIELD}
                >
                  <option value="">Nobody chosen</option>
                  {settings.people.map((p) => (
                    <option key={p}>{p}</option>
                  ))}
                </select>
                <span className="text-[11px] text-slate-400">Set the size under Journal, Your trading rules.</span>
              </label>
            )}
          </>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                setSettings(await connectTelegram(token.trim()));
                setToken("");
              });
            }}
            className="space-y-2"
          >
            <p className="text-slate-300">
              In Telegram, open @BotFather, send /newbot and follow the steps. Paste the token it gives you here. It is
              stored encrypted.
            </p>
            <div className="flex gap-2">
              <input
                type="password"
                autoComplete="off"
                aria-label="Telegram bot token"
                placeholder="Bot token"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                className={`${FIELD} min-w-0 flex-1 font-mono`}
              />
              <button type="submit" disabled={busy || !token.trim()} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
                Connect
              </button>
            </div>
          </form>
        )}
        {settings && (
          <fieldset disabled={settings.paused} className="grid gap-1.5 pt-1 disabled:opacity-50 sm:grid-cols-2">
            <legend className="mb-1 text-[11px] text-slate-400">Send these to Telegram</legend>
            {ALERT_KINDS.map(({ kind, label }) => (
              <label key={kind} className="flex items-center gap-2 text-slate-300">
                <input
                  type="checkbox"
                  disabled={busy}
                  checked={!settings.muted.includes(kind)}
                  onChange={(e) => {
                    const muted = e.target.checked
                      ? settings.muted.filter((k) => k !== kind)
                      : [...settings.muted, kind];
                    void run(async () => setSettings(await updateAlertSettings({ muted })));
                  }}
                />
                {label}
              </label>
            ))}
          </fieldset>
        )}
      </section>

      <section className="mt-4 space-y-2 text-xs">
        <h2 className={HEADING}>Price alerts</h2>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void addPrice();
          }}
          className="flex flex-wrap items-center gap-2"
        >
          <select aria-label="What to watch" value={chosen.value} onChange={(e) => setTarget(e.target.value)} className={`${FIELD} max-w-full`}>
            {targets.map((t) => (
              <option key={t.value} value={t.value}>
                {t.label}
              </option>
            ))}
          </select>
          <select
            aria-label="Direction"
            value={direction}
            onChange={(e) => setDirection(e.target.value as PriceAlert["direction"])}
            className={FIELD}
          >
            <option value="ABOVE">goes above</option>
            <option value="BELOW">goes below</option>
          </select>
          <input
            type="number"
            min={0.05}
            step={0.05}
            aria-label="Price"
            placeholder={chosen.value === "spot" && spot > 0 ? String(Math.round(spot)) : "Price"}
            value={level}
            onChange={(e) => setLevel(e.target.value)}
            className={`${FIELD} w-28 font-mono`}
          />
          <button type="submit" disabled={busy || !(Number(level) > 0)} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
            Add alert
          </button>
        </form>
        <p className="text-[11px] text-slate-400">
          Checked every 15 seconds in market hours, on live Dhan prices only. Each alert goes off once.
        </p>
        <ul className="divide-y divide-slate-800">
          {prices.map((p) => (
            <li key={p.id} className="flex items-center justify-between gap-2 py-1.5">
              <span className="min-w-0">
                {p.contract_ids.map(contractLabel).join(" + ")} {p.direction === "ABOVE" ? "above" : "below"} {p.level}
                <span className="text-slate-400">
                  {p.triggered_at
                    ? ` · went off ${formatIstShort(p.triggered_at)}`
                    : p.last_price !== null
                      ? ` · now ${p.last_price}`
                      : " · waiting"}
                </span>
              </span>
              <button
                type="button"
                aria-label="Delete this price alert"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await deletePriceAlert(p.id);
                    setPrices((all) => all.filter((x) => x.id !== p.id));
                  })
                }
                className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-rose-300"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="mt-4 text-xs">
        <h2 className={HEADING}>Recent</h2>
        {alerts.length === 0 ? (
          <p className="mt-1 text-slate-400">Nothing yet.</p>
        ) : (
          <ul className="terminal-scroll mt-1 max-h-56 divide-y divide-slate-800 overflow-auto">
            {alerts.map((a) => (
              <li key={a.id} className="py-1.5">
                <p className="whitespace-pre-line text-slate-200">{a.message}</p>
                <p className="text-[11px] text-slate-400">
                  {formatIstShort(a.at)} · {DELIVERY[a.delivery]}
                </p>
              </li>
            ))}
          </ul>
        )}
      </section>
    </dialog>
  );
}
