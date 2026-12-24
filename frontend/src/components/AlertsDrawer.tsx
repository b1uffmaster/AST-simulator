import { useState } from 'react';
import { Trash2, X } from 'lucide-react';
import { api } from '../api/client';
import type { AlertEvent, AlertRule, AlertType } from '../types';

interface Props {
  open: boolean;
  onClose: () => void;
  defaultSymbol: string;
  rules: AlertRule[];
  events: AlertEvent[];
  onRulesChange: (rules: AlertRule[]) => void;
}

const TYPE_LABEL: Record<AlertType, string> = {
  PRICE_ABOVE: '向上突破 ($)',
  PRICE_BELOW: '向下跌破 ($)',
  VOLUME_SPIKE: '放量异动 (量比 x)',
  EXTENDED_MOVE_PCT: '盘前/盘后波动 (±%)',
};

export function AlertsDrawer({ open, onClose, defaultSymbol, rules, events, onRulesChange }: Props) {
  const [symbol, setSymbol] = useState(defaultSymbol);
  const [alertType, setAlertType] = useState<AlertType>('PRICE_ABOVE');
  const [threshold, setThreshold] = useState('250');

  if (!open) return null;

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    const rule = await api.createAlertRule({
      symbol: symbol.trim().toUpperCase(),
      alert_type: alertType,
      threshold: Number(threshold),
      cooldown_seconds: 60,
    });
    onRulesChange([rule, ...rules]);
  };

  const handleDel = async (ruleId: string) => {
    await api.deleteAlertRule(ruleId);
    onRulesChange(rules.filter((r) => r.rule_id !== ruleId));
  };

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer" onClick={(e) => e.stopPropagation()}>
        <div className="panel-head">
          <span>实时告警中心</span>
          <button className="btn sm ghost" onClick={onClose}><X size={16} /></button>
        </div>
        <div className="drawer-body">
          <form onSubmit={handleAdd} style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: 10, background: 'var(--bg)', borderRadius: 6, border: '1px solid var(--border)' }}>
            <div style={{ fontWeight: 600, fontSize: 12 }}>新增告警规则</div>
            <div className="form-grid">
              <div className="field">
                <label>股票代码</label>
                <input className="input" value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} />
              </div>
              <div className="field">
                <label>阈值</label>
                <input className="input num" type="number" step="0.01" value={threshold} onChange={(e) => setThreshold(e.target.value)} />
              </div>
            </div>
            <select className="select" value={alertType} onChange={(e) => setAlertType(e.target.value as AlertType)}>
              {Object.entries(TYPE_LABEL).map(([k, v]) => (
                <option key={k} value={k}>{v}</option>
              ))}
            </select>
            <button className="btn active" type="submit">创建告警规则</button>
          </form>

          <div>
            <div style={{ fontWeight: 600, marginBottom: 6 }}>生效中规则 ({rules.length})</div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {rules.map((r) => (
                <div key={r.rule_id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '6px 8px', background: 'var(--surface-2)', borderRadius: 6 }}>
                  <div>
                    <div style={{ fontWeight: 600 }}>{r.symbol} · {TYPE_LABEL[r.alert_type]}</div>
                    <div className="muted num" style={{ fontSize: 11 }}>阈值: {r.threshold} · 冷却 {r.cooldown_seconds}s</div>
                  </div>
                  <button className="btn sm ghost" onClick={() => handleDel(r.rule_id)}><Trash2 size={13} /></button>
                </div>
              ))}
            </div>
          </div>

          <div>
            <div style={{ fontWeight: 600, marginBottom: 6 }}>最近触发事件 ({events.length})</div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {events.length === 0 && <div className="muted">暂无告警触发记录</div>}
              {events.map((ev) => (
                <div key={ev.event_id} style={{ padding: '7px 9px', borderRadius: 6, background: 'var(--warn-bg)', border: '1px solid rgba(245,158,11,0.3)' }}>
                  <div style={{ fontSize: 12 }}>{ev.message}</div>
                  <div className="muted num" style={{ fontSize: 10.5, marginTop: 2 }}>
                    {new Date(ev.triggered_at).toLocaleTimeString()} · {ev.session}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
