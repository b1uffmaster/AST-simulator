import { useEffect, useRef, useState } from 'react';
import type {
  Account,
  AlertEvent,
  AlertRule,
  Bar,
  Fill,
  IndicatorSnapshot,
  MarketStatus,
  Order,
  Position,
  Quote,
  ReplayClock,
  TradeEvaluation,
} from '../types';

export interface StreamState {
  connected: boolean;
  marketStatus: MarketStatus | null;
  quotes: Record<string, Quote>;
  replayQuotes: Record<string, Quote>;
  accounts: Record<string, Account>;
  positions: Record<string, Position>; // key: `${account_id}:${symbol}`
  orders: Order[];
  fills: Fill[];
  alertRules: AlertRule[];
  alertEvents: AlertEvent[];
  latestBars: Record<string, Bar>;
  latestIndicators: Record<string, IndicatorSnapshot>;
  setAlertRules: React.Dispatch<React.SetStateAction<AlertRule[]>>;
  resetLocalAccount: (accountId: string, newAcc: Account) => void;
  replayClock: ReplayClock | null;
  evaluations: TradeEvaluation[];
}

export function useMarketStream(): StreamState {
  const [connected, setConnected] = useState(false);
  const [marketStatus, setMarketStatus] = useState<MarketStatus | null>(null);
  const [quotes, setQuotes] = useState<Record<string, Quote>>({});
  const [replayQuotes, setReplayQuotes] = useState<Record<string, Quote>>({});
  const [accounts, setAccounts] = useState<Record<string, Account>>({});
  const [positions, setPositions] = useState<Record<string, Position>>({});
  const [orders, setOrders] = useState<Order[]>([]);
  const [fills, setFills] = useState<Fill[]>([]);
  const [alertRules, setAlertRules] = useState<AlertRule[]>([]);
  const [alertEvents, setAlertEvents] = useState<AlertEvent[]>([]);
  const [latestBars, setLatestBars] = useState<Record<string, Bar>>({});
  const [latestIndicators, setLatestIndicators] = useState<Record<string, IndicatorSnapshot>>({});
  const [replayClock, setReplayClock] = useState<ReplayClock | null>(null);
  const [evaluations, setEvaluations] = useState<TradeEvaluation[]>([]);
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    let closed = false;
    let timer: number | undefined;

    const connect = () => {
      const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
      const url = `${proto}://${window.location.host}/ws/stream`;
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onopen = () => setConnected(true);
      ws.onclose = () => {
        setConnected(false);
        if (!closed) {
          timer = window.setTimeout(connect, 2000);
        }
      };
      ws.onerror = () => ws.close();

      ws.onmessage = (evt) => {
        const msg = JSON.parse(evt.data);
        if (msg.type === 'snapshot') {
          setMarketStatus(msg.market_status);
          const qMap: Record<string, Quote> = {};
          for (const q of msg.quotes as Quote[]) qMap[q.symbol] = q;
          setQuotes(qMap);

          const aMap: Record<string, Account> = {};
          for (const a of msg.accounts as Account[]) aMap[a.account_id] = a;
          setAccounts(aMap);

          const pMap: Record<string, Position> = {};
          for (const p of msg.positions as Position[]) pMap[`${p.account_id}:${p.symbol}`] = p;
          setPositions(pMap);

          setOrders(msg.orders ?? []);
          setFills(msg.fills ?? []);
          setAlertRules(msg.alert_rules ?? []);
          setAlertEvents(msg.alert_events ?? []);
          setReplayClock(msg.replay_clock ?? null);
          const replayAccounts = msg.replay_accounts ?? [];
          if (replayAccounts.length) setAccounts((prev) => ({ ...prev, ...Object.fromEntries(replayAccounts.map((a: Account) => [a.account_id, a])) }));
          if (msg.replay_positions) setPositions((prev) => ({ ...Object.fromEntries(Object.entries(prev).filter(([k]) => !k.startsWith('acc_replay_'))), ...Object.fromEntries((msg.replay_positions as Position[]).map((p) => [`${p.account_id}:${p.symbol}`, p])) }));
          if (msg.replay_orders) setOrders((prev) => [...(msg.replay_orders as Order[]), ...prev.filter((o) => !o.account_id.startsWith('acc_replay_'))]);
          if (msg.replay_fills) setFills((prev) => [...(msg.replay_fills as Fill[]), ...prev.filter((f) => !f.account_id.startsWith('acc_replay_'))]);
          setEvaluations(msg.evaluations ?? []);
        } else if (msg.type === 'replay_clock') {
          if (msg.clock) setReplayClock(msg.clock as ReplayClock);
        } else if (msg.type === 'replay_reset' || msg.type === 'replay_tick' || msg.type === 'replay_exec') {
          if (msg.clock) setReplayClock(msg.clock as ReplayClock);
          if (msg.quotes?.length) setReplayQuotes((prev) => ({ ...prev, ...Object.fromEntries((msg.quotes as Quote[]).map((q) => [q.symbol, q])) }));
          if (msg.bars?.length) setLatestBars((prev) => ({ ...prev, ...Object.fromEntries((msg.bars as Bar[]).map((b) => [`REPLAY:${b.symbol}:${b.timeframe}`, b])) }));
          if (msg.indicators?.length) setLatestIndicators((prev) => ({ ...prev, ...Object.fromEntries((msg.indicators as IndicatorSnapshot[]).map((i) => [`REPLAY:${i.symbol}:${i.timeframe}`, i])) }));
          if (msg.accounts?.length) setAccounts((prev) => ({ ...prev, ...Object.fromEntries((msg.accounts as Account[]).map((a) => [a.account_id, a])) }));
          if (msg.type === 'replay_reset') {
            setPositions((prev) => Object.fromEntries(Object.entries(prev).filter(([k]) => !k.startsWith('acc_replay_'))));
            setOrders((prev) => prev.filter((o) => !o.account_id.startsWith('acc_replay_')));
            setFills((prev) => prev.filter((f) => !f.account_id.startsWith('acc_replay_')));
          }
          if (msg.positions?.length) setPositions((prev) => {
            const next = { ...prev };
            for (const p of msg.positions as Position[]) {
              const key = `${p.account_id}:${p.symbol}`;
              if (Number(p.quantity) === 0) delete next[key];
              else next[key] = p;
            }
            return next;
          });
          if (msg.orders?.length) setOrders((prev) => [...(msg.orders as Order[]), ...prev.filter((o) => !(msg.orders as Order[]).some((n) => n.order_id === o.order_id))].slice(0, 150));
          if (msg.fills?.length) setFills((prev) => [...(msg.fills as Fill[]), ...prev.filter((f) => !(msg.fills as Fill[]).some((n) => n.fill_id === f.fill_id))].slice(0, 150));
        } else if (msg.type === 'ai_evaluation') {
          const evaluation = msg.data as TradeEvaluation;
          setEvaluations((prev) => [evaluation, ...prev.filter((e) => e.snapshot_id !== evaluation.snapshot_id)].slice(0, 40));
        } else if (msg.type === 'batch') {
          if (msg.quotes?.length) {
            setQuotes((prev) => {
              const next = { ...prev };
              for (const q of msg.quotes as Quote[]) next[q.symbol] = q;
              return next;
            });
          }
          if (msg.accounts?.length) {
            setAccounts((prev) => {
              const next = { ...prev };
              for (const a of msg.accounts as Account[]) next[a.account_id] = a;
              return next;
            });
          }
          if (msg.bars?.length) {
            setLatestBars((prev) => ({ ...prev, ...Object.fromEntries((msg.bars as Bar[]).map((b) => [`LIVE:${b.symbol}:${b.timeframe}`, b])) }));
          }
          if (msg.indicators?.length) {
            setLatestIndicators((prev) => ({ ...prev, ...Object.fromEntries((msg.indicators as IndicatorSnapshot[]).map((i) => [`LIVE:${i.symbol}:${i.timeframe}`, i])) }));
          }
          if (msg.events?.length) {
            for (const ev of msg.events as Array<{ type: string; data: unknown }>) {
              if (ev.type === 'order') {
                const o = ev.data as Order;
                setOrders((prev) => {
                  const idx = prev.findIndex((x) => x.order_id === o.order_id);
                  if (idx === -1) return [o, ...prev].slice(0, 150);
                  const copy = [...prev];
                  copy[idx] = o;
                  return copy;
                });
              } else if (ev.type === 'fill') {
                const f = ev.data as Fill;
                setFills((prev) => {
                  if (prev.some((x) => x.fill_id === f.fill_id)) return prev;
                  return [f, ...prev].slice(0, 150);
                });
              } else if (ev.type === 'position') {
                const p = ev.data as Position;
                setPositions((prev) => {
                  const next = { ...prev };
                  const k = `${p.account_id}:${p.symbol}`;
                  if (Number(p.quantity) === 0) delete next[k];
                  else next[k] = p;
                  return next;
                });
              } else if (ev.type === 'alert') {
                const a = ev.data as AlertEvent;
                setAlertEvents((prev) => [a, ...prev].slice(0, 100));
              }
            }
          }
        }
      };
    };

    connect();
    return () => {
      closed = true;
      if (timer) window.clearTimeout(timer);
      wsRef.current?.close();
    };
  }, []);

  const resetLocalAccount = (accountId: string, newAcc: Account) => {
    setAccounts((prev) => ({ ...prev, [accountId]: newAcc }));
    setPositions((prev) => {
      const next: Record<string, Position> = {};
      for (const [k, v] of Object.entries(prev)) {
        if (!k.startsWith(`${accountId}:`)) next[k] = v;
      }
      return next;
    });
    setOrders((prev) => prev.filter((o) => o.account_id !== accountId));
    setFills((prev) => prev.filter((f) => f.account_id !== accountId));
  };

  return {
    connected,
    marketStatus,
    quotes,
    replayQuotes,
    accounts,
    positions,
    orders,
    fills,
    alertRules,
    alertEvents,
    latestBars,
    latestIndicators,
    replayClock,
    evaluations,
    setAlertRules,
    resetLocalAccount,
  };
}
