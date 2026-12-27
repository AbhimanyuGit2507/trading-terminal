import { describe, expect, it } from "vitest";
import { clockOffset, istTime } from "@/lib/clock";

describe("the clock in the corner", () => {
  it("shows the time in India, whatever the device's time zone", () => {
    expect(istTime(Date.UTC(2026, 11, 28, 3, 45, 9))).toBe("09:15:09");
    expect(istTime(Date.UTC(2026, 11, 27, 18, 29, 59, 999))).toBe("23:59:59");
    expect(istTime(Date.UTC(2026, 11, 27, 18, 30, 0))).toBe("00:00:00");
  });

  it("corrects a wrong device clock with the fastest answer", () => {
    const slow = { asked: 1000, answered: 5000, server: 100_000 };
    const fast = { asked: 6000, answered: 6040, server: 66_020 };
    expect(clockOffset([slow, fast])).toBe(60_000);
    expect(clockOffset([fast, slow])).toBe(60_000);
  });

  it("knows nothing without a usable answer", () => {
    expect(clockOffset([])).toBeNull();
    expect(clockOffset([{ asked: 1, answered: 2, server: NaN }])).toBeNull();
    expect(clockOffset([{ asked: 9, answered: 2, server: 5 }])).toBeNull(); // the device's clock was set back meanwhile
  });
});
