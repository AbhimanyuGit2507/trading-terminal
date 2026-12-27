"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Check, Copy, ExternalLink, QrCode } from "lucide-react";
import { renderSVG } from "uqr";
import { forgetDhanKey, getDhanLogin, startDhanLogin } from "@/lib/api/client";
import type { DhanLoginStatus } from "@/lib/api/types";
import { BUTTON, FIELD, Problem, QUIET_BUTTON, errorText } from "../ui/panel";

function CopyButton({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className={QUIET_BUTTON}
      onClick={() =>
        void navigator.clipboard.writeText(text).then(
          () => {
            setDone(true);
            setTimeout(() => setDone(false), 2000);
          },
          () => undefined
        )
      }
    >
      {done ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      {done ? "Copied" : label}
    </button>
  );
}

/** `account` is "main" or the id of an extra account. `onDone` runs once Dhan has given the token. */
export function DhanQrLogin({ account, onDone }: { account: string; onDone: () => void | Promise<void> }) {
  const [saved, setSaved] = useState<DhanLoginStatus | null>(null);
  const [editing, setEditing] = useState(false);
  const [clientId, setClientId] = useState("");
  const [key, setKey] = useState("");
  const [secret, setSecret] = useState("");
  const [login, setLogin] = useState<{ url: string; until: number } | null>(null);
  const [left, setLeft] = useState(0);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setSaved(await getDhanLogin(account));
    } catch (err) {
      setProblem(errorText(err));
    }
  }, [account]);
  useEffect(() => void load(), [load]);

  const start = async (withKey: boolean) => {
    setBusy(true);
    setProblem(null);
    const asked = Date.now();
    try {
      const res = await startDhanLogin(
        account,
        withKey ? { client_id: clientId.trim(), api_key: key.trim(), api_secret: secret.trim() } : {}
      );
      setLogin({ url: res.login_url, until: asked + 10 * 60_000 });
      setKey("");
      setSecret("");
      setEditing(false);
      void load();
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const forget = async () => {
    setBusy(true);
    try {
      await forgetDhanKey(account);
      setLogin(null);
      await load();
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  // Wait for the phone.
  useEffect(() => {
    if (!login) return;
    let over = false;
    let timer: ReturnType<typeof setTimeout>;
    const look = async () => {
      try {
        const now = await getDhanLogin(account);
        if (over) return;
        if (now.state === "DONE") {
          over = true;
          await onDone();
          return;
        }
        setProblem(now.problem ?? null);
        if (now.state !== "WAITING") {
          setLogin(null);
          setProblem(now.problem ?? "The QR code ran out. Make a new one.");
          return;
        }
      } catch {
        // The next look will tell.
      }
      if (!over) timer = setTimeout(() => void look(), 2500);
    };
    timer = setTimeout(() => void look(), 2500);
    const tick = setInterval(() => setLeft(Math.max(0, Math.round((login.until - Date.now()) / 1000))), 500);
    return () => {
      over = true;
      clearTimeout(timer);
      clearInterval(tick);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- onDone is new on every render
  }, [login, account]);

  const picture = useMemo(
    () => (login ? `data:image/svg+xml,${encodeURIComponent(renderSVG(login.url, { border: 3, ecc: "M" }))}` : ""),
    [login]
  );

  if (!saved) return problem ? <Problem text={problem} /> : <p className="text-xs text-slate-400">Loading…</p>;

  if (login) {
    return (
      <div className="space-y-2 text-xs text-slate-300">
        <div className="flex flex-col items-center gap-3 sm:flex-row sm:items-start">
          {/* eslint-disable-next-line @next/next/no-img-element -- drawn here, not a file */}
          <img src={picture} alt="QR code of the Dhan login page" className="h-52 w-52 shrink-0 rounded-lg bg-white" />
          <div className="space-y-2">
            <ol className="list-decimal space-y-1 pl-4">
              <li>Scan this with the phone&apos;s normal camera.</li>
              <li>Dhan&apos;s own login page opens. Log in there.</li>
              <li>This window connects by itself.</li>
            </ol>
            <p role="status" className="text-slate-400">
              Waiting for the login{left ? `, ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left` : ""}
            </p>
            <div className="flex flex-wrap gap-2">
              <a href={login.url} target="_blank" rel="noopener noreferrer" className={QUIET_BUTTON}>
                <ExternalLink className="h-3.5 w-3.5" />
                Log in on this device
              </a>
              <CopyButton text={login.url} label="Copy link" />
              <button type="button" disabled={busy} onClick={() => void start(false)} className={QUIET_BUTTON}>
                New QR code
              </button>
            </div>
          </div>
        </div>
        <Problem text={problem} />
      </div>
    );
  }

  if (saved.key_saved && !editing) {
    return (
      <div className="space-y-2 text-xs text-slate-300">
        <p>
          The API key of client {saved.client_id_masked} is saved. Dhan keys last 12 months.
        </p>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void start(false)}
            className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}
          >
            <QrCode className="h-3.5 w-3.5" />
            {busy ? "Asking Dhan…" : "Show QR code"}
          </button>
          <button type="button" disabled={busy} onClick={() => setEditing(true)} className={QUIET_BUTTON}>
            Change key
          </button>
          <button type="button" disabled={busy} onClick={() => void forget()} className={QUIET_BUTTON}>
            Delete key
          </button>
        </div>
        <Problem text={problem} />
      </div>
    );
  }

  const returnAddress = `${window.location.origin}/dhan-login/${account}`;
  const field = (label: string, value: string, set: (v: string) => void, hidden = false) => (
    <label className="block text-[11px] text-slate-400">
      {label}
      <input
        required
        type={hidden ? "password" : "text"}
        autoComplete="off"
        value={value}
        onChange={(e) => set(e.target.value)}
        className={`${FIELD} mt-1 w-full`}
      />
    </label>
  );
  return (
    <form
      className="space-y-2 text-xs text-slate-300"
      onSubmit={(e) => {
        e.preventDefault();
        void start(true);
      }}
    >
      <p>
        <strong className="text-slate-100">Set up once per account.</strong> The account&apos;s owner logs in at
        web.dhan.co, opens Access DhanHQ APIs, switches to API Key and makes a key with this Redirect URL:
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <code className="min-w-0 break-all rounded bg-slate-950 px-2 py-1 text-[11px] text-teal-300">{returnAddress}</code>
        <CopyButton text={returnAddress} label="Copy" />
      </div>
      <div className="grid gap-2 sm:grid-cols-3">
        {field("Dhan client ID", clientId, setClientId)}
        {field("API key", key, setKey)}
        {field("API secret", secret, setSecret, true)}
      </div>
      <div className="flex gap-2">
        <button type="submit" disabled={busy} className={`${BUTTON} bg-blue-600 hover:bg-blue-500`}>
          <QrCode className="h-3.5 w-3.5" />
          {busy ? "Asking Dhan…" : "Save and show QR code"}
        </button>
        {editing && (
          <button type="button" onClick={() => setEditing(false)} className={QUIET_BUTTON}>
            Keep the old key
          </button>
        )}
      </div>
      <Problem text={problem} />
    </form>
  );
}
