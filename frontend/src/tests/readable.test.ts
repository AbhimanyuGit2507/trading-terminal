import { describe, expect, it } from "vitest";
import { contractName, formatDay, formatPrice, pnlColor } from "@/lib/format";
import { PAGE_HELP } from "@/lib/help";

describe("dates, prices and names people can read", () => {
  it("writes a stored day out", () => {
    expect(formatDay("2027-01-05")).toBe("05 Jan 2027");
    expect(formatDay(null)).toBe("--");
    expect(formatDay("checking…")).toBe("checking…");
  });

  it("groups prices the Indian way", () => {
    expect(formatPrice(26184.46, 1)).toBe("26,184.5");
    expect(formatPrice(1234567.8, 2)).toBe("12,34,567.80");
  });

  it("names a contract without its technical id", () => {
    expect(contractName("NSE_FNO:NIFTY:2027-01-05:26300:CE")).toBe("NIFTY 05 Jan 26300 CE");
    expect(contractName("NSE_FNO:NIFTY:2027-01-28:FUT")).toBe("NIFTY 28 Jan FUT");
    expect(contractName("something else")).toBe("something else");
  });

  it("shows a zero as neither profit nor loss", () => {
    expect(pnlColor(5)).toContain("emerald");
    expect(pnlColor(-5)).toContain("rose");
    expect(pnlColor(0)).toContain("slate");
  });
});

describe("help", () => {
  it("explains every page", () => {
    for (const [page, help] of Object.entries(PAGE_HELP)) {
      expect(help.what.length, page).toBeGreaterThan(20);
      expect(help.steps.length, page).toBeGreaterThanOrEqual(3);
      expect(help.words.every((w) => w.meaning.length > 0), page).toBe(true);
    }
  });
});
