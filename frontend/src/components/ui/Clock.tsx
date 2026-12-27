"use client";

import { useEffect, useRef } from "react";
import { clockOffset, istTime, type TimeAnswer } from "@/lib/clock";

const CHECK_EVERY_MS = 10 * 60_000;

async function askTime(): Promise<TimeAnswer | null> {
  const asked = Date.now();
  try {
    const res = await fetch("/api/time", { cache: "no-store", signal: AbortSignal.timeout(3000) });
    const { now } = (await res.json()) as { now: number };
    return { asked, answered: Date.now(), server: Number(now) };
  } catch {
    return null;
  }
}

/** The real time in India, in the top right corner of every screen, also above open windows. */
export function Clock() {
  const box = useRef<HTMLTimeElement>(null);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    let offset = 0;
    let checked = 0;
    let checking = false;
    let timer = 0;
    let gone = false;

    const show = () => {
      window.clearTimeout(timer);
      if (gone) return;
      const now = Date.now() + offset;
      el.textContent = istTime(now);
      timer = window.setTimeout(show, 1000 - (now % 1000) + 5); // just after the next second begins
    };
    const check = async () => {
      if (checking || document.hidden) return;
      checking = true;
      const answers: TimeAnswer[] = [];
      for (let i = 0; i < 3; i++) {
        const answer = await askTime();
        if (answer) answers.push(answer);
        const found = clockOffset(answers);
        if (found !== null) {
          offset = found;
          checked = Date.now();
        }
        show(); // without an answer the device's own clock has to do
      }
      checking = false;
    };
    const back = () => {
      if (document.hidden) return;
      if (checked) show();
      if (Math.abs(Date.now() - checked) > 60_000) void check();
    };

    // Open windows lie above everything else on the page, except what was put there after them.
    const raise = () => {
      if (typeof el.showPopover !== "function") return;
      if (el.matches(":popover-open")) el.hidePopover();
      el.showPopover();
    };
    const windows = new MutationObserver((changes) => {
      if (changes.some((c) => c.target instanceof HTMLDialogElement && c.target.open)) raise();
    });

    raise();
    void check(); // shows no time before the first answer, so never a wrong one from the device
    windows.observe(document.body, { attributes: true, attributeFilter: ["open"], subtree: true });
    const again = window.setInterval(() => void check(), CHECK_EVERY_MS);
    document.addEventListener("visibilitychange", back);
    return () => {
      gone = true;
      window.clearTimeout(timer);
      window.clearInterval(again);
      windows.disconnect();
      document.removeEventListener("visibilitychange", back);
    };
  }, []);

  return (
    <time
      ref={box}
      popover="manual"
      role="timer"
      aria-label="Time in India"
      aria-live="off"
      suppressHydrationWarning
      className="pointer-events-none fixed inset-auto right-3 top-[9px] z-[60] m-0 block select-none rounded-md border border-slate-700 bg-[#0d131f] px-1.5 py-0.5 font-mono text-xs font-bold tabular-nums text-teal-300"
    >
      --:--:--
    </time>
  );
}
