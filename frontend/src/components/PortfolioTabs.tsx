import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { Account, EquityPoint, Fill, Order, Position, SettlementLot } from '../types';

interface Props {
  account?: Account;
  positions: Position[];
  orders: Order[];
  fills: Fill[];
  onSelectSymbol: (sym: string) => void;
}

export function PortfolioTabs({ account, positions, orders, fills, onSelectSymbol }: Props) {
  const [tab, setTab] = useState<'positions' | 'orders' | 'fills' | 'risk'>('positions');
  const [equityCurve, setEquityCurve] = useState<EquityPoint[]>([]);
  const [settlements, setSettlements] = useState<SettlementLot[]>([]);
  const [maxPosPct, setMaxPosPct] = useState('25');
  const [autoSlPct, setAutoSlPct] = useState('');
  const [alpacaCheckMsg, setAlpacaCheckMsg] = useState<string | null>(null);
  const [stopDrafts, setStopDrafts] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!account) return;
    setMaxPosPct((Number(account.max_position_pct) * 100).toFixed(1));
    setAutoSlPct(account.auto_stop_loss_pct ? (Number(account.auto_stop_loss_pct) * 100).toFixed(1) : '');
    if (tab === 'risk') {
      api.getEquityCurve(account.account_id).then(setEquityCurve).catch(() => {});
      api.getSettlements(account.account_id).then(setSettlements).catch(() => {});
    }
  }, [account?.account_id, tab]);

  const handleCancel = async (orderId: string) => {
    await api.cancelOrder(orderId);
  };

  const handleQuickClose = async (pos: Position) => {
    if (!account) return;
    const qty = Number(pos.quantity);
    await api.submitOrder({
      account_id: account.account_id,
      symbol: pos.symbol,
      side: qty > 0 ? 'SELL' : 'BUY',
      order_type: 'MARKET',
      tif: 'DAY',
      quantity: String(Math.abs(qty)),
    });
  };

  const handleSavePosStop = async (pos: Position) => {
    if (!account) return;
    const raw = (stopDrafts[pos.symbol] ?? '').trim();
    await api.setPositionStop(account.account_id, pos.symbol, raw ? raw : null);
  };

  const handleSaveRisk = async () => {
    if (!account) return;
    const maxPos = (Number(maxPosPct) / 100).toFixed(4);
    const sl = autoSlPct.trim() ? (Number(autoSlPct) / 100).toFixed(4) : null;
    await api.updateRisk(account.account_id, {
      max_position_pct: maxPos,
      auto_stop_loss_pct: sl,
    });
  };

  const handleAlpacaCheck = async () => {
    setAlpacaCheckMsg('检查中...');
    const res = await api.checkAlpaca();
    if (res.ok) {
      setAlpacaCheckMsg(`连接成功: 账户 ${res.account_number} · 净值 $${res.equity} · 购买力 $${res.buying_power}`);
    } else {
      setAlpacaCheckMsg(`未连接: ${res.error}`);
    }
  };

  // Render simple inline SVG equity curve
  const renderCurve = () => {
    if (equityCurve.length < 2) {
      return <div className="muted" style={{ padding: 12 }}>净值快照积累中（每 30 秒记录一次）...</div>;
    }
    const vals = equityCurve.map((p) => Number(p.nav));
    const min = Math.min(...vals) * 0.999;
    const max = Math.max(...vals) * 1.001;
    const span = Math.max(1, max - min);
    const pts = vals
      .map((v, i) => {
        const x = (i / (vals.length - 1)) * 560;
        const y = 76 - ((v - min) / span) * 68;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(' ');
    const up = vals[vals.length - 1] >= vals[0];
    return (
      <svg viewBox="0 0 560 84" style={{ width: '100%', height: 84, background: '#0b0f17', borderRadius: 6, border: '1px solid var(--border)' }}>
        <polyline fill="none" stroke={up ? '#22c55e' : '#ef4444'} strokeWidth="2" points={pts} />
      </svg>
    );
  };

  return (
    <section className="panel bottom-panel">
      <div className="panel-head">
        <div className="tabs">
          <button className={`tab ${tab === 'positions' ? 'active' : ''}`} onClick={() => setTab('positions')}>
            持仓 ({positions.length})
          </button>
          <button className={`tab ${tab === 'orders' ? 'active' : ''}`} onClick={() => setTab('orders')}>
            订单簿 ({orders.length})
          </button>
          <button className={`tab ${tab === 'fills' ? 'active' : ''}`} onClick={() => setTab('fills')}>
            成交回报 ({fills.length})
          </button>
          <button className={`tab ${tab === 'risk' ? 'active' : ''}`} onClick={() => setTab('risk')}>
            净值 / T+1 / 风控配置
          </button>
        </div>
      </div>

      {tab === 'positions' && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>代码</th>
                <th>股数</th>
                <th>均价 (Cost Basis)</th>
                <th>现价</th>
                <th>市值</th>
                <th>未实现盈亏</th>
                <th>已实现盈亏</th>
                <th>自动止损价</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {positions.length === 0 && (
                <tr><td colSpan={9} className="muted" style={{ textAlign: 'center', padding: 20 }}>暂无持仓</td></tr>
              )}
              {positions.map((p) => {
                const u = Number(p.unrealized_pnl);
                const r = Number(p.realized_pnl);
                return (
                  <tr key={`${p.account_id}:${p.symbol}`}>
                    <td style={{ fontWeight: 700, cursor: 'pointer' }} onClick={() => onSelectSymbol(p.symbol)}>{p.symbol}</td>
                    <td className="num">{p.quantity}</td>
                    <td className="num">${Number(p.avg_cost).toFixed(2)}</td>
                    <td className="num">${Number(p.market_price).toFixed(2)}</td>
                    <td className="num">${Number(p.market_value).toLocaleString('en-US', { minimumFractionDigits: 2 })}</td>
                    <td className={`num ${u >= 0 ? 'up' : 'down'}`}>
                      {u >= 0 ? '+' : ''}${u.toFixed(2)} ({p.unrealized_pnl_pct}%)
                    </td>
                    <td className={`num ${r >= 0 ? 'up' : 'down'}`}>
                      {r >= 0 ? '+' : ''}${r.toFixed(2)}
                    </td>
                    <td>
                      <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                        <input
                          className="input num"
                          style={{ width: 78, padding: '2px 5px', fontSize: 11 }}
                          placeholder={p.stop_loss_price ?? '未设置'}
                          value={stopDrafts[p.symbol] ?? ''}
                          onChange={(e) => setStopDrafts((d) => ({ ...d, [p.symbol]: e.target.value }))}
                        />
                        <button className="btn sm" onClick={() => handleSavePosStop(p)}>设</button>
                      </div>
                    </td>
                    <td>
                      <button className="btn sm sell" onClick={() => handleQuickClose(p)}>平仓</button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'orders' && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>代码</th>
                <th>方向</th>
                <th>类型/TIF</th>
                <th>数量 (已成/委托)</th>
                <th>委托/触发价</th>
                <th>成交均价</th>
                <th>状态</th>
                <th>手续费 / 滑点</th>
                <th>备注/操作</th>
              </tr>
            </thead>
            <tbody>
              {orders.length === 0 && (
                <tr><td colSpan={10} className="muted" style={{ textAlign: 'center', padding: 20 }}>暂无订单</td></tr>
              )}
              {orders.map((o) => {
                const active = o.status === 'PENDING' || o.status === 'PARTIALLY_FILLED';
                return (
                  <tr key={o.order_id}>
                    <td className="num muted">{new Date(o.created_at).toLocaleTimeString()}</td>
                    <td style={{ fontWeight: 700 }}>{o.symbol}</td>
                    <td className={o.side === 'BUY' ? 'up' : 'down'} style={{ fontWeight: 700 }}>{o.side}</td>
                    <td className="num">{o.order_type}/{o.tif}</td>
                    <td className="num">{o.filled_qty} / {o.quantity}</td>
                    <td className="num">
                      {o.limit_price ? `L $${Number(o.limit_price).toFixed(2)}` : ''}
                      {o.stop_price ? `S $${Number(o.stop_price).toFixed(2)}` : ''}
                      {!o.limit_price && !o.stop_price ? 'MKT' : ''}
                    </td>
                    <td className="num">{o.avg_fill_price ? `$${Number(o.avg_fill_price).toFixed(2)}` : '--'}</td>
                    <td><span className={`st st-${o.status}`}>{o.status}</span></td>
                    <td className="num muted">${Number(o.total_fees).toFixed(2)} / ${Number(o.total_slippage_cost).toFixed(2)}</td>
                    <td>
                      {active ? (
                        <button className="btn sm" onClick={() => handleCancel(o.order_id)}>撤单</button>
                      ) : (
                        <span className="muted" style={{ fontSize: 11 }}>{o.reject_reason ?? o.source_tag}</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'fills' && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>代码</th>
                <th>方向</th>
                <th>数量</th>
                <th>参考价</th>
                <th>成交价</th>
                <th>滑点/股</th>
                <th>佣金</th>
                <th>SEC / TAF</th>
                <th>T+1 交割日</th>
              </tr>
            </thead>
            <tbody>
              {fills.length === 0 && (
                <tr><td colSpan={10} className="muted" style={{ textAlign: 'center', padding: 20 }}>暂无成交记录</td></tr>
              )}
              {fills.map((f) => (
                <tr key={f.fill_id}>
                  <td className="num muted">{new Date(f.executed_at).toLocaleTimeString()}</td>
                  <td style={{ fontWeight: 700 }}>{f.symbol}</td>
                  <td className={f.side === 'BUY' ? 'up' : 'down'}>{f.side}</td>
                  <td className="num">{f.quantity}</td>
                  <td className="num">${Number(f.ref_price).toFixed(2)}</td>
                  <td className="num" style={{ fontWeight: 600 }}>${Number(f.exec_price).toFixed(4)}</td>
                  <td className="num muted">${Number(f.slippage_per_share).toFixed(4)}</td>
                  <td className="num">${Number(f.commission).toFixed(2)}</td>
                  <td className="num muted">${Number(f.sec_fee).toFixed(2)} / ${Number(f.taf_fee).toFixed(2)}</td>
                  <td className="num">{f.settle_date}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'risk' && (
        <div style={{ display: 'grid', gridTemplateColumns: '1.3fr 1fr', gap: 14, padding: 12, overflow: 'auto', flex: 1 }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ fontWeight: 600, fontSize: 12 }}>账户净值曲线 (Equity Curve)</div>
            {renderCurve()}
            <div style={{ fontWeight: 600, fontSize: 12, marginTop: 4 }}>T+1 交割流水 ({settlements.length})</div>
            <div className="muted num" style={{ fontSize: 11, maxHeight: 75, overflowY: 'auto' }}>
              {settlements.length === 0 ? '暂无卖出待交割资金' : settlements.map((s) => (
                <div key={s.lot_id} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 0' }}>
                  <span>{s.symbol} · 交割日 {s.settle_date}</span>
                  <span className={s.settled ? 'up' : 'warn'}>
                    ${Number(s.amount).toFixed(2)} ({s.settled ? '已交割' : 'T+1 待交割'})
                  </span>
                </div>
              ))}
            </div>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ fontWeight: 600, fontSize: 12 }}>风控参数与 Alpaca 连通性</div>
            <div className="form-grid">
              <div className="field">
                <label>单笔仓位上限 (% NAV)</label>
                <input className="input num" type="number" step="1" value={maxPosPct} onChange={(e) => setMaxPosPct(e.target.value)} />
              </div>
              <div className="field">
                <label>全局自动止损 (% 浮亏, 留空关闭)</label>
                <input className="input num" type="number" step="0.5" placeholder="例如 5" value={autoSlPct} onChange={(e) => setAutoSlPct(e.target.value)} />
              </div>
            </div>
            <button className="btn active" onClick={handleSaveRisk}>保存风控规则</button>
            <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
              <button className="btn" onClick={handleAlpacaCheck}>检测 Alpaca Paper API Key</button>
              {alpacaCheckMsg && <div className="muted num" style={{ fontSize: 11 }}>{alpacaCheckMsg}</div>}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
