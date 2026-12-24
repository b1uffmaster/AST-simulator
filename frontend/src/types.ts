export type MarketSession = 'PRE_MARKET' | 'REGULAR' | 'AFTER_HOURS' | 'CLOSED';
export type OrderSide = 'BUY' | 'SELL';
export type OrderType = 'MARKET' | 'LIMIT' | 'STOP_LOSS' | 'TAKE_PROFIT';
export type TimeInForce = 'DAY' | 'GTC' | 'IOC' | 'FOK';
export type OrderStatus =
  | 'PENDING'
  | 'PARTIALLY_FILLED'
  | 'FILLED'
  | 'CANCELED'
  | 'REJECTED'
  | 'EXPIRED';
export type AccountType = 'CASH' | 'MARGIN';
export type AlertType =
  | 'PRICE_ABOVE'
  | 'PRICE_BELOW'
  | 'VOLUME_SPIKE'
  | 'EXTENDED_MOVE_PCT';

export interface MarketStatus {
  provider: string;
  connected: boolean;
  subscribed_symbols: string[];
  last_error: string | null;
  configured_provider: string;
  resolved_provider: string;
  alpaca_feed: string | null;
  session: MarketSession;
  trade_date_et: string;
  notice: string | null;
}

export interface ReplayClock {
  state: 'STOPPED' | 'PLAYING' | 'PAUSED';
  window_start: string;
  window_end: string;
  current_time: string;
  speed: 1 | 5 | 10;
  granularity: '1m';
  session: MarketSession;
  skip_closed_sessions: boolean;
  epoch_id: number;
  active_symbols: string[];
  data_source: string;
}

export interface TradeEvaluation {
  snapshot_id: string;
  mode: 'LIVE' | 'REPLAY';
  account_id: string;
  order_id: string;
  fill_id: string | null;
  action: string;
  symbol: string;
  timestamp: string;
  status: 'PENDING' | 'DONE' | 'ERROR';
  provider: string;
  verdict: 'REASONABLE' | 'QUESTIONABLE' | 'HIGH_RISK' | null;
  confidence: number | null;
  strategy_tag: string | null;
  timing_analysis: string | null;
  risk_analysis: string | null;
  consistency_analysis: string | null;
  suggestions: string[];
  error_message: string | null;
  latency_ms: number | null;
}

export interface Quote {
  symbol: string;
  bid_price: string;
  bid_size: string;
  ask_price: string;
  ask_size: string;
  last_price: string;
  last_size: string;
  volume: string;
  prev_close: string | null;
  session: MarketSession;
  source: string;
  timestamp: string;
  mid_price: string;
  spread: string;
  spread_bps: string;
  change: string;
  change_pct: string;
}

export interface Bar {
  symbol: string;
  timeframe: '1m' | '1d';
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
  vwap: string | null;
  session: MarketSession;
  start_time: string;
  is_closed: boolean;
}

export interface IndicatorSnapshot {
  symbol: string;
  timeframe: '1m' | '1d';
  timestamp: string;
  vwap: number | null;
  sma_20: number | null;
  ema_12: number | null;
  ema_26: number | null;
  rsi_14: number | null;
  macd: number | null;
  macd_signal: number | null;
  macd_hist: number | null;
  volume_sma_20: number | null;
  volume_ratio: number | null;
}

export interface Account {
  account_id: string;
  name: string;
  account_type: AccountType;
  settled_cash: string;
  unsettled_cash: string;
  reserved_cash: string;
  margin_loan: string;
  realized_pnl: string;
  unrealized_pnl: string;
  initial_capital: string;
  nav: string;
  high_water_mark: string;
  max_drawdown: string;
  buying_power: string;
  max_position_pct: string;
  auto_stop_loss_pct: string | null;
  updated_at: string;
}

export interface Position {
  account_id: string;
  symbol: string;
  quantity: string;
  reserved_qty: string;
  avg_cost: string;
  cost_basis: string;
  market_price: string;
  market_value: string;
  unrealized_pnl: string;
  realized_pnl: string;
  stop_loss_price: string | null;
  updated_at: string;
  available_qty: string;
  unrealized_pnl_pct: string;
}

export interface Order {
  order_id: string;
  account_id: string;
  symbol: string;
  side: OrderSide;
  order_type: OrderType;
  tif: TimeInForce;
  quantity: string;
  filled_qty: string;
  remaining_qty: string;
  limit_price: string | null;
  stop_price: string | null;
  is_triggered: boolean;
  extended_hours: boolean;
  avg_fill_price: string | null;
  status: OrderStatus;
  reject_reason: string | null;
  total_commission: string;
  total_fees: string;
  total_slippage_cost: string;
  parent_order_id: string | null;
  oco_group_id: string | null;
  source_tag: string;
  created_at: string;
  updated_at: string;
}

export interface Fill {
  fill_id: string;
  order_id: string;
  account_id: string;
  symbol: string;
  side: OrderSide;
  quantity: string;
  exec_price: string;
  ref_price: string;
  slippage_per_share: string;
  commission: string;
  sec_fee: string;
  taf_fee: string;
  trade_date: string;
  settle_date: string;
  executed_at: string;
}

export interface SettlementLot {
  lot_id: string;
  account_id: string;
  fill_id: string;
  symbol: string;
  amount: string;
  trade_date: string;
  settle_date: string;
  settled: boolean;
}

export interface EquityPoint {
  account_id: string;
  timestamp: string;
  nav: string;
  cash: string;
  drawdown: string;
}

export interface AlertRule {
  rule_id: string;
  symbol: string;
  alert_type: AlertType;
  threshold: number;
  cooldown_seconds: number;
  enabled: boolean;
  note: string;
  created_at: string;
  last_triggered_at: string | null;
}

export interface AlertEvent {
  event_id: string;
  rule_id: string;
  symbol: string;
  alert_type: AlertType;
  message: string;
  value: number;
  threshold: number;
  session: MarketSession;
  triggered_at: string;
}
