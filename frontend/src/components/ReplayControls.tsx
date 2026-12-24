import { useRef, useState } from 'react';
import { api } from '../api/client';
import type { ReplayClock } from '../types';

export function ReplayControls({ clock, onClock, onReturnLive }: { clock: ReplayClock | null; onClock: (clock: ReplayClock) => void; onReturnLive: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [seekValue, setSeekValue] = useState('');
  const previousReplayTime = useRef<string | null>(null);
  const run = async (action: () => Promise<ReplayClock>) => {
    setBusy(true); setError('');
    try { onClock(await action()); } catch (e) { setError(e instanceof Error ? e.message : '回溯请求失败'); }
    finally { setBusy(false); }
  };
  const current = clock?.current_time ? new Date(clock.current_time).toLocaleString() : '尚未载入';
  const initialized = !!clock && clock.data_source !== 'unloaded';
  const seekTo = (target: string) => {
    if (!clock) return;
    const previous = clock.current_time;
    void run(async () => {
      const next = await api.replaySeek(target);
      previousReplayTime.current = previous;
      return next;
    });
  };
  const returnLive = async () => {
    if (clock?.state === 'PLAYING') await run(api.replayPause);
    onReturnLive();
  };
  const previousLabel = previousReplayTime.current
    ? new Date(previousReplayTime.current).toLocaleString()
    : '上次回溯时间';
  return <section className="replay-dock">
    <div className="replay-heading"><div><strong>历史回溯</strong><span className="muted">{initialized ? `${clock?.data_source} · ${clock?.session}` : '7 日行情沙盒'}</span></div><b className={clock?.state === 'PLAYING' ? 'replay-live' : ''}>{clock?.state ?? 'PAUSED'}</b></div>
    <div className="replay-controls">
      <button className="btn replay-btn" disabled={busy || !initialized} onClick={() => run(() => api.replayStep(1))}>单步 +1m</button>
      {clock?.state === 'PLAYING'
        ? <button className="btn replay-btn replay-btn-accent" disabled={busy} onClick={() => run(api.replayPause)}>暂停</button>
        : <button className="btn replay-btn replay-btn-accent" disabled={busy} onClick={() => run(() => initialized ? api.replayPlay(clock?.speed ?? 1) : api.replayInit())}>{initialized ? '播放' : '载入回溯'}</button>}
      <button className="btn replay-btn replay-btn-return" disabled={busy} onClick={() => void returnLive()}>回到当前</button>
      <button className="btn replay-btn" disabled={!initialized || !previousReplayTime.current || busy} title={previousReplayTime.current ?? '尚无上次回溯位置'} onClick={() => previousReplayTime.current && seekTo(previousReplayTime.current)}>{previousLabel === '上次回溯时间' ? previousLabel : `上次回溯 · ${previousLabel}`}</button>
      <label className="replay-speed">速度<select value={clock?.speed ?? 1} onChange={(e) => run(() => api.replaySpeed(Number(e.target.value) as 1 | 5 | 10))}><option value="1">1×</option><option value="5">5×</option><option value="10">10×</option></select></label>
      <span className="replay-time">{current}</span>
      <input aria-label="跳转到时间" type="datetime-local" value={seekValue} onChange={(e) => setSeekValue(e.target.value)} />
      <button className="btn replay-btn" disabled={!seekValue || busy} onClick={() => seekTo(new Date(seekValue).toISOString())}>跳转并重置</button>
    </div>
    {error && <div className="replay-error">{error}</div>}
    {initialized && <div className="replay-range">{new Date(clock!.window_start).toLocaleString()} — {new Date(clock!.window_end).toLocaleString()} · {clock!.active_symbols.join(', ')}</div>}
  </section>;
}
