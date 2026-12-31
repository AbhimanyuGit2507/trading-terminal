"use client";

import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { Problem, QUIET_BUTTON } from "@/components/ui/panel";
import { cancelDhanOrder, getDhanBrokerOrders, getDhanPositions, modifyDhanOrder, reconcileDhanOrders } from "@/lib/api/client";
import { copiesText, hasCopyProblem } from "@/lib/accounts";
import type { BrokerActionResponse, BrokerOrderRecord, BrokerPositionRecord } from "@/lib/api/types";
import { formatSignedInr, pnlColor } from "@/lib/format";
import { useRiskStore } from "@/stores/riskStore";

const WORKING = new Set(["PENDING", "TRANSIT", "PART_TRADED"]);

/** What Dhan itself says about today, with the ways to change a waiting order. */
export function DhanAccount() {
  const executionMode = useRiskStore((s) => s.executionMode);
  const [brokerOrders, setBrokerOrders] = useState<BrokerOrderRecord[]>([]);
  const [positions, setPositions] = useState<BrokerPositionRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [brokerError, setBrokerError] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  // Looking is always safe, so show the real account unless the sandbox is being used.
  const env: "SANDBOX" | "LIVE" = executionMode === "DHAN_SANDBOX" ? "SANDBOX" : "LIVE";

  const refreshBrokerData = async () => {
    setLoading(true);
    setBrokerError(null);
    try {
      const [pos, ord] = await Promise.all([
        getDhanPositions(env),
        getDhanBrokerOrders(env),
      ]);
      setPositions(pos);
      setBrokerOrders(ord);
    } catch (err) {
      setBrokerError(
        err instanceof Error ? err.message : "Dhan gave no answer."
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refreshBrokerData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [env]);

  const handleSyncReconcile = async () => {
    setLoading(true);
    setBrokerError(null);
    try {
      const res = await reconcileDhanOrders(env);
      setBrokerOrders(res.orders);
      setPositions(res.positions);
      setSyncNotice(`Read ${res.orders.length} orders from Dhan; ${res.updated_orders} changed here.`);
    } catch (err) {
      setBrokerError(err instanceof Error ? err.message : "Dhan gave no answer");
    } finally {
      setLoading(false);
    }
  };

  const changeOrder = async (action: () => Promise<BrokerActionResponse>) => {
    setLoading(true);
    setBrokerError(null);
    setSyncNotice(null);
    try {
      const res = await action();
      await refreshBrokerData();
      const others = copiesText(res.accounts);
      setSyncNotice(res.message || "Dhan accepted the change.");
      if (hasCopyProblem(res.accounts)) setBrokerError(others);
      else if (others) setSyncNotice(`Dhan accepted the change. ${others}`);
    } catch (err) {
      setBrokerError(err instanceof Error ? err.message : "Dhan refused the change");
      setLoading(false);
    }
  };

  const handleCancelOrder = (order: BrokerOrderRecord) => {
    if (window.confirm(`Cancel the open part of order ${order.order_id} at Dhan?`)) {
      void changeOrder(() => cancelDhanOrder(order.order_id, env));
    }
  };

  const handleModifyOrder = (order: BrokerOrderRecord) => {
    const typed = window.prompt(
      `New limit price for ${order.trading_symbol || order.order_id}`,
      order.price.toFixed(2)
    );
    if (typed === null) return;
    const price = Number(typed);
    if (!(price >= 0.05)) {
      setBrokerError("Enter a price of at least 0.05.");
      return;
    }
    void changeOrder(() => modifyDhanOrder(order.order_id, env, { price }));
  };

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-300">
          {env === "LIVE" ? "Your real account, straight from Dhan." : "Dhan's sandbox: no real money."}
        </p>
        <button type="button" disabled={loading} onClick={() => void handleSyncReconcile()} className={QUIET_BUTTON}>
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Ask Dhan again
        </button>
      </div>
      {syncNotice && <p role="status" className="mt-2 text-xs text-emerald-300">{syncNotice}</p>}
      <Problem text={brokerError} />
        <div className="mt-3 space-y-4 text-xs">
          <div>
            <h2 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              Positions today ({positions.length})
            </h2>
            {positions.length === 0 ? (
              <p className="rounded border border-dashed border-slate-200 py-4 text-center text-slate-500 dark:border-slate-800">
                {loading ? "Loading…" : brokerError ? "Your positions could not be loaded. Look in the Dhan app." : "No positions at Dhan today."}
              </p>
            ) : (
              <div className="overflow-x-auto">
<table className="w-full whitespace-nowrap border border-slate-200 text-xs tabular-nums dark:border-slate-800">
                <thead className="bg-slate-100 text-[11px] uppercase text-slate-600 dark:bg-slate-900 dark:text-slate-400">
                  <tr>
                    <th className="px-2 py-1.5 text-left">Symbol</th>
                    <th className="px-2 py-1.5 text-left">Product</th>
                    <th className="px-2 py-1.5 text-right">Net Qty</th>
                    <th className="px-2 py-1.5 text-right">Buy Avg</th>
                    <th className="px-2 py-1.5 text-right">Sell Avg</th>
                    <th className="px-2 py-1.5 text-right">LTP</th>
                    <th className="px-2 py-1.5 text-right">Profit or loss</th>
                  </tr>
                </thead>
                <tbody>
                  {positions.map((p, idx) => {
                    const mtm = p.realized_profit + p.unrealized_profit;
                    return (
                      <tr key={`${p.security_id}-${idx}`} className="border-t border-slate-800">
                        <td className="px-2 py-1.5 font-mono font-semibold">{p.trading_symbol}</td>
                        <td className="px-2 py-1.5">{p.product_type}</td>
                        <td className="px-2 py-1.5 text-right font-mono">{p.net_qty}</td>
                        <td className="px-2 py-1.5 text-right font-mono">{p.buy_avg.toFixed(2)}</td>
                        <td className="px-2 py-1.5 text-right font-mono">{p.sell_avg.toFixed(2)}</td>
                        <td className="px-2 py-1.5 text-right font-mono">
                          {p.ltp != null ? p.ltp.toFixed(2) : "--"}
                        </td>
                        <td
                          className={`px-2 py-1.5 text-right font-mono font-semibold ${
                            pnlColor(mtm)
                          }`}
                        >
                          {formatSignedInr(mtm)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
</div>
            )}
          </div>

          <div>
            <h2 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              Orders today ({brokerOrders.length})
            </h2>
            {brokerOrders.length === 0 ? (
              <p className="rounded border border-dashed border-slate-200 py-4 text-center text-slate-500 dark:border-slate-800">
                {loading ? "Loading…" : brokerError ? "Your orders could not be loaded. Look in the Dhan app." : "No orders at Dhan today."}
              </p>
            ) : (
              <div className="overflow-x-auto">
<table className="w-full whitespace-nowrap border border-slate-200 text-xs tabular-nums dark:border-slate-800">
                <thead className="bg-slate-100 text-[11px] uppercase text-slate-600 dark:bg-slate-900 dark:text-slate-400">
                  <tr>
                    <th className="px-2 py-1.5 text-left">Order ID</th>
                    <th className="px-2 py-1.5 text-left">Symbol</th>
                    <th className="px-2 py-1.5 text-left">Side</th>
                    <th className="px-2 py-1.5 text-right">Qty</th>
                    <th className="px-2 py-1.5 text-right">Price</th>
                    <th className="px-2 py-1.5 text-left">Status</th>
                    <th className="px-2 py-1.5 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {brokerOrders.map((bo) => (
                    <tr key={bo.order_id} className="border-t border-slate-800">
                      <td className="px-2 py-1.5 font-mono">{bo.order_id}</td>
                      <td className="px-2 py-1.5 font-mono">
                        {bo.trading_symbol || `${bo.exchange_segment}:${bo.security_id}`}
                        {bo.is_super_order ? " (SUPER)" : ""}
                      </td>
                      <td className="px-2 py-1.5 font-bold">{bo.transaction_type}</td>
                      <td className="px-2 py-1.5 text-right font-mono">
                        {bo.filled_qty}/{bo.quantity}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono">
                        {(bo.average_traded_price || bo.price).toFixed(2)}
                      </td>
                      <td className="px-2 py-1.5">
                        <span className="font-semibold">{bo.order_status}</span>
                        {bo.oms_error_description && (
                          <div className="text-[11px] text-rose-400">
                            {bo.oms_error_description}
                          </div>
                        )}
                      </td>
                      <td className="whitespace-nowrap px-2 py-1.5 text-right">
                        {WORKING.has(bo.order_status) && !bo.is_super_order && (
                          <span className="inline-flex gap-1">
                            {bo.order_type === "LIMIT" && (
                              <button
                                type="button"
                                disabled={loading}
                                onClick={() => handleModifyOrder(bo)}
                                className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-200 hover:bg-slate-800 disabled:opacity-40"
                              >
                                Change price
                              </button>
                            )}
                            <button
                              type="button"
                              disabled={loading}
                              onClick={() => handleCancelOrder(bo)}
                              className="rounded border border-rose-500/50 bg-rose-950/40 px-2 py-0.5 text-[11px] text-rose-200 hover:bg-rose-900/60 disabled:opacity-40"
                            >
                              Cancel
                            </button>
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
</div>
            )}
          </div>
        </div>
    </div>
  );
}
