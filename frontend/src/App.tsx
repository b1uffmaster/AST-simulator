import { useEffect, useState } from 'react';
import { api } from './api/client';
import { AlertsDrawer } from './components/AlertsDrawer';
import { ChartPanel } from './components/ChartPanel';
import { HeaderBar } from './components/HeaderBar';
import { OrderTicket } from './components/OrderTicket';
import { PortfolioTabs } from './components/PortfolioTabs';
import { WatchlistPanel } from './components/WatchlistPanel';
import { ReplayControls } from './components/ReplayControls';
import { AICoachPanel } from './components/AICoachPanel';
import { WorkspaceGrid } from './components/WorkspaceGrid';
import type { ReplayClock } from './types';
import { useMarketStream } from './hooks/useMarketStream';

export default function App() {
  const stream = useMarketStream();
  const [selectedSymbol, setSelectedSymbol] = useState('AAPL');
  const [selectedAccountId, setSelectedAccountId] = useState('acc_cash_01');
  const [alertsOpen, setAlertsOpen] = useState(false);
  const [mode, setMode] = useState<'LIVE' | 'REPLAY'>('LIVE');
  const [replayClock, setReplayClock] = useState<ReplayClock | null>(null);

  useEffect(() => { if (stream.replayClock) setReplayClock(stream.replayClock); }, [stream.replayClock]);

  const accountList = Object.values(stream.accounts).filter((a) => mode === 'REPLAY' ? a.account_id.startsWith('acc_replay_') : !a.account_id.startsWith('acc_replay_'));

  useEffect(() => {
    if (accountList.length === 0 || accountList.some((account) => account.account_id === selectedAccountId)) return;
    const previousType = stream.accounts[selectedAccountId]?.account_type;
    const matchingType = previousType ? accountList.find((account) => account.account_type === previousType) : undefined;
    setSelectedAccountId((matchingType ?? accountList[0]).account_id);
  }, [mode, selectedAccountId, stream.accounts]);

  const activeAccount = stream.accounts[selectedAccountId];
  const accountPositions = Object.values(stream.positions).filter(
    (p) => p.account_id === selectedAccountId,
  );
  const accountOrders = stream.orders.filter((o) => o.account_id === selectedAccountId);
  const accountFills = stream.fills.filter((f) => f.account_id === selectedAccountId);

  const handleAddSymbol = async (sym: string) => {
    await api.subscribeSymbols([sym]);
  };

  const handleResetAccount = async () => {
    if (!activeAccount) return;
    if (!window.confirm(`确定重置「${activeAccount.name}」的资金、持仓和历史订单？`)) return;
    const resetAcc = await api.resetAccount(activeAccount.account_id);
    stream.resetLocalAccount(activeAccount.account_id, resetAcc);
  };

  const workspaceItems = [
    {
      id: 'watchlist', title: '自选列表', cols: 3, rows: 7,
      content: <WatchlistPanel
        quotes={mode === 'REPLAY' ? stream.replayQuotes : stream.quotes}
        selectedSymbol={selectedSymbol}
        onSelectSymbol={setSelectedSymbol}
        onAddSymbol={handleAddSymbol}
      />,
    },
    {
      id: 'chart', title: 'K 线图表', cols: 6, rows: 5,
      content: <ChartPanel
        symbol={selectedSymbol}
        quote={(mode === 'REPLAY' ? stream.replayQuotes : stream.quotes)[selectedSymbol]}
        latestBar={stream.latestBars[`${mode}:${selectedSymbol}:1m`] ?? null}
        latestIndicator={stream.latestIndicators[`${mode}:${selectedSymbol}:1m`] ?? null}
        mode={mode}
        replayEpoch={stream.replayClock?.epoch_id ?? 0}
      />,
    },
    {
      id: 'order-ticket', title: '下单面板', cols: 3, rows: 5,
      content: <OrderTicket
        account={activeAccount}
        symbol={selectedSymbol}
        quote={(mode === 'REPLAY' ? stream.replayQuotes : stream.quotes)[selectedSymbol]}
        onOrderResult={() => {}}
      />,
    },
    {
      id: 'portfolio', title: '账户与持仓', cols: 9, rows: 3,
      content: <PortfolioTabs
        account={activeAccount}
        positions={accountPositions}
        orders={accountOrders}
        fills={accountFills}
        onSelectSymbol={setSelectedSymbol}
      />,
    },
    {
      id: 'replay', title: '回溯控制', cols: 9, rows: 2,
      content: <ReplayControls clock={replayClock} onClock={setReplayClock} onReturnLive={() => setMode('LIVE')} />,
    },
    {
      id: 'ai-coach', title: 'AI 交易教练', cols: 12, rows: 4,
      content: <AICoachPanel evaluations={stream.evaluations.filter((e) => e.mode === mode)} />,
    },
  ];

  return (
    <div className="app-shell">
      <HeaderBar
        connected={stream.connected}
        marketStatus={stream.marketStatus}
        accounts={accountList}
        selectedAccountId={selectedAccountId}
        onSelectAccount={setSelectedAccountId}
        alertCount={stream.alertEvents.length}
        onOpenAlerts={() => setAlertsOpen(true)}
        onResetAccount={handleResetAccount}
      />

      <div className="mode-switch"><button className={mode === 'LIVE' ? 'active' : ''} onClick={() => setMode('LIVE')}>实时模拟</button><button className={mode === 'REPLAY' ? 'active' : ''} onClick={() => setMode('REPLAY')}>历史回溯</button><span>{mode === 'REPLAY' ? '回溯资金与持仓独立于实时账户' : '实时资金与持仓独立于回溯账户'}</span></div>
      <WorkspaceGrid items={workspaceItems} />

      <AlertsDrawer
        open={alertsOpen}
        onClose={() => setAlertsOpen(false)}
        defaultSymbol={selectedSymbol}
        rules={stream.alertRules}
        events={stream.alertEvents}
        onRulesChange={stream.setAlertRules}
      />
    </div>
  );
}
