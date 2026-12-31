import { useSimulatorStore } from "@/stores/simulatorStore";
import { type NavMode, useUiStore } from "@/stores/uiStore";

const KEY = "tradefastly_page";
const RESTORED: NavMode[] = ["home", "intraday", "strategies", "orders", "builder", "portfolio", "option_chain", "stocks", "charts", "backtest", "automation", "journal", "accounts"];

/** Open a page. The simulator keeps its own clock, so it is switched on and off with its page. */
export async function goTo(page: NavMode): Promise<void> {
  useUiStore.getState().setNavMode(page);
  try {
    window.sessionStorage.setItem(KEY, page);
  } catch {
    // Without storage a refresh simply starts in the Builder.
  }
  const sim = useSimulatorStore.getState();
  if (page === "simulator" && sim.mode !== "simulator") await sim.setMode("simulator");
  if (page !== "simulator" && sim.mode === "simulator") await sim.setMode("builder");
}

/** A refresh stays on the same page; a newly opened app starts in the Builder. */
export function restorePage(): void {
  try {
    const page = window.sessionStorage.getItem(KEY) as NavMode | null;
    if (page && RESTORED.includes(page)) useUiStore.getState().setNavMode(page);
  } catch {
    // keep the Builder
  }
}
