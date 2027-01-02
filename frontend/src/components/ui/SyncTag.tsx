import type { SyncStatus } from "@/lib/api/types";
import { SYNC_NAME } from "@/lib/dhanSync";

const TONE: Record<SyncStatus, string> = {
  SENDING: "bg-sky-500/15 text-sky-300",
  WAITING: "bg-amber-500/15 text-amber-300",
  FILLED: "bg-emerald-500/15 text-emerald-300",
  IN_SYNC: "bg-emerald-500/15 text-emerald-300",
  FAILED: "bg-rose-600/25 text-rose-200",
  MISMATCH: "bg-rose-600/25 text-rose-200",
  UNKNOWN: "bg-slate-800 text-slate-300",
};

/** What Dhan says about a line. `brief` leaves the details to the tooltip, for a line that stands for several. */
export function SyncTag({ status, detail = "", brief = false }: { status: SyncStatus; detail?: string; brief?: boolean }) {
  const shown = !brief && detail && (status === "WAITING" || status === "MISMATCH" || status === "FAILED");
  return (
    <span
      title={`Dhan: ${SYNC_NAME[status]}${detail ? `. ${detail}` : ""}`}
      className={`inline-block rounded px-1.5 py-0.5 text-left text-[11px] font-semibold ${shown ? "" : "whitespace-nowrap"} ${TONE[status]}`}
    >
      {SYNC_NAME[status]}
      {shown && <span className="font-normal">{status === "WAITING" ? ` ${detail}` : `: ${detail}`}</span>}
    </span>
  );
}
