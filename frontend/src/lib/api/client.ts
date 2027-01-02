import { clearTerminalKey, getTerminalKey } from "@/lib/auth";
import { logUiEvent } from "@/lib/devLogger";
import type {
  AccountCopy,
  AccountPositions,
  AlertItem,
  AlertSettings,
  Approval,
  AvailableDatesResponse,
  BacktestRunRequest,
  BacktestRunResponse,
  BatchOrderRequest,
  BrokerAccount,
  DhanLoginStart,
  DhanLoginStatus,
  BrokerAccountUpdate,
  BrokerActionResponse,
  BrokerOrderRecord,
  BrokerPositionRecord,
  BrokerReconcileResponse,
  CompareRequest,
  CompareResponse,
  CondorRule,
  CondorTestResponse,
  CrashDrillResult,
  DhanStatusResponse,
  DhanTokenSaveRequest,
  DhanTotpGenerateRequest,
  DisciplineRules,
  DisciplineState,
  EgressIpResponse,
  EodHistoryStatus,
  ExecutionModeSwitchRequest,
  ExecutionResult,
  ExpiryInfo,
  FillQuality,
  FundLimitResponse,
  HistoryIngestRequest,
  HistoryIngestResponse,
  MarketSymbol,
  StockHistory,
  StockSync,
  Stocks,
  IngestJobStatus,
  InstrumentSpec,
  IntradayMtmRequest,
  IntradayMtmResponse,
  IntradayButtons,
  IntradayLevelCreate,
  IntradayOrders,
  IntradayRules,
  IntradayMarker,
  IntradayPractice,
  IntradayPress,
  IntradayReady,
  IntradayRunKey,
  RunMode,
  IntradayState,
  IntradayTrade,
  IntradayTradeUpdate,
  Journal,
  KillSwitchTriggerResponse,
  LegQuote,
  OiProfileResponse,
  OptionChainSnapshot,
  MoneyKind,
  OrderHistory,
  DhanSync,
  GuardsState,
  GuardUpdate,
  StrategySlippage,
  PaperCheck,
  PaperRule,
  PayoffEvaluateRequest,
  PayoffEvaluateResponse,
  PriceAlert,
  RiskConfigUpdateRequest,
  RiskStateResponse,
  RollingStraddleResponse,
  RuleReplay,
  SellCheck,
  SimulatorJumpRequest,
  SimulatorStepRequest,
  SimulatorStepResponse,
  StrategyCreateRequest,
  StrategyRule,
  TogetherRequest,
  TogetherResponse,
  StrategyLeg,
  SavedScreener,
  Screener,
  StrategyResponse,
  StrategyUpdateRequest,
  TradeBookName,
  TradeSync,
} from "./types";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** True when the server clearly said no, so nothing can still be happening on its side. */
export function wasRefused(err: unknown): boolean {
  return err instanceof ApiError && err.status >= 400 && err.status < 500 && err.status !== 409;
}

/** The server's own sentence, or what is wrong with each value it could not accept. */
export function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.every((d) => typeof d?.msg === "string")) {
    return detail.map((d) => `${d.msg.replace(/^(Input|Value error,) ?/, "This value ").replace(/\.$/, "")}.`).join(" ");
  }
  return JSON.stringify(detail);
}

const SLOW_REPORT_EVERY_MS = 60_000;
const slowReportedAt = new Map<string, number>();

/** Each report is itself a request, so a slow server hears about each address once a minute at most. */
function shouldReportSlow(path: string): boolean {
  const key = path.split("?")[0];
  const now = Date.now();
  if (now - (slowReportedAt.get(key) ?? -Infinity) < SLOW_REPORT_EVERY_MS) return false;
  slowReportedAt.set(key, now);
  return true;
}

/** Reading can be asked again. Sending an order must wait for its answer, so it has no limit here. */
const READ_TIMEOUT_MS = 90_000;
const QUICK_TIMEOUT_MS = 20_000;

export async function apiFetch<T>(path: string, init?: RequestInit, timeoutMs?: number): Promise<T> {
  const started = typeof performance !== "undefined" ? performance.now() : 0;
  const termKey = getTerminalKey();
  const limit = timeoutMs ?? (init?.method && init.method !== "GET" ? null : READ_TIMEOUT_MS);
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...(limit !== null && typeof AbortSignal.timeout === "function" ? { signal: AbortSignal.timeout(limit) } : {}),
      ...init,
      headers: {
        ...(init?.body ? { "Content-Type": "application/json" } : {}),
        ...(termKey ? { "X-Terminal-Key": termKey } : {}),
        ...(init?.headers ?? {}),
      },
      cache: "no-store",
    });
  } catch (networkErr) {
    logUiEvent(
      "API",
      `Network failure on ${init?.method ?? "GET"} ${path}: ${
        networkErr instanceof Error ? networkErr.message : String(networkErr)
      }`,
      "error"
    );
    const late = networkErr instanceof Error && networkErr.name === "TimeoutError";
    throw new Error(
      late
        ? "The server took too long to answer. Try again."
        : "The server could not be reached. Check your internet connection and try again."
    );
  }

  const elapsedMs = typeof performance !== "undefined" ? performance.now() - started : 0;
  if (!res.ok) {
    if (res.status === 401 && !path.endsWith("/system/auth-verify")) {
      clearTerminalKey();
      if (typeof window !== "undefined") {
        window.dispatchEvent(new Event("tradefastly-auth-required"));
      }
    }
    let message = `HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      if (errBody?.detail) {
        message = detailText(errBody.detail);
      }
    } catch {
      // ignore non-json body
    }
    logUiEvent(
      "API",
      `${init?.method ?? "GET"} ${path} failed (${res.status}) in ${elapsedMs.toFixed(0)}ms: ${message}`,
      res.status >= 500 ? "error" : "warn"
    );
    throw new ApiError(message, res.status);
  }
  if (elapsedMs >= 500 && shouldReportSlow(path)) {
    logUiEvent(
      "API",
      `Slow response ${init?.method ?? "GET"} ${path} (${elapsedMs.toFixed(0)}ms)`,
      "warn"
    );
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export function getInstruments(asOf?: string): Promise<InstrumentSpec[]> {
  const qs = asOf ? `?as_of=${encodeURIComponent(asOf)}` : "";
  return apiFetch<InstrumentSpec[]>(`/api/v1/market/instruments${qs}`);
}

export function getExpiries(symbol: MarketSymbol, asOf?: string): Promise<ExpiryInfo[]> {
  const params = new URLSearchParams({ symbol });
  if (asOf) params.set("as_of", asOf);
  return apiFetch<ExpiryInfo[]>(`/api/v1/market/expiries?${params.toString()}`);
}

export function getOptionChain(
  symbol: MarketSymbol,
  expiry?: string,
  asOf?: string
): Promise<OptionChainSnapshot> {
  const params = new URLSearchParams({ symbol });
  if (expiry) params.set("expiry", expiry);
  if (asOf) params.set("as_of", asOf);
  return apiFetch<OptionChainSnapshot>(`/api/v1/market/chain?${params.toString()}`);
}

export async function getBatchQuotes(
  contractIds: string[],
  asOf?: string
): Promise<Record<string, LegQuote>> {
  if (contractIds.length === 0) return {};
  const res = await apiFetch<{ as_of: string; quotes: Record<string, LegQuote> }>(
    "/api/v1/market/quotes",
    {
      method: "POST",
      body: JSON.stringify({ contract_ids: contractIds, as_of: asOf ?? null }),
    }
  );
  return res.quotes;
}

export function evaluateAnalytics(
  req: PayoffEvaluateRequest
): Promise<PayoffEvaluateResponse> {
  return apiFetch<PayoffEvaluateResponse>("/api/v1/analytics/evaluate", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function executeOrders(
  req: BatchOrderRequest,
  idempotencyKey?: string
): Promise<ExecutionResult> {
  const key = idempotencyKey ?? crypto.randomUUID();
  return apiFetch<ExecutionResult>("/api/v1/orders/execute", {
    method: "POST",
    headers: {
      "X-Idempotency-Key": key,
    },
    body: JSON.stringify({ ...req, idempotency_key: key }),
  });
}

/** Where every leg of one order batch stands now. 404 if the server never received it. */
export function getOrderBatch(key: string): Promise<ExecutionResult> {
  return apiFetch<ExecutionResult>(`/api/v1/orders/batch/${key}`);
}

export function cancelDhanOrder(
  orderId: string,
  env: "SANDBOX" | "LIVE"
): Promise<BrokerActionResponse> {
  return apiFetch<BrokerActionResponse>(
    `/api/v1/broker/dhan/orders/${encodeURIComponent(orderId)}?env=${env}`,
    { method: "DELETE" }
  );
}

export function modifyDhanOrder(
  orderId: string,
  env: "SANDBOX" | "LIVE",
  req: { price: number; quantity?: number }
): Promise<BrokerActionResponse> {
  return apiFetch<BrokerActionResponse>(
    `/api/v1/broker/dhan/orders/${encodeURIComponent(orderId)}?env=${env}`,
    { method: "PUT", body: JSON.stringify(req) }
  );
}

export function setBrokerLossLimit(): Promise<{ status: string }> {
  return apiFetch<{ status: string }>("/api/v1/broker/dhan/broker-loss-limit", { method: "POST" });
}

export function getOrderHistory(q: {
  since: string | null;
  until: string | null;
  money: "all" | MoneyKind;
  strategy: string | null;
  openOnly: boolean;
  limit: number;
}): Promise<OrderHistory> {
  const params = new URLSearchParams({ money: q.money, open_only: String(q.openOnly), limit: String(q.limit) });
  if (q.since) params.set("since", q.since);
  if (q.until) params.set("until", q.until);
  if (q.strategy) params.set("strategy", q.strategy);
  return apiFetch(`/api/v1/orders/history?${params.toString()}`);
}

export function getGuards(): Promise<GuardsState> {
  return apiFetch("/api/v1/guards");
}

export function saveGuard(strategyId: string, req: GuardUpdate): Promise<GuardsState> {
  return apiFetch(`/api/v1/guards/${strategyId}`, { method: "PUT", body: JSON.stringify(req) });
}

/** "exit" closes what belongs to the level at once. "keep" silences it until the price was back. */
export function answerGuard(strategyId: string, level: string, answer: "exit" | "keep"): Promise<GuardsState> {
  return apiFetch(`/api/v1/guards/${strategyId}/${answer}`, { method: "POST", body: JSON.stringify({ level }) });
}

export function getSlippage(): Promise<StrategySlippage[]> {
  return apiFetch("/api/v1/guards/slippage");
}

export function getDhanSync(): Promise<DhanSync> {
  return apiFetch("/api/v1/guards/dhan-sync");
}

export function getAutomaticReal(): Promise<{ on: boolean }> {
  return apiFetch("/api/v1/guards/automatic-real");
}

export function saveAutomaticReal(on: boolean): Promise<{ on: boolean }> {
  return apiFetch("/api/v1/guards/automatic-real", { method: "PUT", body: JSON.stringify({ on }) });
}

export function listStrategies(): Promise<StrategyResponse[]> {
  return apiFetch<StrategyResponse[]>("/api/v1/strategies");
}

export function getStrategy(id: string): Promise<StrategyResponse> {
  return apiFetch<StrategyResponse>(`/api/v1/strategies/${id}`);
}

export function createStrategy(req: StrategyCreateRequest): Promise<StrategyResponse> {
  return apiFetch<StrategyResponse>("/api/v1/strategies", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function updateStrategy(
  id: string,
  req: StrategyUpdateRequest
): Promise<StrategyResponse> {
  return apiFetch<StrategyResponse>(`/api/v1/strategies/${id}`, {
    method: "PUT",
    body: JSON.stringify(req),
  });
}

export function deleteStrategy(id: string): Promise<void> {
  return apiFetch<void>(`/api/v1/strategies/${id}`, {
    method: "DELETE",
  });
}

export function getAvailableSimulatorDates(symbol: MarketSymbol): Promise<AvailableDatesResponse> {
  return apiFetch<AvailableDatesResponse>(
    `/api/v1/simulator/available-dates?symbol=${encodeURIComponent(symbol)}`
  );
}

export function jumpSimulator(req: SimulatorJumpRequest): Promise<SimulatorStepResponse> {
  return apiFetch<SimulatorStepResponse>("/api/v1/simulator/jump", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function stepSimulator(req: SimulatorStepRequest): Promise<SimulatorStepResponse> {
  return apiFetch<SimulatorStepResponse>("/api/v1/simulator/step", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function getDhanStatus(): Promise<DhanStatusResponse> {
  return apiFetch<DhanStatusResponse>("/api/v1/broker/dhan/status");
}

export function saveDhanToken(req: DhanTokenSaveRequest): Promise<DhanStatusResponse> {
  return apiFetch<DhanStatusResponse>("/api/v1/broker/dhan/token", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function renewDhanToken(): Promise<DhanStatusResponse> {
  return apiFetch<DhanStatusResponse>("/api/v1/broker/dhan/renew", {
    method: "POST",
  });
}

export function generateDhanTotp(req: DhanTotpGenerateRequest): Promise<DhanStatusResponse> {
  return apiFetch<DhanStatusResponse>("/api/v1/broker/dhan/generate-totp", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function disconnectDhan(): Promise<DhanStatusResponse> {
  return apiFetch<DhanStatusResponse>("/api/v1/broker/dhan/disconnect", {
    method: "POST",
  });
}

export function getRiskStatus(): Promise<RiskStateResponse> {
  return apiFetch<RiskStateResponse>("/api/v1/risk/status");
}

export function updateRiskConfig(req: RiskConfigUpdateRequest): Promise<RiskStateResponse> {
  return apiFetch<RiskStateResponse>("/api/v1/risk/config", {
    method: "PUT",
    body: JSON.stringify(req),
  });
}

export function switchExecutionMode(
  req: ExecutionModeSwitchRequest
): Promise<RiskStateResponse> {
  return apiFetch<RiskStateResponse>("/api/v1/risk/mode", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function triggerKillSwitch(reason?: string): Promise<KillSwitchTriggerResponse> {
  return apiFetch<KillSwitchTriggerResponse>("/api/v1/risk/kill-switch", {
    method: "POST",
    body: JSON.stringify(reason ? { reason } : {}),
  });
}

export function unlockKillSwitch(confirmationText: string): Promise<RiskStateResponse> {
  return apiFetch<RiskStateResponse>("/api/v1/risk/unlock", {
    method: "POST",
    body: JSON.stringify({ confirmation_text: confirmationText }),
  });
}

export function getDhanFunds(env?: "SANDBOX" | "LIVE"): Promise<FundLimitResponse> {
  const qs = env ? `?env=${env}` : "";
  return apiFetch<FundLimitResponse>(`/api/v1/broker/dhan/funds${qs}`);
}

export function getDhanBrokerOrders(
  env?: "SANDBOX" | "LIVE"
): Promise<BrokerOrderRecord[]> {
  const qs = env ? `?env=${env}` : "";
  return apiFetch<BrokerOrderRecord[]>(`/api/v1/broker/dhan/orders${qs}`);
}

export function getDhanPositions(
  env?: "SANDBOX" | "LIVE"
): Promise<BrokerPositionRecord[]> {
  const qs = env ? `?env=${env}` : "";
  return apiFetch<BrokerPositionRecord[]>(`/api/v1/broker/dhan/positions${qs}`);
}

export function reconcileDhanOrders(
  env?: "SANDBOX" | "LIVE"
): Promise<BrokerReconcileResponse> {
  const qs = env ? `?env=${env}` : "";
  return apiFetch<BrokerReconcileResponse>(`/api/v1/broker/dhan/reconcile${qs}`, {
    method: "POST",
  });
}

export function getEgressIp(): Promise<EgressIpResponse> {
  return apiFetch<EgressIpResponse>("/api/v1/system/egress-ip");
}

export function ingestDhanHistory(
  req: HistoryIngestRequest
): Promise<HistoryIngestResponse> {
  return apiFetch<HistoryIngestResponse>("/api/v1/simulator/ingest", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function startDhanHistoryIngest(
  req: HistoryIngestRequest
): Promise<IngestJobStatus> {
  return apiFetch<IngestJobStatus>("/api/v1/simulator/ingest/start", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function getDhanIngestStatus(): Promise<IngestJobStatus> {
  return apiFetch<IngestJobStatus>("/api/v1/simulator/ingest/status");
}

export function cancelDhanHistoryIngest(): Promise<IngestJobStatus> {
  return apiFetch<IngestJobStatus>("/api/v1/simulator/ingest/cancel", {
    method: "POST",
  });
}

export function runBacktest(req: BacktestRunRequest): Promise<BacktestRunResponse> {
  return apiFetch<BacktestRunResponse>("/api/v1/backtest/run", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export function compareSettings(req: CompareRequest): Promise<CompareResponse> {
  return apiFetch("/api/v1/backtest/compare", { method: "POST", body: JSON.stringify(req) });
}

export function testTogether(req: TogetherRequest): Promise<TogetherResponse> {
  return apiFetch("/api/v1/backtest/together", { method: "POST", body: JSON.stringify(req) });
}

export function listStrategyRules(): Promise<StrategyRule[]> {
  return apiFetch("/api/v1/strategy-rules");
}

export function saveStrategyRule(name: string, request: BacktestRunRequest, paper: boolean): Promise<StrategyRule> {
  return apiFetch("/api/v1/strategy-rules", { method: "POST", body: JSON.stringify({ name, request, paper }) });
}

export function updateStrategyRule(id: string, change: { name?: string; paper?: boolean }): Promise<StrategyRule> {
  return apiFetch(`/api/v1/strategy-rules/${id}`, { method: "PATCH", body: JSON.stringify(change) });
}

export function deleteStrategyRule(id: string): Promise<void> {
  return apiFetch(`/api/v1/strategy-rules/${id}`, { method: "DELETE" });
}

/** Paper results next to a backtest of the same days. */
export function checkStrategyRule(id: string): Promise<PaperCheck> {
  return apiFetch(`/api/v1/strategy-rules/${id}/check`);
}

export function getRollingStraddle(
  symbol: MarketSymbol,
  tradeDate?: string
): Promise<RollingStraddleResponse> {
  const params = new URLSearchParams({ symbol });
  if (tradeDate) params.set("trade_date", tradeDate);
  return apiFetch<RollingStraddleResponse>(`/api/v1/charts/rolling-straddle?${params.toString()}`);
}

export function getOiProfile(
  symbol: MarketSymbol,
  expiry?: string,
  asOf?: string
): Promise<OiProfileResponse> {
  const params = new URLSearchParams({ symbol });
  if (expiry) params.set("expiry", expiry);
  if (asOf) params.set("as_of", asOf);
  return apiFetch<OiProfileResponse>(`/api/v1/charts/oi-profile?${params.toString()}`);
}

export function getIntradayMtm(
  req: IntradayMtmRequest
): Promise<IntradayMtmResponse> {
  return apiFetch<IntradayMtmResponse>("/api/v1/charts/intraday-mtm", {
    method: "POST",
    body: JSON.stringify(req),
  });
}

export async function pingBackendHealth(timeoutMs = 8000): Promise<boolean> {
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  try {
    const res = await fetch(`${API_BASE}/health`, {
      cache: "no-store",
      signal: controller?.signal,
    });
    return res.ok;
  } catch {
    return false;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

export function getAuthStatus(): Promise<{
  auth_required: boolean;
  environment: "development" | "production";
}> {
  return apiFetch("/api/v1/system/auth-status", undefined, QUICK_TIMEOUT_MS);
}

export function verifyTerminalPasscode(key: string): Promise<{ authenticated: boolean }> {
  return apiFetch("/api/v1/system/auth-verify", {
    method: "POST",
    body: JSON.stringify({ key }),
  }, QUICK_TIMEOUT_MS);
}

export function getMarketSchedule(): Promise<import("./types").MarketScheduleResponse> {
  return apiFetch("/api/v1/system/market-schedule");
}

export function updateMarketSchedule(
  req: import("./types").MarketScheduleUpdateRequest
): Promise<import("./types").MarketScheduleResponse> {
  return apiFetch("/api/v1/system/market-schedule", {
    method: "PUT",
    body: JSON.stringify(req),
  });
}

export function triggerAutoIngestNow(): Promise<{
  ran: boolean;
  date: string;
  total_bars?: number;
  status?: string;
  reason?: string;
}> {
  return apiFetch("/api/v1/system/auto-ingest-now", {
    method: "POST",
  });
}

export function getNseHistoryStatus(): Promise<EodHistoryStatus> {
  return apiFetch("/api/v1/automation/history");
}

export function downloadNseHistory(): Promise<EodHistoryStatus> {
  return apiFetch("/api/v1/automation/history/download", { method: "POST" });
}

export function getSellCheck(): Promise<SellCheck> {
  return apiFetch("/api/v1/automation/sell-check");
}

export function runCondorTest(rule: CondorRule): Promise<CondorTestResponse> {
  return apiFetch("/api/v1/automation/condor/test", {
    method: "POST",
    body: JSON.stringify({ rule }),
  });
}

export function listPaperRules(): Promise<PaperRule[]> {
  return apiFetch("/api/v1/automation/paper");
}

export function startPaperRule(name: string, rule: CondorRule): Promise<PaperRule> {
  return apiFetch("/api/v1/automation/paper", {
    method: "POST",
    body: JSON.stringify({ name, rule }),
  });
}

export function setPaperRuleActive(id: string, active: boolean): Promise<PaperRule> {
  return apiFetch(`/api/v1/automation/paper/${id}`, {
    method: "PATCH",
    body: JSON.stringify({ active }),
  });
}

export function deletePaperRule(id: string): Promise<void> {
  return apiFetch(`/api/v1/automation/paper/${id}`, { method: "DELETE" });
}

export function getJournal(book: TradeBookName, days: number): Promise<Journal> {
  return apiFetch(`/api/v1/journal?book=${book}&days=${days}`);
}

/** Copies the account's trade history from Dhan. Reads only. */
export function syncTrades(days: number): Promise<TradeSync> {
  return apiFetch("/api/v1/journal/sync", { method: "POST", body: JSON.stringify({ days }) });
}

export function saveJournalNote(day: string, note: string): Promise<{ day: string; note: string }> {
  return apiFetch("/api/v1/journal/notes", { method: "PUT", body: JSON.stringify({ day, note }) });
}

export function getRules(): Promise<DisciplineState> {
  return apiFetch("/api/v1/journal/rules");
}

export function saveRules(rules: DisciplineRules): Promise<DisciplineState> {
  return apiFetch("/api/v1/journal/rules", { method: "PUT", body: JSON.stringify(rules) });
}

export function testRules(rules: DisciplineRules, book: TradeBookName, days: number): Promise<RuleReplay> {
  return apiFetch(`/api/v1/journal/rules/test?book=${book}&days=${days}`, { method: "POST", body: JSON.stringify(rules) });
}

export function getFillQuality(days: number): Promise<FillQuality> {
  return apiFetch(`/api/v1/journal/fills?days=${days}`);
}

export function getApproval(): Promise<Approval | null> {
  return apiFetch("/api/v1/journal/approval");
}

export function runCrashDrill(spot: number, asOf: string, legs: StrategyLeg[]): Promise<CrashDrillResult> {
  return apiFetch("/api/v1/analytics/crash-drill", { method: "POST", body: JSON.stringify({ spot, as_of: asOf, legs }) });
}

export function listAlerts(): Promise<AlertItem[]> {
  return apiFetch("/api/v1/alerts");
}

export function getAlertSettings(): Promise<AlertSettings> {
  return apiFetch("/api/v1/alerts/settings");
}

export function updateAlertSettings(change: { muted?: AlertSettings["muted"]; approver?: string; paused?: boolean }): Promise<AlertSettings> {
  return apiFetch("/api/v1/alerts/settings", { method: "PUT", body: JSON.stringify(change) });
}

export function connectTelegram(token: string): Promise<AlertSettings> {
  return apiFetch("/api/v1/alerts/telegram", { method: "POST", body: JSON.stringify({ token }) });
}

export function findTelegramPeople(): Promise<AlertSettings> {
  return apiFetch("/api/v1/alerts/telegram/people", { method: "POST" });
}

export function sendTestAlert(): Promise<void> {
  return apiFetch("/api/v1/alerts/telegram/test", { method: "POST" });
}

export function disconnectTelegram(): Promise<AlertSettings> {
  return apiFetch("/api/v1/alerts/telegram", { method: "DELETE" });
}

export function listPriceAlerts(): Promise<PriceAlert[]> {
  return apiFetch("/api/v1/alerts/prices");
}

export function createPriceAlert(alert: Pick<PriceAlert, "contract_ids" | "direction" | "level">): Promise<PriceAlert> {
  return apiFetch("/api/v1/alerts/prices", { method: "POST", body: JSON.stringify(alert) });
}

export function deletePriceAlert(id: string): Promise<void> {
  return apiFetch(`/api/v1/alerts/prices/${id}`, { method: "DELETE" });
}

export function listAccounts(): Promise<BrokerAccount[]> {
  return apiFetch("/api/v1/accounts");
}

export function addAccount(req: { name: string; lot_multiplier: number }): Promise<BrokerAccount> {
  return apiFetch("/api/v1/accounts", { method: "POST", body: JSON.stringify(req) });
}

export function updateAccount(id: string, change: Partial<BrokerAccountUpdate>): Promise<BrokerAccount> {
  return apiFetch(`/api/v1/accounts/${id}`, { method: "PATCH", body: JSON.stringify(change) });
}

export function removeAccount(id: string): Promise<void> {
  return apiFetch(`/api/v1/accounts/${id}`, { method: "DELETE" });
}

export function saveAccountToken(id: string, req: DhanTokenSaveRequest): Promise<BrokerAccount> {
  return apiFetch(`/api/v1/accounts/${id}/token`, { method: "POST", body: JSON.stringify(req) });
}

export function generateAccountTotp(id: string, req: DhanTotpGenerateRequest): Promise<BrokerAccount> {
  return apiFetch(`/api/v1/accounts/${id}/generate-totp`, { method: "POST", body: JSON.stringify(req) });
}

/** Logging in on Dhan's own page, from a QR code. `account` is "main" or an account's id. */
export function startDhanLogin(
  account: string,
  key: { client_id?: string; api_key?: string; api_secret?: string }
): Promise<DhanLoginStart> {
  return apiFetch(`/api/v1/dhan-login/${account}/start`, { method: "POST", body: JSON.stringify(key) });
}

export function getDhanLogin(account: string): Promise<DhanLoginStatus> {
  return apiFetch(`/api/v1/dhan-login/${account}`);
}

export function forgetDhanKey(account: string): Promise<void> {
  return apiFetch(`/api/v1/dhan-login/${account}`, { method: "DELETE" });
}

export function finishDhanLogin(account: string, code: string): Promise<{ connected: boolean }> {
  return apiFetch("/api/v1/dhan-login/return", { method: "POST", body: JSON.stringify({ account, token_id: code }) });
}

export function renewAllTokens(): Promise<{ accounts: AccountCopy[] }> {
  return apiFetch("/api/v1/accounts/renew-tokens", { method: "POST" });
}

export function getAccountFunds(id: string): Promise<FundLimitResponse> {
  return apiFetch(`/api/v1/accounts/${id}/funds`);
}

export function getAccountPositions(id: string, live: boolean): Promise<AccountPositions> {
  return apiFetch(`/api/v1/accounts/${id}/positions?live=${live}`);
}

export function closeAccountTrades(id: string, live: boolean): Promise<AccountCopy> {
  return apiFetch(`/api/v1/accounts/${id}/close?live=${live}`, { method: "POST" });
}

export function stopAccount(id: string): Promise<AccountCopy> {
  return apiFetch(`/api/v1/accounts/${id}/stop`, { method: "POST" });
}

export function unlockAccount(id: string): Promise<BrokerAccount> {
  return apiFetch(`/api/v1/accounts/${id}/unlock`, {
    method: "POST",
    body: JSON.stringify({ confirmation_text: "UNLOCK" }),
  });
}

export function getIntraday(): Promise<IntradayState> {
  return apiFetch("/api/v1/intraday");
}

export function saveIntradayRules(req: IntradayRules): Promise<IntradayRules> {
  return apiFetch("/api/v1/intraday/rules", { method: "PUT", body: JSON.stringify(req) });
}

export function saveIntradayButtons(req: IntradayButtons): Promise<IntradayButtons> {
  return apiFetch("/api/v1/intraday/buttons", { method: "PUT", body: JSON.stringify(req) });
}

export function saveIntradayStocks(symbols: string[]): Promise<{ symbols: string[] }> {
  return apiFetch("/api/v1/intraday/stocks", { method: "PUT", body: JSON.stringify({ symbols }) });
}

export function saveIntradayLevel(req: IntradayLevelCreate): Promise<IntradayState> {
  return apiFetch("/api/v1/intraday/levels", { method: "POST", body: JSON.stringify(req) });
}

export function removeIntradayLevel(id: string): Promise<IntradayState> {
  return apiFetch(`/api/v1/intraday/levels/${id}`, { method: "DELETE" });
}

export function pressIntraday(req: IntradayPress): Promise<IntradayOrders> {
  return apiFetch("/api/v1/intraday/press", { method: "POST", body: JSON.stringify(req) });
}

/** What each button would trade right now. Places nothing. */
export function getIntradayReady(req: IntradayPress): Promise<IntradayReady> {
  return apiFetch("/api/v1/intraday/ready", { method: "POST", body: JSON.stringify(req) });
}

export function getIntradayPractice(): Promise<IntradayPractice> {
  return apiFetch("/api/v1/intraday/practice");
}

/** Close everything from this page, or one strategy, or what one press opened. */
export function exitAllIntraday(
  trading_mode: IntradayPress["trading_mode"],
  only: { run_id?: string; set_id?: string } = {}
): Promise<IntradayOrders> {
  return apiFetch("/api/v1/intraday/exit-all", { method: "POST", body: JSON.stringify({ trading_mode, ...only }) });
}

export function setIntradayMode(key: IntradayRunKey, mode: RunMode): Promise<IntradayState> {
  return apiFetch("/api/v1/intraday/mode", { method: "PUT", body: JSON.stringify({ ...key, mode }) });
}

export function changeIntradayRun(id: string, req: { follows?: boolean; mode?: RunMode }): Promise<IntradayState> {
  return apiFetch(`/api/v1/intraday/runs/${id}`, { method: "PATCH", body: JSON.stringify(req) });
}

/** Open options become part of another strategy. Places nothing. */
export function moveIntradayLegs(
  id: string,
  req: { plan_id: string; legs: Array<{ trade_id: string; leg_id: string }> }
): Promise<IntradayState> {
  return apiFetch(`/api/v1/intraday/runs/${id}/move`, { method: "POST", body: JSON.stringify(req) });
}

export function setIntradayMarker(req: IntradayRunKey & IntradayMarker): Promise<IntradayState> {
  return apiFetch("/api/v1/intraday/markers", { method: "POST", body: JSON.stringify(req) });
}

/** The one click the app asked for at a level. */
export function actOnIntradayLevel(id: string): Promise<IntradayOrders> {
  return apiFetch(`/api/v1/intraday/levels/${id}/act`, { method: "POST" });
}

export function dismissIntradayLevel(id: string): Promise<IntradayState> {
  return apiFetch(`/api/v1/intraday/levels/${id}/dismiss`, { method: "POST" });
}

export function keepIntradayTrade(id: string): Promise<IntradayState> {
  return apiFetch(`/api/v1/intraday/trades/${id}/keep`, { method: "POST" });
}

/** Fill the waiting order now at the market price, or cancel it. */
export function changeIntradayWorking(id: string, action: "FILL" | "CANCEL"): Promise<IntradayState> {
  return apiFetch(`/api/v1/intraday/trades/${id}/working`, { method: "POST", body: JSON.stringify({ do: action }) });
}

export function changeIntradayTrade(
  id: string,
  req: IntradayTradeUpdate
): Promise<IntradayTrade> {
  return apiFetch(`/api/v1/intraday/trades/${id}`, { method: "PATCH", body: JSON.stringify(req) });
}

export function closeIntradayTrade(id: string, part?: { lots: number; out_of: number }): Promise<IntradayTrade> {
  return apiFetch(`/api/v1/intraday/trades/${id}/close`, { method: "POST", body: JSON.stringify(part ?? {}) });
}

export function getScreener(): Promise<Screener> {
  return apiFetch("/api/v1/screener");
}

export function getSavedScreeners(): Promise<{ screeners: SavedScreener[] }> {
  return apiFetch("/api/v1/screener/saved");
}

export function saveScreeners(screeners: SavedScreener[]): Promise<{ screeners: SavedScreener[] }> {
  return apiFetch("/api/v1/screener/saved", { method: "PUT", body: JSON.stringify({ screeners }) });
}

export function getStocks(): Promise<Stocks> {
  return apiFetch<Stocks>("/api/v1/stocks");
}

export function getStockHistory(symbol: string): Promise<StockHistory> {
  return apiFetch<StockHistory>(`/api/v1/stocks/${encodeURIComponent(symbol)}/history`);
}

export function fetchStockHistory(days: number): Promise<StockSync> {
  return apiFetch<StockSync>("/api/v1/stocks/sync", { method: "POST", body: JSON.stringify({ days }) });
}
