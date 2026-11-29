import { getTerminalKey, isBackendReadyForLogs } from "@/lib/auth";

export type ClientLogLevel = "debug" | "info" | "warn" | "error";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

function isBrowserLoggingActive(): boolean {
  if (typeof window === "undefined") return false;
  if (typeof process !== "undefined" && process.env?.NODE_ENV === "test") {
    return false;
  }
  return true;
}

export function logUiEvent(
  scope: string,
  message: string,
  level: ClientLogLevel = "info",
  meta?: Record<string, unknown>
): void {
  if (!isBrowserLoggingActive()) return;

  const style =
    level === "error"
      ? "color:#ef4444;font-weight:700"
      : level === "warn"
        ? "color:#f59e0b;font-weight:700"
        : "color:#06b6d4;font-weight:700";

  if (level === "error") {
    console.error(`%c[${scope}]%c ${message}`, style, "color:inherit", meta ?? "");
  } else if (level === "warn") {
    console.warn(`%c[${scope}]%c ${message}`, style, "color:inherit", meta ?? "");
  } else {
    console.info(`%c[${scope}]%c ${message}`, style, "color:inherit", meta ?? "");
  }

  if (!isBackendReadyForLogs()) return;

  try {
    const termKey = getTerminalKey();
    void fetch(`${API_BASE}/api/v1/system/client-log`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(termKey ? { "X-Terminal-Key": termKey } : {}),
      },
      body: JSON.stringify({
        level,
        scope,
        message: message.slice(0, 950),
        meta: meta ?? {},
      }),
      keepalive: true,
    }).catch(() => undefined);
  } catch {
    // Ignore telemetry network errors
  }
}

export function installGlobalUiErrorHooks(): () => void {
  if (!isBrowserLoggingActive()) return () => undefined;

  const onError = (evt: ErrorEvent) => {
    logUiEvent("UI-ERROR", evt.message || "Uncaught window error", "error", {
      file: evt.filename,
      line: evt.lineno,
      col: evt.colno,
    });
  };

  const onRejection = (evt: PromiseRejectionEvent) => {
    const reason =
      evt.reason instanceof Error ? evt.reason.message : String(evt.reason);
    logUiEvent("UI-REJECT", `Unhandled promise rejection: ${reason}`, "error");
  };

  window.addEventListener("error", onError);
  window.addEventListener("unhandledrejection", onRejection);
  return () => {
    window.removeEventListener("error", onError);
    window.removeEventListener("unhandledrejection", onRejection);
  };
}

