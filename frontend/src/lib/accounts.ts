import type { AccountCopy, BrokerAccount } from "@/lib/api/types";
import { formatInr } from "@/lib/format";

const RESULT = {
  DONE: "done",
  WAITING: "waiting at Dhan",
  SKIPPED: "not sent",
  PROBLEM: "PROBLEM",
} as const;

/**
 * The accounts that will take a new trade placed in this mode. Practice on recorded prices
 * (SIMULATOR) stays in the main account.
 */
export function copyingAccounts(accounts: BrokerAccount[], mode: string): BrokerAccount[] {
  if (mode !== "PAPER_LIVE" && mode !== "DHAN_LIVE") return [];
  return accounts.filter((a) => a.copy_trades && !a.stopped && (mode === "PAPER_LIVE" || a.live_orders));
}

export function accountSizes(accounts: BrokerAccount[]): string {
  return accounts.map((a) => (a.lot_multiplier === 1 ? a.name : `${a.name} (${a.lot_multiplier}x)`)).join(", ");
}

/** "Mum: done, 2 lots. Ravi: PROBLEM, Insufficient funds." */
export function copiesText(copies: AccountCopy[] | undefined): string {
  return (copies ?? [])
    .map((c) => {
      const lots = c.lots > 0 ? `, ${c.lots} lot${c.lots === 1 ? "" : "s"}` : "";
      const why = c.message ? `, ${c.message.replace(/\.$/, "")}` : "";
      return `${c.name}: ${RESULT[c.status]}${lots}${why}.`;
    })
    .join(" ");
}

export function hasCopyProblem(copies: AccountCopy[] | undefined): boolean {
  return (copies ?? []).some((c) => c.status === "PROBLEM");
}

/** One line on the login, in words. */
export function loginText(account: BrokerAccount): { ok: boolean; text: string } {
  const { dhan } = account;
  if (!dhan.client_id_masked) return { ok: false, text: "Not connected to Dhan. Paper trades still work." };
  if (!dhan.trading_ready) return { ok: false, text: "The Dhan token has expired. Paste a new one." };
  const left = dhan.seconds_remaining ?? 0;
  const time = left > 0 ? `, token valid for ${Math.floor(left / 3600)}h ${Math.floor((left % 3600) / 60)}m` : "";
  return { ok: true, text: `Connected, client ${dhan.client_id_masked}${time}` };
}

export function lossLimitText(account: BrokerAccount): string {
  const limit = formatInr(account.daily_max_loss_inr, 0);
  return account.loss_limit_on
    ? `Stops this account when it is down ${limit} in a day.`
    : `Starts watching at ${limit} once a real order has been placed here.`;
}
