import type {
  Account,
  AlertEvent,
  AlertRule,
  AlertType,
  Bar,
  EquityPoint,
  Fill,
  IndicatorSnapshot,
  MarketStatus,
  Order,
  OrderSide,
  OrderType,
  Position,
  SettlementLot,
  TimeInForce,
  ReplayClock,
  TradeEvaluation,
} from '../types';

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  });
  if (!resp.ok) {
    const txt = await resp.text();
    throw new Error(txt || `HTTP ${resp.status}`);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  replayStatus: () => jsonFetch<ReplayClock>('/api/replay/status'),
  replayInit: (symbols?: string[]) => jsonFetch<ReplayClock>('/api/replay/init', { method: 'POST', body: JSON.stringify({ symbols }) }),
  replayPlay: (speed: 1 | 5 | 10) => jsonFetch<ReplayClock>('/api/replay/play', { method: 'POST', body: JSON.stringify({ speed }) }),
  replayPause: () => jsonFetch<ReplayClock>('/api/replay/pause', { method: 'POST' }),
  replaySpeed: (speed: 1 | 5 | 10) => jsonFetch<ReplayClock>('/api/replay/speed', { method: 'POST', body: JSON.stringify({ speed }) }),
  replayStep: (minutes = 1) => jsonFetch<ReplayClock>('/api/replay/step', { method: 'POST', body: JSON.stringify({ minutes }) }),
  replaySeek: (target_time: string) => jsonFetch<ReplayClock>('/api/replay/seek', { method: 'POST', body: JSON.stringify({ target_time, reset_portfolio: true }) }),
  aiStatus: () => jsonFetch<{ provider: string; configured: string; gemini_model: string; has_gemini_key: boolean }>('/api/ai/status'),
  aiEvaluations: (mode?: 'LIVE' | 'REPLAY') => jsonFetch<TradeEvaluation[]>(`/api/ai/evaluations?limit=40${mode ? `&mode=${mode}` : ''}`),
  getMarketStatus: () => jsonFetch<MarketStatus>('/api/market-data/status'),
  checkAlpaca: () =>
    jsonFetch<{ ok: boolean; error?: string; account_number?: string; buying_power?: string; equity?: string; status?: string }>(
      '/api/market-data/alpaca-check',
    ),
  subscribeSymbols: (symbols: string[]) =>
    jsonFetch<{ subscribed_symbols: string[] }>('/api/symbols/subscribe', {
      method: 'POST',
      body: JSON.stringify({ symbols }),
    }),
  getBars: (symbol: string, timeframe: '1m' | '1d', limit = 180, mode: 'LIVE' | 'REPLAY' = 'LIVE') =>
    jsonFetch<{ symbol: string; timeframe: '1m' | '1d'; bars: Bar[]; indicators: IndicatorSnapshot[] }>(
      `/api/bars/${encodeURIComponent(symbol)}?timeframe=${timeframe}&limit=${limit}&mode=${mode}`,
    ),
  getAccounts: () => jsonFetch<Account[]>('/api/accounts'),
  updateRisk: (accountId: string, payload: { max_position_pct?: string; auto_stop_loss_pct?: string | null }) =>
    jsonFetch<Account>(`/api/accounts/${accountId}/risk`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  resetAccount: (accountId: string) =>
    jsonFetch<Account>(`/api/accounts/${accountId}/reset`, { method: 'POST' }),
  getEquityCurve: (accountId: string) =>
    jsonFetch<EquityPoint[]>(`/api/accounts/${accountId}/equity-curve?limit=240`),
  getSettlements: (accountId: string) =>
    jsonFetch<SettlementLot[]>(`/api/accounts/${accountId}/settlements`),
  getPositions: (accountId?: string) =>
    jsonFetch<Position[]>(accountId ? `/api/positions?account_id=${accountId}` : '/api/positions'),
  setPositionStop: (accountId: string, symbol: string, stopLossPrice: string | null) =>
    jsonFetch<Position>(`/api/positions/${accountId}/${encodeURIComponent(symbol)}/stop-loss`, {
      method: 'PATCH',
      body: JSON.stringify({ stop_loss_price: stopLossPrice }),
    }),
  submitOrder: (payload: {
    account_id: string;
    symbol: string;
    side: OrderSide;
    order_type: OrderType;
    tif: TimeInForce;
    quantity: string;
    limit_price?: string;
    stop_price?: string;
    extended_hours?: boolean;
    attach_stop_loss?: string;
    attach_take_profit?: string;
  }) =>
    jsonFetch<Order>('/api/orders', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  cancelOrder: (orderId: string) =>
    jsonFetch<Order>(`/api/orders/${orderId}`, { method: 'DELETE' }),
  getFills: (accountId?: string) =>
    jsonFetch<Fill[]>(accountId ? `/api/fills?account_id=${accountId}` : '/api/fills'),
  createAlertRule: (payload: {
    symbol: string;
    alert_type: AlertType;
    threshold: number;
    cooldown_seconds?: number;
    note?: string;
  }) =>
    jsonFetch<AlertRule>('/api/alerts/rules', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  deleteAlertRule: (ruleId: string) =>
    jsonFetch<{ deleted: boolean }>(`/api/alerts/rules/${ruleId}`, { method: 'DELETE' }),
  getAlertEvents: () => jsonFetch<AlertEvent[]>('/api/alerts/events?limit=50'),
};
