import type { DhanStatusResponse, FeedStatus } from "@/lib/api/types";

export interface DhanPillPresentation {
  label: string;
  tone: "emerald" | "rose" | "amber" | "slate";
  title: string;
}

export function formatDhanPill(
  feedStatus: FeedStatus,
  dhanStatus: DhanStatusResponse | null,
  wsStatus: "connecting" | "connected" | "disconnected"
): DhanPillPresentation {
  const effectiveMode: FeedStatus = dhanStatus?.mode ?? feedStatus;

  if (effectiveMode === "LIVE_DHAN") {
    const secs = dhanStatus?.seconds_remaining;
    let timeSuffix = "Live";
    if (typeof secs === "number" && secs > 0) {
      const hours = Math.floor(secs / 3600);
      const mins = Math.floor((secs % 3600) / 60);
      timeSuffix = hours >= 1 ? `${hours}h left` : `${Math.max(1, mins)}m left`;
    }
    const accountLabel = dhanStatus?.account_name
      ? ` · ${dhanStatus.account_name}`
      : "";
    return {
      label: wsStatus === "disconnected" ? "Dhan: Reconnecting" : `Dhan Live (${timeSuffix})`,
      tone: wsStatus === "connected" ? "emerald" : "amber",
      title: `Live Dhan prices${accountLabel} — WS ${wsStatus}. Click to manage token.`,
    };
  }

  if (effectiveMode === "DATA_API_BLOCKED") {
    return {
      label: "Dhan: Prices Off",
      tone: "amber",
      title:
        dhanStatus?.message ??
        "Your Dhan token works, but Dhan refused live prices for this account. Click for details.",
    };
  }

  if (effectiveMode === "TOKEN_EXPIRED") {
    return {
      label: "Token Expired — Paste Token",
      tone: "rose",
      title:
        dhanStatus?.message ??
        "DhanHQ daily access token expired. Click to paste or renew token.",
    };
  }

  return {
    label: "Connect Dhan API",
    tone: wsStatus === "connecting" ? "amber" : "slate",
    title:
      dhanStatus?.message ??
      `No active DhanHQ session (WS ${wsStatus}). Click to connect your Dhan Client ID & daily token.`,
  };
}
