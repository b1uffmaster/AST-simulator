import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { Account, Order, OrderSide, OrderType, Quote, TimeInForce } from '../types';

interface Props {
  account?: Account;
  symbol: string;
  quote?: Quote;
  onOrderResult: (order: Order) => void;
}

export function OrderTicket({ account, symbol, quote, onOrderResult }: Props) {
  const [side, setSide] = useState<OrderSide>('BUY');
  const [orderType, setOrderType] = useState<OrderType>('MARKET');
  const [tif, setTif] = useState<TimeInForce>('DAY');
  const [quantity, setQuantity] = useState('10');
  const [limitPrice, setLimitPrice] = useState('');
  const [stopPrice, setStopPrice] = useState('');
  const [extendedHours, setExtendedHours] = useState(false);
  const [attachSL, setAttachSL] = useState('');
  const [attachTP, setAttachTP] = useState('');
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (quote) {
      const ref = side === 'BUY' ? Number(quote.ask_price) : Number(quote.bid_price);
      if (!limitPrice) setLimitPrice(ref.toFixed(2));
    }
  }, [symbol]);

  const refPrice = quote
    ? Number(side === 'BUY' ? quote.ask_price : quote.bid_price)
    : 0;
  const qtyNum = Number(quantity) || 0;
  const estPrice =
    orderType === 'LIMIT' && limitPrice
      ? Number(limitPrice)
      : (orderType === 'STOP_LOSS' || orderType === 'TAKE_PROFIT') && stopPrice
      ? Number(stopPrice)
      : refPrice;

  const estNotional = qtyNum * estPrice;
  const estComm = qtyNum > 0 ? Math.min(estNotional * 0.01, Math.max(1.0, qtyNum * 0.005)) : 0;
  const estSlip = orderType === 'MARKET' ? estNotional * 0.0002 : 0;
  const estSec = side === 'SELL' ? estNotional * 0.0000278 : 0;
  const estTaf = side === 'SELL' ? Math.min(8.3, qtyNum * 0.000166) : 0;
  const estTotalFees = estComm + estSec + estTaf;
  const estTotal = side === 'BUY' ? estNotional + estTotalFees + estSlip : estNotional - estTotalFees - estSlip;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!account) return;
    setBusy(true);
    setFeedback(null);
    try {
      const order = await api.submitOrder({
        account_id: account.account_id,
        symbol,
        side,
        order_type: orderType,
        tif,
        quantity,
        limit_price: orderType === 'LIMIT' ? limitPrice : undefined,
        stop_price: orderType === 'STOP_LOSS' || orderType === 'TAKE_PROFIT' ? stopPrice : undefined,
        extended_hours: extendedHours,
        attach_stop_loss: attachSL || undefined,
        attach_take_profit: attachTP || undefined,
      });
      onOrderResult(order);
      if (order.status === 'REJECTED') {
        setFeedback({ ok: false, text: `已拒绝: ${order.reject_reason}` });
      } else {
        setFeedback({
          ok: true,
          text: `${order.symbol} ${order.side} 已提交 · 状态 ${order.status}${
            order.avg_fill_price ? ` @ $${Number(order.avg_fill_price).toFixed(2)}` : ''
          }`,
        });
      }
    } catch (err) {
      setFeedback({ ok: false, text: String(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel ticket-panel">
      <div className="panel-head">
        <span>模拟下单台 — {symbol}</span>
        <span className="muted num">{account?.account_type ?? '--'}</span>
      </div>
      <form className="ticket-body" onSubmit={handleSubmit}>
        <div className="side-toggle">
          <button type="button" className={`btn ${side === 'BUY' ? 'buy' : ''}`} onClick={() => setSide('BUY')}>
            买入 BUY
          </button>
          <button type="button" className={`btn ${side === 'SELL' ? 'sell' : ''}`} onClick={() => setSide('SELL')}>
            卖出 SELL
          </button>
        </div>

        <div className="form-grid">
          <div className="field">
            <label>订单类型</label>
            <select className="select" value={orderType} onChange={(e) => setOrderType(e.target.value as OrderType)}>
              <option value="MARKET">市价单 (Market)</option>
              <option value="LIMIT">限价单 (Limit)</option>
              <option value="STOP_LOSS">止损单 (Stop-Loss)</option>
              <option value="TAKE_PROFIT">止盈单 (Take-Profit)</option>
            </select>
          </div>
          <div className="field">
            <label>有效期 (TIF)</label>
            <select className="select" value={tif} onChange={(e) => setTif(e.target.value as TimeInForce)}>
              <option value="DAY">当日有效 (DAY)</option>
              <option value="GTC">长期有效 (GTC)</option>
              <option value="IOC">立即成交或取消 (IOC)</option>
              <option value="FOK">全额成交或取消 (FOK)</option>
            </select>
          </div>
        </div>

        <div className="form-grid">
          <div className="field">
            <label>数量 (股)</label>
            <input
              className="input num"
              type="number"
              min="1"
              step="1"
              value={quantity}
              onChange={(e) => setQuantity(e.target.value)}
            />
          </div>
          {orderType === 'LIMIT' ? (
            <div className="field">
              <label>限价 ($)</label>
              <input
                className="input num"
                type="number"
                step="0.01"
                placeholder={refPrice.toFixed(2)}
                value={limitPrice}
                onChange={(e) => setLimitPrice(e.target.value)}
              />
            </div>
          ) : orderType === 'STOP_LOSS' || orderType === 'TAKE_PROFIT' ? (
            <div className="field">
              <label>触发价 ($)</label>
              <input
                className="input num"
                type="number"
                step="0.01"
                placeholder={refPrice.toFixed(2)}
                value={stopPrice}
                onChange={(e) => setStopPrice(e.target.value)}
              />
            </div>
          ) : (
            <div className="field">
              <label>盘口参考价</label>
              <div className="input num muted" style={{ opacity: 0.85 }}>
                ${refPrice.toFixed(2)}
              </div>
            </div>
          )}
        </div>

        <div className="form-grid">
          <div className="field">
            <label>附加止损 (可选 Bracket)</label>
            <input
              className="input num"
              type="number"
              step="0.01"
              placeholder="SL 价格"
              value={attachSL}
              onChange={(e) => setAttachSL(e.target.value)}
            />
          </div>
          <div className="field">
            <label>附加止盈 (可选 Bracket)</label>
            <input
              className="input num"
              type="number"
              step="0.01"
              placeholder="TP 价格"
              value={attachTP}
              onChange={(e) => setAttachTP(e.target.value)}
            />
          </div>
        </div>

        <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5, color: 'var(--muted)' }}>
          <input
            type="checkbox"
            checked={extendedHours}
            onChange={(e) => setExtendedHours(e.target.checked)}
          />
          允许盘前/盘后成交（仅限 Limit 单）
        </label>

        <div className="summary-box num">
          <div className="summary-line">
            <span className="muted">预估成交金额</span>
            <span>${estNotional.toFixed(2)}</span>
          </div>
          <div className="summary-line">
            <span className="muted">预估滑点成本</span>
            <span>${estSlip.toFixed(2)}</span>
          </div>
          <div className="summary-line">
            <span className="muted">预估佣金 + SEC/TAF</span>
            <span>${estTotalFees.toFixed(2)}</span>
          </div>
          <div className="summary-line" style={{ borderTop: '1px solid var(--border)', paddingTop: 4, fontWeight: 700 }}>
            <span>{side === 'BUY' ? '预估总支出' : '预估净回款 (T+1)'}</span>
            <span>${Math.max(0, estTotal).toFixed(2)}</span>
          </div>
          <div className="summary-line">
            <span className="muted">可用购买力 (BP)</span>
            <span style={{ color: '#60a5fa' }}>${Number(account?.buying_power ?? 0).toLocaleString('en-US', { minimumFractionDigits: 2 })}</span>
          </div>
        </div>

        <button className={`btn ${side === 'BUY' ? 'buy' : 'sell'}`} style={{ padding: '9px' }} type="submit" disabled={busy || !account}>
          {busy ? '提交中...' : `确认${side === 'BUY' ? '买入' : '卖出'} ${symbol}`}
        </button>

        {feedback && (
          <div
            style={{
              fontSize: 11.5,
              padding: '6px 8px',
              borderRadius: 6,
              background: feedback.ok ? 'var(--up-bg)' : 'var(--down-bg)',
              color: feedback.ok ? 'var(--up)' : 'var(--down)',
            }}
          >
            {feedback.text}
          </div>
        )}
      </form>
    </section>
  );
}
