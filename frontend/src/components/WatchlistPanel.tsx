import { useState } from 'react';
import { Plus } from 'lucide-react';
import type { Quote } from '../types';

interface Props {
  quotes: Record<string, Quote>;
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
  onAddSymbol: (symbol: string) => Promise<void>;
}

export function WatchlistPanel({ quotes, selectedSymbol, onSelectSymbol, onAddSymbol }: Props) {
  const [ticker, setTicker] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const list = Object.values(quotes).sort((a, b) => a.symbol.localeCompare(b.symbol));

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    const sym = ticker.trim().toUpperCase();
    if (!sym) return;
    setSubmitting(true);
    try {
      await onAddSymbol(sym);
      setTicker('');
      onSelectSymbol(sym);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className="panel watchlist-panel">
      <div className="panel-head">
        <span>自选与 Level 1 盘口 ({list.length})</span>
      </div>
      <form onSubmit={handleAdd} style={{ display: 'flex', gap: 6, padding: '8px 10px', borderBottom: '1px solid var(--border)' }}>
        <input
          className="input"
          placeholder="输入代码如 GOOGL..."
          value={ticker}
          onChange={(e) => setTicker(e.target.value.toUpperCase())}
        />
        <button className="btn active" type="submit" disabled={submitting}>
          <Plus size={14} />
        </button>
      </form>
      <div className="watch-list">
        {list.length === 0 && (
          <div className="muted" style={{ padding: 16, textAlign: 'center' }}>
            等待实时行情推送...
          </div>
        )}
        {list.map((q) => {
          const chg = Number(q.change_pct);
          const up = chg >= 0;
          return (
            <div
              key={q.symbol}
              className={`watch-row ${q.symbol === selectedSymbol ? 'selected' : ''}`}
              onClick={() => onSelectSymbol(q.symbol)}
            >
              <div>
                <div style={{ fontWeight: 700, fontSize: 13 }}>{q.symbol}</div>
                <div className="muted num" style={{ fontSize: 10.5 }}>
                  B {Number(q.bid_price).toFixed(2)} / A {Number(q.ask_price).toFixed(2)}
                </div>
              </div>
              <div style={{ textAlign: 'right' }}>
                <div className={`num ${up ? 'up' : 'down'}`} style={{ fontWeight: 700 }}>
                  ${Number(q.last_price).toFixed(2)}
                </div>
                <div className={`num ${up ? 'up' : 'down'}`} style={{ fontSize: 11 }}>
                  {up ? '+' : ''}
                  {chg.toFixed(2)}%
                </div>
              </div>
              <div className="muted num" style={{ fontSize: 10.5 }}>
                Spread: ${Number(q.spread).toFixed(2)} ({Number(q.spread_bps).toFixed(1)}bp)
              </div>
              <div className="muted num" style={{ textAlign: 'right', fontSize: 10.5 }}>
                Vol {(Number(q.volume) / 1e6).toFixed(2)}M
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
