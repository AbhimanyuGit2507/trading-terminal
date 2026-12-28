import { convertPnlByUnit, type PnlDisplayUnit } from "./quant/units";

export function formatInr(value: number, decimals = 0): string {
  const abs = Math.abs(value);
  const formatted = new Intl.NumberFormat("en-IN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(abs);
  const sign = value < 0 ? "-" : "";
  return `${sign}₹${formatted}`;
}

export function formatSignedInr(value: number, decimals = 2): string {
  const prefix = value > 0 ? "+" : value < 0 ? "-" : "";
  const formatted = new Intl.NumberFormat("en-IN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(Math.abs(value));
  return `${prefix}₹${formatted}`;
}

export function formatPnl(
  inrValue: number,
  unit: PnlDisplayUnit,
  primaryLotSize: number,
  options?: { signed?: boolean; decimals?: number }
): string {
  const signed = options?.signed ?? false;
  if (unit === "POINTS") {
    const pts = convertPnlByUnit(inrValue, "POINTS", primaryLotSize);
    const dec = options?.decimals ?? 2;
    const prefix = signed ? (pts > 0 ? "+" : pts < 0 ? "-" : "") : pts < 0 ? "-" : "";
    return `${prefix}${Math.abs(pts).toFixed(dec)} pts`;
  }
  const dec = options?.decimals ?? 0;
  return signed ? formatSignedInr(inrValue, dec) : formatInr(inrValue, dec);
}

export function formatCompactOi(oi: number): string {
  const abs = Math.abs(oi);
  const sign = oi < 0 ? "-" : "";
  if (abs >= 10_000_000) return `${sign}${(abs / 10_000_000).toFixed(2)}Cr`;
  if (abs >= 100_000) return `${sign}${(abs / 100_000).toFixed(2)}L`;
  if (abs >= 1_000) return `${sign}${(abs / 1_000).toFixed(1)}K`;
  return String(oi);
}

export function formatSignedCompactOi(oi: number): string {
  const prefix = oi > 0 ? "+" : "";
  return `${prefix}${formatCompactOi(oi)}`;
}

export function formatIstDateTime(iso: string): string {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(d) + " IST";
}

/** "03 Nov, 09:16" in Indian time. */
export function formatIstShort(iso: string | null | undefined): string {
  const d = iso ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return "--";
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(d);
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${get("day")} ${get("month").slice(0, 3)}, ${get("hour")}:${get("minute")}`;
}

export function getIstDateStr(dateOrIso?: Date | string | null): string {
  const dt =
    dateOrIso == null
      ? new Date()
      : typeof dateOrIso === "string"
        ? new Date(dateOrIso)
        : dateOrIso;
  const safe = Number.isNaN(dt.getTime()) ? new Date() : dt;
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(safe);
}

export function shiftIstDateStr(dateStr: string, deltaDays: number): string {
  const parts = dateStr.split("-").map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return getIstDateStr();
  const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2] + deltaDays));
  return dt.toISOString().slice(0, 10);
}

export function shiftIstMonthsStr(dateStr: string, deltaMonths: number): string {
  const parts = dateStr.split("-").map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return getIstDateStr();
  const targetYear = parts[0];
  const targetMonthIdx = parts[1] - 1 + deltaMonths;
  const normalized = new Date(Date.UTC(targetYear, targetMonthIdx, 1));
  const daysInTargetMonth = new Date(
    Date.UTC(normalized.getUTCFullYear(), normalized.getUTCMonth() + 1, 0)
  ).getUTCDate();
  const clampedDay = Math.min(parts[2], daysInTargetMonth);
  return new Date(
    Date.UTC(normalized.getUTCFullYear(), normalized.getUTCMonth(), clampedDay)
  )
    .toISOString()
    .slice(0, 10);
}

export function formatShortExpiry(expiryIso: string): string {
  const parts = expiryIso.split("-");
  if (parts.length !== 3) return expiryIso;
  const d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
  }).format(d);
}


/** "05 Jan 2027" for "2027-01-05". The day is written out, so no time zone can move it. */
export function formatDay(day: string | null | undefined): string {
  return day && /^\d{4}-\d{2}-\d{2}$/.test(day) ? `${formatShortExpiry(day)} ${day.slice(0, 4)}` : (day ?? "--");
}

/** "26,184.5": a price grouped the Indian way. */
export function formatPrice(value: number, digits: number): string {
  return value.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** "NIFTY 05 Jan 26300 CE" for "NSE_FNO:NIFTY:2027-01-05:26300:CE". */
export function contractName(contractId: string): string {
  const [, symbol, expiry, ...rest] = contractId.split(":");
  return expiry && rest.length > 0 ? [symbol, formatShortExpiry(expiry), ...rest].join(" ") : contractId;
}

/** Green for a profit, red for a loss, neither for nothing. */
export function pnlColor(value: number): string {
  return value > 0 ? "text-emerald-400" : value < 0 ? "text-rose-400" : "text-slate-300";
}
