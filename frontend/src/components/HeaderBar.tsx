import { Activity, Bell, RefreshCw, Wifi, WifiOff } from 'lucide-react';
import type { Account, MarketStatus } from '../types';

interface Props {
  connected: boolean;
  marketStatus: MarketStatus | null;
  accounts: Account[];
  selectedAccountId: string;
  onSelectAccount: (id: string) => void;
  alertCount: number;
  onOpenAlerts: () => void;
  onResetAccount: () => void;
}

const SESSION_LABELS: Record<string, string> = {
  PRE_MARKET: '盘前 Pre-Mkt',
  REGULAR: '常规交易 RTH',
  AFTER_HOURS: '盘后 After-Hrs',
  CLOSED: '休市 Closed',
};

const fmtUsd = (v?: string) => {
  const n = Number(v ?? 0);
  return `$${n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
};

export function HeaderBar({
  connected,
  marketStatus,
  accounts,
  selectedAccountId,
  onSelectAccount,
  alertCount,
  onOpenAlerts,
  onResetAccount,
}: Props) {
  const acc = accounts.find((a) => a.account_id === selectedAccountId);
  const unreal = Number(acc?.unrealized_pnl ?? 0);
  const real = Number(acc?.realized_pnl ?? 0);
  const maxDdPct = Number(acc?.max_drawdown ?? 0) * 100;
  const session = marketStatus?.session ?? 'CLOSED';
  const provider = marketStatus?.provider ?? 'mock';

  return (
    <>
      <header className="topbar">
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <div className="brand">
            <Activity size={18} color="#3b82f6" />
            <span>Marron 美股模拟终端</span>
          </div>
          <span className={`pill ${connected ? 'live' : 'err'}`}>
            {connected ? <Wifi size={12} /> : <WifiOff size={12} />}
            {connected ? 'WS 已连接' : 'WS 重连中'}
          </span>
          <span className={`pill ${provider === 'alpaca' ? 'live' : 'warn-p'}`}>
            源: {provider.toUpperCase()}
            {marketStatus?.alpaca_feed ? `/${marketStatus.alpaca_feed.toUpperCase()}` : ''}
          </span>
          <span className={`pill ${session === 'REGULAR' ? 'live' : session === 'CLOSED' ? '' : 'warn-p'}`}>
            {SESSION_LABELS[session] ?? session}
          </span>
          <select
            className="select"
            style={{ width: 195, padding: '3px 8px', fontSize: 12 }}
            value={selectedAccountId}
            onChange={(e) => onSelectAccount(e.target.value)}
          >
            {accounts.map((a) => (
              <option key={a.account_id} value={a.account_id}>
                {a.name}
              </option>
            ))}
          </select>
        </div>

        {acc && (
          <div className="kpi-strip">
            <div className="kpi">
              <label>净值 (NAV)</label>
              <span>{fmtUsd(acc.nav)}</span>
            </div>
            <div className="kpi">
              <label>购买力 (BP)</label>
              <span style={{ color: '#60a5fa' }}>{fmtUsd(acc.buying_power)}</span>
            </div>
            <div className="kpi">
              <label>已交割 / T+1 未交割</label>
              <span>
                {fmtUsd(acc.settled_cash)} <span className="muted">/</span> {fmtUsd(acc.unsettled_cash)}
              </span>
            </div>
            <div className="kpi">
              <label>未实现盈亏</label>
              <span className={unreal >= 0 ? 'up' : 'down'}>
                {unreal >= 0 ? '+' : ''}
                {fmtUsd(acc.unrealized_pnl)}
              </span>
            </div>
            <div className="kpi">
              <label>已实现盈亏</label>
              <span className={real >= 0 ? 'up' : 'down'}>
                {real >= 0 ? '+' : ''}
                {fmtUsd(acc.realized_pnl)}
              </span>
            </div>
            <div className="kpi">
              <label>最大回撤</label>
              <span className={maxDdPct > 5 ? 'down' : 'muted'}>{maxDdPct.toFixed(2)}%</span>
            </div>
          </div>
        )}

        <div style={{ display: 'flex', gap: 6 }}>
          <button className="btn" onClick={onOpenAlerts}>
            <Bell size={13} />
            告警
            {alertCount > 0 && <span className="pill err">{alertCount}</span>}
          </button>
          <button className="btn" title="重置当前账户资金与持仓" onClick={onResetAccount}>
            <RefreshCw size={13} />
            重置
          </button>
        </div>
      </header>
      {marketStatus?.notice && (
        <div className="notice-banner">
          <span>{marketStatus.notice}（在项目根目录 .env 配置 ALPACA_API_KEY 与 ALPACA_API_SECRET 后重启即可接入实时行情）</span>
        </div>
      )}
    </>
  );
}
