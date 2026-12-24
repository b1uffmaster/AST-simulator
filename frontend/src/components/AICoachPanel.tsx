import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { TradeEvaluation } from '../types';

const verdictLabel: Record<string, string> = { REASONABLE: '合理', QUESTIONABLE: '存疑', HIGH_RISK: '高风险' };

export function AICoachPanel({ evaluations }: { evaluations: TradeEvaluation[] }) {
  const [provider, setProvider] = useState('连接中…');
  useEffect(() => { api.aiStatus().then((s) => setProvider(s.provider === 'gemini' ? `Gemini · ${s.gemini_model}` : '规则评估 · 本地')).catch(() => setProvider('状态不可用')); }, []);
  return <section className="ai-panel">
    <header className="ai-panel-head"><div><strong>AI 交易教练</strong><span className="muted">成交后自动评估 · {provider}</span></div><span className="ai-count">{evaluations.length} 条</span></header>
    {evaluations.length === 0 ? <div className="ai-empty">下单成交后，这里会显示时机、风险和策略一致性评估。</div> : <div className="ai-list">{evaluations.slice(0, 8).map((e) => <article className="ai-card" key={e.snapshot_id}>
      <div className="ai-card-top"><strong>{e.symbol}</strong><span>{e.action.replace(/_/g, ' ')}</span><b className={`verdict verdict-${e.verdict ?? 'PENDING'}`}>{e.status === 'PENDING' ? '评估中' : verdictLabel[e.verdict ?? ''] ?? e.status}</b><small>{new Date(e.timestamp).toLocaleString()}</small></div>
      {e.strategy_tag && <div className="ai-strategy">策略：{e.strategy_tag}</div>}
      {e.timing_analysis && <p><b>时机</b> {e.timing_analysis}</p>}
      {e.risk_analysis && <p><b>风险</b> {e.risk_analysis}</p>}
      {e.consistency_analysis && <p><b>纪律</b> {e.consistency_analysis}</p>}
      {!!e.suggestions.length && <ul>{e.suggestions.map((s, i) => <li key={i}>{s}</li>)}</ul>}
      {e.error_message && <p className="replay-error">{e.error_message}</p>}
      <footer>{e.provider} {e.latency_ms != null ? `· ${e.latency_ms} ms` : ''}</footer>
    </article>)}</div>}
  </section>;
}
