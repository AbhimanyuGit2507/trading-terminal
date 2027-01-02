import type { DhanSync, OrderLine, SyncStatus } from "@/lib/api/types";
import { statusText } from "@/lib/orderHistory";

/** What a line says about Dhan. */
export interface SyncLabel {
  status: SyncStatus;
  detail: string;
}

export const SYNC_NAME: Record<SyncStatus, string> = {
  SENDING: "Sending",
  WAITING: "Waiting",
  FILLED: "Filled",
  IN_SYNC: "In sync",
  FAILED: "Failed",
  MISMATCH: "Mismatch",
  UNKNOWN: "Not known",
};

const SERIOUS: SyncStatus[] = ["FAILED", "MISMATCH", "UNKNOWN", "WAITING", "SENDING", "FILLED", "IN_SYNC"];

/** The label that matters most, for a line that stands for several. */
export function worstSync(labels: Array<SyncLabel | null>): SyncLabel | null {
  const known = labels.filter((l): l is SyncLabel => l !== null);
  return known.sort((a, b) => SERIOUS.indexOf(a.status) - SERIOUS.indexOf(b.status))[0] ?? null;
}

const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" });

function withTime(label: SyncLabel, sync: DhanSync): SyncLabel {
  if (label.status !== "UNKNOWN") return label;
  const checked = sync.checked_at ? `Last checked at ${clock.format(new Date(sync.checked_at))}.` : "Not checked yet.";
  return { ...label, detail: `${label.detail} ${checked}`.trim() };
}

/** An open real position: does Dhan hold what the whole app holds in this contract? */
export function contractSync(sync: DhanSync | null, contractId: string): SyncLabel | null {
  if (!sync) return null;
  const found = sync.contracts.find((c) => c.contract_id === contractId);
  return withTime(found ? { status: found.status, detail: found.detail ?? "" } : { status: "UNKNOWN", detail: sync.problem ?? "" }, sync);
}

/** One order line with real money. Orders of earlier days are final and say it themselves. */
export function orderSync(sync: DhanSync | null, order: OrderLine): SyncLabel | null {
  if (order.money !== "real") return null;
  const found = sync?.orders.find((o) => o.id === order.id);
  if (found && sync) return withTime({ status: found.status, detail: found.detail ?? "" }, sync);
  if (order.filled >= order.quantity) return { status: "FILLED", detail: "" };
  switch (order.status) {
    case "SUBMITTING":
      return { status: "SENDING", detail: "" };
    case "UNKNOWN":
      return { status: "UNKNOWN", detail: order.problem ?? "Dhan has not confirmed this order." };
    case "REJECTED":
    case "CANCELLED":
    case "EXPIRED":
      return { status: "FAILED", detail: [statusText(order), order.problem].filter(Boolean).join(": ") };
    default:
      return { status: "WAITING", detail: `${order.filled} of ${order.quantity}` };
  }
}
