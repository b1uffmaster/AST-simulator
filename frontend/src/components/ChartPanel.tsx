import { useEffect, useRef, useState } from 'react';
import {
  ColorType,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type Time,
} from 'lightweight-charts';
import { api } from '../api/client';
import type { Bar, IndicatorSnapshot, Quote } from '../types';

interface Props {
  symbol: string;
  quote?: Quote;
  latestBar: Bar | null;
  latestIndicator: IndicatorSnapshot | null;
  mode: 'LIVE' | 'REPLAY';
  replayEpoch: number;
}

const toChartTime = (iso: string): Time => Math.floor(new Date(iso).getTime() / 1000) as Time;

export function ChartPanel({ symbol, quote, latestBar, latestIndicator, mode, replayEpoch }: Props) {
  const [timeframe, setTimeframe] = useState<'1m' | '1d'>('1m');
  const [showVwap, setShowVwap] = useState(true);
  const [showEma, setShowEma] = useState(true);
  const [showSma, setShowSma] = useState(false);
  const [oscillator, setOscillator] = useState<'RSI' | 'MACD'>('MACD');
  const [lastInd, setLastInd] = useState<IndicatorSnapshot | null>(null);

  useEffect(() => {
    if (mode === 'REPLAY' && timeframe !== '1m') setTimeframe('1m');
  }, [mode, timeframe]);

  const mainRef = useRef<HTMLDivElement>(null);
  const subRef = useRef<HTMLDivElement>(null);

  const mainChartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const volRef = useRef<ISeriesApi<'Histogram'> | null>(null);
  const vwapRef = useRef<ISeriesApi<'Line'> | null>(null);
  const ema12Ref = useRef<ISeriesApi<'Line'> | null>(null);
  const ema26Ref = useRef<ISeriesApi<'Line'> | null>(null);
  const sma20Ref = useRef<ISeriesApi<'Line'> | null>(null);

  const subChartRef = useRef<IChartApi | null>(null);
  const rsiRef = useRef<ISeriesApi<'Line'> | null>(null);
  const macdLineRef = useRef<ISeriesApi<'Line'> | null>(null);
  const macdSigRef = useRef<ISeriesApi<'Line'> | null>(null);
  const macdHistRef = useRef<ISeriesApi<'Histogram'> | null>(null);

  // Create charts once
  useEffect(() => {
    if (!mainRef.current || !subRef.current) return;

    const mainChart = createChart(mainRef.current, {
      layout: { background: { type: ColorType.Solid, color: '#0b0f17' }, textColor: '#8b9bb4' },
      grid: { vertLines: { color: '#1a2335' }, horzLines: { color: '#1a2335' } },
      rightPriceScale: { borderColor: '#243045' },
      timeScale: { borderColor: '#243045', timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
    });

    const candle = mainChart.addCandlestickSeries({
      upColor: '#22c55e',
      downColor: '#ef4444',
      borderVisible: false,
      wickUpColor: '#22c55e',
      wickDownColor: '#ef4444',
    });

    const vol = mainChart.addHistogramSeries({
      priceFormat: { type: 'volume' },
      priceScaleId: '',
    });
    vol.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });

    const vwap = mainChart.addLineSeries({ color: '#f59e0b', lineWidth: 1, title: 'VWAP' });
    const ema12 = mainChart.addLineSeries({ color: '#3b82f6', lineWidth: 1, title: 'EMA12' });
    const ema26 = mainChart.addLineSeries({ color: '#a78bfa', lineWidth: 1, title: 'EMA26' });
    const sma20 = mainChart.addLineSeries({ color: '#06b6d4', lineWidth: 1, title: 'SMA20' });

    const subChart = createChart(subRef.current, {
      layout: { background: { type: ColorType.Solid, color: '#0b0f17' }, textColor: '#8b9bb4' },
      grid: { vertLines: { color: '#1a2335' }, horzLines: { color: '#1a2335' } },
      rightPriceScale: { borderColor: '#243045' },
      timeScale: { borderColor: '#243045', timeVisible: true, visible: false },
      height: 110,
    });

    const rsi = subChart.addLineSeries({ color: '#f59e0b', lineWidth: 1, title: 'RSI14' });
    const macdHist = subChart.addHistogramSeries({ priceFormat: { type: 'price', precision: 3 } });
    const macdLine = subChart.addLineSeries({ color: '#3b82f6', lineWidth: 1, title: 'MACD' });
    const macdSig = subChart.addLineSeries({ color: '#ef4444', lineWidth: 1, title: 'Signal' });

    mainChartRef.current = mainChart;
    candleRef.current = candle;
    volRef.current = vol;
    vwapRef.current = vwap;
    ema12Ref.current = ema12;
    ema26Ref.current = ema26;
    sma20Ref.current = sma20;

    subChartRef.current = subChart;
    rsiRef.current = rsi;
    macdHistRef.current = macdHist;
    macdLineRef.current = macdLine;
    macdSigRef.current = macdSig;

    const resize = () => {
      if (mainRef.current) {
        mainChart.applyOptions({
          width: mainRef.current.clientWidth,
          height: mainRef.current.clientHeight,
        });
      }
      if (subRef.current) {
        subChart.applyOptions({ width: subRef.current.clientWidth, height: 110 });
      }
    };
    const ro = new ResizeObserver(resize);
    ro.observe(mainRef.current);
    ro.observe(subRef.current);
    resize();

    return () => {
      ro.disconnect();
      mainChart.remove();
      subChart.remove();
    };
  }, []);

  // Load historical bars & indicators on symbol/timeframe change
  useEffect(() => {
    let active = true;
    api.getBars(symbol, timeframe, 180, mode).then(({ bars, indicators }) => {
      if (!active || !candleRef.current) return;
      const seen = new Set<number>();
      const cData = [];
      const vData = [];
      for (const b of bars) {
        const t = toChartTime(b.start_time) as number;
        if (seen.has(t)) continue;
        seen.add(t);
        const o = Number(b.open);
        const c = Number(b.close);
        cData.push({ time: t as Time, open: o, high: Number(b.high), low: Number(b.low), close: c });
        vData.push({
          time: t as Time,
          value: Number(b.volume),
          color: c >= o ? 'rgba(34,197,94,0.35)' : 'rgba(239,68,68,0.35)',
        });
      }
      candleRef.current.setData(cData);
      volRef.current?.setData(vData);

      const iSeen = new Set<number>();
      const vwapData = [];
      const e12Data = [];
      const e26Data = [];
      const s20Data = [];
      const rsiData = [];
      const mlData = [];
      const msData = [];
      const mhData = [];

      for (const ind of indicators) {
        const t = toChartTime(ind.timestamp) as number;
        if (iSeen.has(t)) continue;
        iSeen.add(t);
        if (ind.vwap != null) vwapData.push({ time: t as Time, value: ind.vwap });
        if (ind.ema_12 != null) e12Data.push({ time: t as Time, value: ind.ema_12 });
        if (ind.ema_26 != null) e26Data.push({ time: t as Time, value: ind.ema_26 });
        if (ind.sma_20 != null) s20Data.push({ time: t as Time, value: ind.sma_20 });
        if (ind.rsi_14 != null) rsiData.push({ time: t as Time, value: ind.rsi_14 });
        if (ind.macd != null) mlData.push({ time: t as Time, value: ind.macd });
        if (ind.macd_signal != null) msData.push({ time: t as Time, value: ind.macd_signal });
        if (ind.macd_hist != null) {
          mhData.push({
            time: t as Time,
            value: ind.macd_hist,
            color: ind.macd_hist >= 0 ? 'rgba(34,197,94,0.6)' : 'rgba(239,68,68,0.6)',
          });
        }
      }

      vwapRef.current?.setData(vwapData);
      ema12Ref.current?.setData(e12Data);
      ema26Ref.current?.setData(e26Data);
      sma20Ref.current?.setData(s20Data);
      rsiRef.current?.setData(rsiData);
      macdLineRef.current?.setData(mlData);
      macdSigRef.current?.setData(msData);
      macdHistRef.current?.setData(mhData);
      setLastInd(indicators[indicators.length - 1] ?? null);
      mainChartRef.current?.timeScale().fitContent();
      subChartRef.current?.timeScale().fitContent();
    }).catch(() => {});
    return () => {
      active = false;
    };
  }, [symbol, timeframe, mode, replayEpoch]);

  // Visibility toggles
  useEffect(() => {
    vwapRef.current?.applyOptions({ visible: showVwap });
    ema12Ref.current?.applyOptions({ visible: showEma });
    ema26Ref.current?.applyOptions({ visible: showEma });
    sma20Ref.current?.applyOptions({ visible: showSma });
  }, [showVwap, showEma, showSma]);

  useEffect(() => {
    const isRsi = oscillator === 'RSI';
    rsiRef.current?.applyOptions({ visible: isRsi });
    macdLineRef.current?.applyOptions({ visible: !isRsi });
    macdSigRef.current?.applyOptions({ visible: !isRsi });
    macdHistRef.current?.applyOptions({ visible: !isRsi });
  }, [oscillator]);

  // Real-time bar update
  useEffect(() => {
    if (!latestBar || latestBar.symbol !== symbol || latestBar.timeframe !== timeframe) return;
    const t = toChartTime(latestBar.start_time);
    const o = Number(latestBar.open);
    const c = Number(latestBar.close);
    try {
      candleRef.current?.update({ time: t, open: o, high: Number(latestBar.high), low: Number(latestBar.low), close: c });
      volRef.current?.update({
        time: t,
        value: Number(latestBar.volume),
        color: c >= o ? 'rgba(34,197,94,0.35)' : 'rgba(239,68,68,0.35)',
      });
    } catch {
      // ignore out-of-order historical seed race
    }
  }, [latestBar, symbol, timeframe]);

  // Real-time indicator update
  useEffect(() => {
    if (!latestIndicator || latestIndicator.symbol !== symbol || latestIndicator.timeframe !== timeframe) return;
    const t = toChartTime(latestIndicator.timestamp);
    setLastInd(latestIndicator);
    try {
      if (latestIndicator.vwap != null) vwapRef.current?.update({ time: t, value: latestIndicator.vwap });
      if (latestIndicator.ema_12 != null) ema12Ref.current?.update({ time: t, value: latestIndicator.ema_12 });
      if (latestIndicator.ema_26 != null) ema26Ref.current?.update({ time: t, value: latestIndicator.ema_26 });
      if (latestIndicator.sma_20 != null) sma20Ref.current?.update({ time: t, value: latestIndicator.sma_20 });
      if (latestIndicator.rsi_14 != null) rsiRef.current?.update({ time: t, value: latestIndicator.rsi_14 });
      if (latestIndicator.macd != null) macdLineRef.current?.update({ time: t, value: latestIndicator.macd });
      if (latestIndicator.macd_signal != null) macdSigRef.current?.update({ time: t, value: latestIndicator.macd_signal });
      if (latestIndicator.macd_hist != null) {
        macdHistRef.current?.update({
          time: t,
          value: latestIndicator.macd_hist,
          color: latestIndicator.macd_hist >= 0 ? 'rgba(34,197,94,0.6)' : 'rgba(239,68,68,0.6)',
        });
      }
    } catch {
      // ignore out-of-order update
    }
  }, [latestIndicator, symbol, timeframe]);

  const chg = Number(quote?.change_pct ?? 0);

  return (
    <section className="panel chart-panel">
      <div className="panel-head" style={{ flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span style={{ fontSize: 15, fontWeight: 700 }}>{symbol}</span>
          {quote && (
            <>
              <span className={`num ${chg >= 0 ? 'up' : 'down'}`} style={{ fontSize: 14, fontWeight: 700 }}>
                ${Number(quote.last_price).toFixed(2)}
              </span>
              <span className={`num ${chg >= 0 ? 'up' : 'down'}`} style={{ fontSize: 12 }}>
                {chg >= 0 ? '+' : ''}
                {Number(quote.change).toFixed(2)} ({chg >= 0 ? '+' : ''}
                {chg.toFixed(2)}%)
              </span>
              <span className="muted num" style={{ fontSize: 11 }}>
                Bid {Number(quote.bid_price).toFixed(2)} × {Number(quote.bid_size)} | Ask{' '}
                {Number(quote.ask_price).toFixed(2)} × {Number(quote.ask_size)} | Spread{' '}
                {Number(quote.spread_bps).toFixed(1)}bp
              </span>
            </>
          )}
        </div>
        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
          <button className={`btn sm ${timeframe === '1m' ? 'active' : ''}`} onClick={() => setTimeframe('1m')}>1m</button>
          <button className={`btn sm ${timeframe === '1d' ? 'active' : ''}`} disabled={mode === 'REPLAY'} title={mode === 'REPLAY' ? '回溯目前按 1 分钟粒度播放' : undefined} onClick={() => setTimeframe('1d')}>1d</button>
          <button className={`btn sm ${showVwap ? 'active' : ''}`} onClick={() => setShowVwap((v) => !v)}>VWAP</button>
          <button className={`btn sm ${showEma ? 'active' : ''}`} onClick={() => setShowEma((v) => !v)}>EMA12/26</button>
          <button className={`btn sm ${showSma ? 'active' : ''}`} onClick={() => setShowSma((v) => !v)}>SMA20</button>
          <button className={`btn sm ${oscillator === 'MACD' ? 'active' : ''}`} onClick={() => setOscillator('MACD')}>MACD</button>
          <button className={`btn sm ${oscillator === 'RSI' ? 'active' : ''}`} onClick={() => setOscillator('RSI')}>RSI14</button>
        </div>
      </div>
      <div style={{ display: 'flex', gap: 14, padding: '4px 12px', fontSize: 11, borderBottom: '1px solid rgba(36,48,69,0.5)' }} className="num">
        <span style={{ color: '#f59e0b' }}>VWAP: {lastInd?.vwap?.toFixed(2) ?? '--'}</span>
        <span style={{ color: '#3b82f6' }}>EMA12: {lastInd?.ema_12?.toFixed(2) ?? '--'}</span>
        <span style={{ color: '#a78bfa' }}>EMA26: {lastInd?.ema_26?.toFixed(2) ?? '--'}</span>
        <span style={{ color: '#06b6d4' }}>SMA20: {lastInd?.sma_20?.toFixed(2) ?? '--'}</span>
        <span className="muted">RSI(14): {lastInd?.rsi_14?.toFixed(1) ?? '--'}</span>
        <span className="muted">MACD: {lastInd?.macd?.toFixed(3) ?? '--'}</span>
        <span className="muted">量比: {lastInd?.volume_ratio?.toFixed(2) ?? '--'}x</span>
      </div>
      <div ref={mainRef} style={{ flex: 1, minHeight: 220 }} />
      <div style={{ borderTop: '1px solid var(--border)' }}>
        <div ref={subRef} style={{ height: 110 }} />
      </div>
    </section>
  );
}
