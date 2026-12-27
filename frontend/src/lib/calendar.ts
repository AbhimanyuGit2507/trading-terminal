/** Calendar days as ISO text ("2026-12-24"), so a time zone can never move them. */

const utc = (iso: string) => new Date(`${iso}T00:00:00Z`);
const isoOf = (d: Date) => d.toISOString().slice(0, 10);

export const isDay = (text: string): boolean => /^\d{4}-\d{2}-\d{2}$/.test(text) && !Number.isNaN(utc(text).getTime());

export function addDays(iso: string, days: number): string {
  const d = utc(iso);
  d.setUTCDate(d.getUTCDate() + days);
  return isoOf(d);
}

/** The same day in another month, or that month's last day when it is shorter. */
export function addMonths(iso: string, months: number): string {
  const [y, m, day] = iso.split("-").map(Number);
  const last = new Date(Date.UTC(y, m + months, 0)).getUTCDate();
  return isoOf(new Date(Date.UTC(y, m - 1 + months, Math.min(day, last))));
}

/** 0 for Monday to 6 for Sunday. */
export const weekday = (iso: string): number => (utc(iso).getUTCDay() + 6) % 7;

/** The weeks of a month ("2026-12"), from Monday. Days of other months are null. */
export function monthWeeks(month: string): Array<Array<string | null>> {
  const first = `${month}-01`;
  const count = Number(addDays(addMonths(first, 1), -1).slice(8));
  const cells: Array<string | null> = [
    ...Array<null>(weekday(first)).fill(null),
    ...Array.from({ length: count }, (_, i) => addDays(first, i)),
  ];
  while (cells.length % 7) cells.push(null);
  return Array.from({ length: cells.length / 7 }, (_, i) => cells.slice(i * 7, i * 7 + 7));
}

export function longDay(iso: string): string {
  return new Intl.DateTimeFormat("en-IN", { timeZone: "UTC", day: "2-digit", month: "short", year: "numeric" }).format(
    utc(iso)
  );
}
