const KEY_STORAGE = "tradefastly_terminal_key";

let backendReadyForLogs = false;

export function setBackendReadyForLogs(ready: boolean): void {
  backendReadyForLogs = ready;
}

export function isBackendReadyForLogs(): boolean {
  return backendReadyForLogs;
}

export function getTerminalKey(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return (
      window.sessionStorage.getItem(KEY_STORAGE) ||
      window.localStorage.getItem(KEY_STORAGE)
    );
  } catch {
    return null;
  }
}

export function setTerminalKey(key: string, remember: boolean): void {
  if (typeof window === "undefined") return;
  try {
    const trimmed = key.trim();
    window.sessionStorage.setItem(KEY_STORAGE, trimmed);
    if (remember) {
      window.localStorage.setItem(KEY_STORAGE, trimmed);
    } else {
      window.localStorage.removeItem(KEY_STORAGE);
    }
  } catch {
    // ignore storage errors
  }
}

export function clearTerminalKey(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(KEY_STORAGE);
    window.localStorage.removeItem(KEY_STORAGE);
  } catch {
    // ignore storage errors
  }
}

