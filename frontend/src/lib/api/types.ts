import type { components } from "@shared/types/api";

export type ApiSchemas = components["schemas"];

/** NIFTY, BANKNIFTY, FINNIFTY, SENSEX or the NSE symbol of a stock. */
export type MarketSymbol = ApiSchemas["InstrumentSpecSchema"]["symbol"];
export type ExchangeSegment = ApiSchemas["InstrumentSpecSchema"]["exchange"];
export type OptionSide = ApiSchemas["StrategyLegSchema"]["side"];
export type LegOptionType = ApiSchemas["StrategyLegSchema"]["option_type"];
export type TradingMode = NonNullable<ApiSchemas["BatchOrderRequest"]["trading_mode"]>;
export type ExecutionMode = NonNullable<ApiSchemas["RiskStateResponse"]["active_execution_mode"]>;
export type ProductType = NonNullable<ApiSchemas["RiskStateResponse"]["product_type"]>;
export type BrokerOrderType = NonNullable<ApiSchemas["BatchOrderRequest"]["order_type"]>;
export type SimulatorStepSize = ApiSchemas["SimulatorStepRequest"]["step"];
export type FeedStatus = NonNullable<ApiSchemas["OptionChainSnapshotSchema"]["feed_status"]>;

export type DhanStatusResponse = ApiSchemas["DhanStatusResponse"];
export type DhanTokenSaveRequest = ApiSchemas["DhanTokenSaveRequest"];
export type DhanTotpGenerateRequest = ApiSchemas["DhanTotpGenerateRequest"];

export type RiskStateResponse = ApiSchemas["RiskStateResponse"];
export type RiskConfigUpdateRequest = ApiSchemas["RiskConfigUpdateRequest"];
export type ExecutionModeSwitchRequest = ApiSchemas["ExecutionModeSwitchRequest"];
export type KillSwitchTriggerResponse = ApiSchemas["KillSwitchTriggerResponse"];
export type FundLimitResponse = ApiSchemas["FundLimitResponse"];
export type BrokerActionResponse = ApiSchemas["BrokerActionResponse"];
export type BrokerOrderRecord = ApiSchemas["BrokerOrderRecordSchema"];
export type BrokerPositionRecord = ApiSchemas["BrokerPositionRecordSchema"];
export type BrokerReconcileResponse = ApiSchemas["BrokerReconcileResponse"];
export type EgressIpResponse = ApiSchemas["EgressIpResponse"];

export type HistoryIngestFlag = "WEEK" | "MONTH" | "ALL";
export type HistoryIngestRequest = Omit<ApiSchemas["HistoryIngestRequest"], "expiry_flag"> & {
  expiry_flag?: HistoryIngestFlag;
};
export type HistoryIngestResponse = ApiSchemas["HistoryIngestResponse"] & {
  skipped_windows?: number;
};

export interface IngestJobStatus {
  job_id: string | null;
  status: "idle" | "running" | "completed" | "failed" | "cancelled";
  symbol: MarketSymbol;
  expiry_flag: HistoryIngestFlag;
  from_date: string | null;
  to_date: string | null;
  windows_done: number;
  windows_total: number;
  current_window: string | null;
  bars_written: number;
  files_written: number;
  skipped_windows: number;
  error: string | null;
  available_dates: string[];
}
export type BacktestLegRule = ApiSchemas["BacktestLegRule"];
export type BacktestRunRequest = ApiSchemas["BacktestRunRequest"] & { weekdays: number[] };
export type BacktestRunResponse = ApiSchemas["BacktestRunResponse"];
export type BacktestTradeRecord = ApiSchemas["BacktestTradeRecord"];
export type BreakoutRule = ApiSchemas["BreakoutRule"];
export type VaryField = ApiSchemas["Variation"]["field"];
export type CompareRequest = ApiSchemas["CompareRequest"];
export type CompareResponse = ApiSchemas["CompareResponse"];
export type TogetherRequest = ApiSchemas["TogetherRequest"];
export type TogetherResponse = ApiSchemas["TogetherResponse"];
export type StrategyRule = Omit<ApiSchemas["StrategyRuleSchema"], "request"> & { request: BacktestRunRequest };
export type PaperCheck = ApiSchemas["PaperCheckResponse"];
export type CondorRule = Required<ApiSchemas["CondorRule"]>;
export type CondorTestResponse = ApiSchemas["CondorTestResponse"];
export type SellCheck = ApiSchemas["SellCheckSchema"];
export type EodHistoryStatus = ApiSchemas["EodHistoryStatusSchema"];
export type PaperRule = ApiSchemas["PaperRuleSchema"];
export type PaperTrade = ApiSchemas["PaperTradeSchema"];
export type BacktestEquityPoint = ApiSchemas["BacktestEquityPoint"];
export type RollingStraddleResponse = ApiSchemas["RollingStraddleResponse"];
export type OiProfileResponse = ApiSchemas["OiProfileResponse"];
export type IntradayMtmRequest = ApiSchemas["IntradayMtmRequest"];
export type IntradayMtmResponse = ApiSchemas["IntradayMtmResponse"];

export type InstrumentSpec = ApiSchemas["InstrumentSpecSchema"];
export type ExpiryInfo = ApiSchemas["ExpiryInfoSchema"];
export type LegQuote = ApiSchemas["LegQuoteSchema"];
export type OptionChainRow = ApiSchemas["OptionChainRowSchema"];
export type OptionChainSnapshot = ApiSchemas["OptionChainSnapshotSchema"];
export type StrategyLeg = ApiSchemas["StrategyLegSchema"];
export type AccountCopy = ApiSchemas["AccountCopySchema"];
export type AccountPositions = ApiSchemas["AccountPositionsSchema"];
export type DhanLoginStart = ApiSchemas["DhanQrStartResponse"];
export type DhanLoginStatus = ApiSchemas["DhanQrStatusResponse"];
export type BrokerAccount = ApiSchemas["BrokerAccountSchema"];
export type BrokerAccountUpdate = ApiSchemas["BrokerAccountUpdate"];
export type ClosedLegRecord = ApiSchemas["ClosedLegRecordSchema"];
export type PayoffEvaluateRequest = ApiSchemas["PayoffEvaluateRequest"];
export type PayoffEvaluateResponse = ApiSchemas["PayoffEvaluateResponse"];
export type MarginBreakdown = ApiSchemas["MarginBreakdownSchema"];
export type BatchOrderRequest = ApiSchemas["BatchOrderRequest"];
export type ExecutionResult = ApiSchemas["ExecutionResultSchema"];
export type OrderHistory = ApiSchemas["OrderHistoryResponse"];
export type GuardMode = ApiSchemas["StrategyGuardSchema"]["mode"];
export type GuardLevel = ApiSchemas["GuardLevelSchema"];
export type GuardAlert = ApiSchemas["GuardAlertSchema"];
export type GuardLeg = ApiSchemas["GuardLegSchema"];
export type StrategyGuard = ApiSchemas["StrategyGuardSchema"];
export type GuardsState = ApiSchemas["GuardsStateSchema"];
export type GuardUpdate = Partial<ApiSchemas["GuardUpdate"]>;
export type StrategySlippage = ApiSchemas["StrategySlippageSchema"];
export type DhanSync = ApiSchemas["DhanSyncSchema"];
export type SyncStatus = ApiSchemas["SyncContractSchema"]["status"];
export type OrderLine = ApiSchemas["OrderLineSchema"];
export type MoneyKind = OrderLine["money"];
export type StrategyCreateRequest = ApiSchemas["StrategyCreateRequest"];
export type StrategyUpdateRequest = ApiSchemas["StrategyUpdateRequest"];
export type StrategyResponse = ApiSchemas["StrategyResponse"];
export type AvailableDatesResponse = ApiSchemas["AvailableDatesResponse"];
export type SettledLegEvent = ApiSchemas["SettledLegEventSchema"];
export type SimulatorJumpRequest = ApiSchemas["SimulatorJumpRequest"];
export type SimulatorStepRequest = ApiSchemas["SimulatorStepRequest"];
export type SimulatorStepResponse = ApiSchemas["SimulatorStepResponse"];
export type WsSubscribeMessage = Partial<ApiSchemas["WsSubscribeMessage"]> &
  Pick<ApiSchemas["WsSubscribeMessage"], "action">;
export type Journal = ApiSchemas["JournalResponse"];
export type JournalHabit = ApiSchemas["JournalHabitSchema"];
export type JournalTrade = ApiSchemas["JournalTradeSchema"];
export type DisciplineRules = Required<ApiSchemas["DisciplineRules"]>;
export type DisciplineState = Omit<ApiSchemas["DisciplineStateSchema"], "rules" | "from_tomorrow"> & {
  rules: DisciplineRules;
  from_tomorrow: DisciplineRules | null;
};
export type RuleReplay = ApiSchemas["RuleReplaySchema"];
export type FillQuality = ApiSchemas["FillQualityResponse"];
export type TradeSync = ApiSchemas["TradeSyncResponse"];
export type Approval = ApiSchemas["ApprovalSchema"];
export type CrashDrillResult = ApiSchemas["CrashDrillResponse"];
export type AlertItem = ApiSchemas["AlertSchema"];
export type AlertSettings = ApiSchemas["AlertSettingsSchema"];
export type PriceAlert = ApiSchemas["PriceAlertSchema"];
export type TradeBookName = Journal["book"];
export type Stocks = ApiSchemas["StocksResponse"];
export type StockRow = ApiSchemas["StockRowSchema"];
export type StockDay = ApiSchemas["StockDaySchema"];
export type StockHistory = ApiSchemas["StockHistoryResponse"];
export type StockSync = ApiSchemas["StockSyncSchema"];
export type WsTickFrame = ApiSchemas["WsTickFrameSchema"];

export interface MarketScheduleResponse {
  market_open_ist: string;
  market_close_ist: string;
  trading_weekdays: number[];
  holidays: string[];
  freeze_off_market_hours: boolean;
  auto_ingest_enabled: boolean;
  auto_ingest_time_ist: string;
  last_auto_ingest_date: string | null;
  last_auto_ingest_status: string | null;
  is_market_open_now: boolean;
  market_status_reason: string;
}

export interface MarketScheduleUpdateRequest {
  market_open_ist?: string;
  market_close_ist?: string;
  trading_weekdays?: number[];
  holidays?: string[];
  freeze_off_market_hours?: boolean;
  auto_ingest_enabled?: boolean;
  auto_ingest_time_ist?: string;
}

export type IntradayRule = ApiSchemas["IntradayRule"];
export type IntradayRules = Required<ApiSchemas["IntradayRulesSchema"]>;
export type IntradayPlanLeg = Required<ApiSchemas["IntradayPlanLeg"]>;
export type IntradayPlan = Omit<ApiSchemas["IntradayPlan"], "legs"> & { legs: IntradayPlanLeg[] };
export type IntradayButtons = Omit<Required<ApiSchemas["IntradayButtonsSchema"]>, "plans"> & { plans: IntradayPlan[] };
export type IntradayPress = ApiSchemas["IntradayPress"];
export type IntradayRun = ApiSchemas["IntradayRunSchema"];
export type IntradayRunKey = Pick<ApiSchemas["IntradayPress"], "trading_mode" | "symbol" | "expiry" | "atm_basis" | "account_ids">;
export type IntradayMarker = Pick<ApiSchemas["IntradayMarker"], "id" | "kind" | "button" | "unit" | "level" | "run_id" | "boost" | "match_premium">;
export type RunMode = IntradayRun["mode"];
export type IntradayReady = ApiSchemas["ReadySchema"];
export type ReadyPlan = ApiSchemas["ReadyPlanSchema"];
export type IntradayPractice = ApiSchemas["PracticeSchema"];
export type IntradayLevel = ApiSchemas["IntradayLevelSchema"];
export type IntradayLevelCreate = Partial<ApiSchemas["IntradayLevelCreate"]> &
  Pick<ApiSchemas["IntradayLevelCreate"], "id" | "trading_mode" | "button" | "kind" | "level" | "trades">;
export type IntradayOrders = ApiSchemas["IntradayOrdersSchema"];
export type IntradayState = Omit<ApiSchemas["IntradayStateSchema"], "rules" | "buttons"> & {
  rules: IntradayRules;
  buttons: IntradayButtons;
};
export type Screener = ApiSchemas["ScreenerResponse"];
export type ScreenerRow = ApiSchemas["ScreenerRowSchema"];
export type SavedScreener = Required<ApiSchemas["SavedScreener"]>;
export type ScreenerField = SavedScreener["sort"];
export type IntradayTrade = ApiSchemas["IntradayTradeSchema"];
export type IntradayTradeUpdate = Partial<ApiSchemas["IntradayTradeUpdate"]>;
export type MinuteCandle = ApiSchemas["MinuteCandleSchema"];
