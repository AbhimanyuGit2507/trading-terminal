const IST_MS = 5.5 * 3600 * 1000;

/** hh:mm:ss in India, whatever time zone the device is set to. */
export function istTime(ms: number): string {
  return new Date(ms + IST_MS).toISOString().slice(11, 19);
}

export interface TimeAnswer {
  asked: number;
  answered: number;
  server: number;
}

/**
 * How far the device's clock is behind the server's, in ms. The fastest answer is the most exact: the
 * server read its clock somewhere between question and answer, so half the wait is the most it can be off.
 */
export function clockOffset(answers: TimeAnswer[]): number | null {
  const usable = answers.filter((a) => Number.isFinite(a.server) && a.answered >= a.asked);
  if (!usable.length) return null;
  const best = usable.reduce((a, b) => (b.answered - b.asked < a.answered - a.asked ? b : a));
  return best.server - (best.asked + best.answered) / 2;
}
