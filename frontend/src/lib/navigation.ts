import { useSimulatorStore } from "@/stores/simulatorStore";
import { type NavMode, type OrdersView, type PortfolioView, useUiStore } from "@/stores/uiStore";

const KEY = "tradefastly_page";
const RESTORED: NavMode[] = ["home", "intraday", "strategies", "builder", "portfolio", "option_chain", "stocks", "charts", "backtest", "automation", "journal", "accounts"];
const ORDERS = "orders"; // Portfolio with its orders. It used to be a page of its own.

function remember(page: NavMode): void {
  const withOrders = page === "portfolio" && useUiStore.getState().portfolioView === "orders";
  try {
    window.sessionStorage.setItem(KEY, withOrders ? ORDERS : page);
  } catch {
    // Without storage a refresh simply starts in the Builder.
  }
}

/** Open a page. The simulator keeps its own clock, so it is switched on and off with its page. */
export async function goTo(page: NavMode): Promise<void> {
  useUiStore.getState().setNavMode(page);
  remember(page);
  const sim = useSimulatorStore.getState();
  if (page === "simulator" && sim.mode !== "simulator") await sim.setMode("simulator");
  if (page !== "simulator" && sim.mode === "simulator") await sim.setMode("builder");
}

/** Open Portfolio with its strategies, or with its orders. */
export function showPortfolio(view: PortfolioView, orders?: Partial<OrdersView>): Promise<void> {
  const ui = useUiStore.getState();
  ui.setPortfolioView(view);
  if (orders) ui.setOrdersView(orders);
  return goTo("portfolio");
}

/** A refresh stays on the same page; a newly opened app starts in the Builder. */
export function restorePage(): void {
  try {
    const page = window.sessionStorage.getItem(KEY);
    const ui = useUiStore.getState();
    if (page === ORDERS) {
      ui.setPortfolioView("orders");
      ui.setNavMode("portfolio");
    } else if (page && (RESTORED as string[]).includes(page)) ui.setNavMode(page as NavMode);
  } catch {
    // keep the Builder
  }
}
