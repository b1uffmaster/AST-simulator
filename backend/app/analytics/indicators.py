from __future__ import annotations

from collections import deque
from datetime import date
from typing import Literal

from app.core.calendar import trade_date_et
from app.core.models import Bar, IndicatorSnapshot


class _EmaState:
    __slots__ = ("period", "alpha", "value", "_seed", "_count")

    def __init__(self, period: int) -> None:
        self.period = period
        self.alpha = 2.0 / (period + 1.0)
        self.value: float | None = None
        self._seed: float = 0.0
        self._count: int = 0

    def update(self, x: float) -> float | None:
        if self.value is None:
            self._seed += x
            self._count += 1
            if self._count == self.period:
                self.value = self._seed / self.period
            return self.value
        self.value = x * self.alpha + self.value * (1.0 - self.alpha)
        return self.value

    def preview(self, x: float) -> float | None:
        if self.value is None:
            if self._count + 1 == self.period:
                return (self._seed + x) / self.period
            return None
        return x * self.alpha + self.value * (1.0 - self.alpha)


class _RsiState:
    """Wilder's RSI(14) incremental state."""

    __slots__ = ("period", "prev_close", "avg_gain", "avg_loss", "_seed_gain", "_seed_loss", "_count")

    def __init__(self, period: int = 14) -> None:
        self.period = period
        self.prev_close: float | None = None
        self.avg_gain: float | None = None
        self.avg_loss: float | None = None
        self._seed_gain: float = 0.0
        self._seed_loss: float = 0.0
        self._count: int = 0

    def _compute(self, ag: float, al: float) -> float:
        if al == 0.0:
            return 100.0 if ag > 0.0 else 50.0
        rs = ag / al
        return 100.0 - (100.0 / (1.0 + rs))

    def update(self, close: float) -> float | None:
        if self.prev_close is None:
            self.prev_close = close
            return None
        delta = close - self.prev_close
        self.prev_close = close
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)

        if self.avg_gain is None or self.avg_loss is None:
            self._seed_gain += gain
            self._seed_loss += loss
            self._count += 1
            if self._count == self.period:
                self.avg_gain = self._seed_gain / self.period
                self.avg_loss = self._seed_loss / self.period
                return self._compute(self.avg_gain, self.avg_loss)
            return None

        self.avg_gain = (self.avg_gain * (self.period - 1) + gain) / self.period
        self.avg_loss = (self.avg_loss * (self.period - 1) + loss) / self.period
        return self._compute(self.avg_gain, self.avg_loss)

    def preview(self, close: float) -> float | None:
        if self.prev_close is None:
            return None
        delta = close - self.prev_close
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        if self.avg_gain is None or self.avg_loss is None:
            if self._count + 1 == self.period:
                return self._compute(
                    (self._seed_gain + gain) / self.period,
                    (self._seed_loss + loss) / self.period,
                )
            return None
        ag = (self.avg_gain * (self.period - 1) + gain) / self.period
        al = (self.avg_loss * (self.period - 1) + loss) / self.period
        return self._compute(ag, al)


class SeriesIndicatorState:
    """Streaming O(1) technical indicator calculator for one (symbol, timeframe)."""

    def __init__(self, symbol: str, timeframe: Literal["1m", "1d"]) -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        self._closes_20: deque[float] = deque(maxlen=20)
        self._vols_20: deque[float] = deque(maxlen=20)
        self._ema_12 = _EmaState(12)
        self._ema_26 = _EmaState(26)
        self._macd_signal = _EmaState(9)
        self._rsi_14 = _RsiState(14)
        self._vwap_date: date | None = None
        self._cum_tpv: float = 0.0
        self._cum_vol: float = 0.0
        self._last_closed_ts = None
        self.latest: IndicatorSnapshot | None = None

    def _round4(self, v: float | None) -> float | None:
        return round(v, 4) if v is not None else None

    def on_closed_bar(self, bar: Bar) -> IndicatorSnapshot:
        if self._last_closed_ts is not None and bar.start_time <= self._last_closed_ts:
            return self.latest  # type: ignore[return-value]
        self._last_closed_ts = bar.start_time

        c = float(bar.close)
        h = float(bar.high)
        l = float(bar.low)
        v = float(bar.volume)
        typical = float(bar.vwap) if bar.vwap is not None else (h + l + c) / 3.0

        d = trade_date_et(bar.start_time)
        if self.timeframe == "1m":
            if self._vwap_date != d:
                self._vwap_date = d
                self._cum_tpv = 0.0
                self._cum_vol = 0.0
        self._cum_tpv += typical * v
        self._cum_vol += v
        vwap = (self._cum_tpv / self._cum_vol) if self._cum_vol > 0 else c

        self._closes_20.append(c)
        self._vols_20.append(v)
        sma_20 = sum(self._closes_20) / len(self._closes_20) if len(self._closes_20) == 20 else None
        vol_sma = sum(self._vols_20) / len(self._vols_20) if self._vols_20 else None
        vol_ratio = (v / vol_sma) if (vol_sma and vol_sma > 0) else None

        e12 = self._ema_12.update(c)
        e26 = self._ema_26.update(c)
        macd = (e12 - e26) if (e12 is not None and e26 is not None) else None
        signal = self._macd_signal.update(macd) if macd is not None else None
        hist = (macd - signal) if (macd is not None and signal is not None) else None
        rsi = self._rsi_14.update(c)

        snap = IndicatorSnapshot(
            symbol=self.symbol,
            timeframe=self.timeframe,
            timestamp=bar.start_time,
            vwap=self._round4(vwap),
            sma_20=self._round4(sma_20),
            ema_12=self._round4(e12),
            ema_26=self._round4(e26),
            rsi_14=self._round4(rsi),
            macd=self._round4(macd),
            macd_signal=self._round4(signal),
            macd_hist=self._round4(hist),
            volume_sma_20=self._round4(vol_sma),
            volume_ratio=self._round4(vol_ratio),
        )
        self.latest = snap
        return snap

    def preview_live_bar(self, bar: Bar) -> IndicatorSnapshot:
        """Compute non-mutating indicator preview for an in-progress bar."""
        c = float(bar.close)
        h = float(bar.high)
        l = float(bar.low)
        v = float(bar.volume)
        typical = float(bar.vwap) if bar.vwap is not None else (h + l + c) / 3.0

        d = trade_date_et(bar.start_time)
        base_tpv = self._cum_tpv if (self.timeframe != "1m" or self._vwap_date == d) else 0.0
        base_vol = self._cum_vol if (self.timeframe != "1m" or self._vwap_date == d) else 0.0
        vwap = ((base_tpv + typical * v) / (base_vol + v)) if (base_vol + v) > 0 else c

        closes = list(self._closes_20)[-19:] + [c]
        sma_20 = sum(closes) / 20.0 if len(closes) == 20 else None
        vols = list(self._vols_20)[-19:] + [v]
        vol_sma = sum(vols) / len(vols) if vols else None
        vol_ratio = (v / vol_sma) if (vol_sma and vol_sma > 0) else None

        e12 = self._ema_12.preview(c)
        e26 = self._ema_26.preview(c)
        macd = (e12 - e26) if (e12 is not None and e26 is not None) else None
        signal = self._macd_signal.preview(macd) if macd is not None else None
        hist = (macd - signal) if (macd is not None and signal is not None) else None
        rsi = self._rsi_14.preview(c)

        snap = IndicatorSnapshot(
            symbol=self.symbol,
            timeframe=self.timeframe,
            timestamp=bar.start_time,
            vwap=self._round4(vwap),
            sma_20=self._round4(sma_20),
            ema_12=self._round4(e12),
            ema_26=self._round4(e26),
            rsi_14=self._round4(rsi),
            macd=self._round4(macd),
            macd_signal=self._round4(signal),
            macd_hist=self._round4(hist),
            volume_sma_20=self._round4(vol_sma),
            volume_ratio=self._round4(vol_ratio),
        )
        return snap


class IndicatorEngine:
    """Manages incremental indicators across symbols and timeframes."""

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], SeriesIndicatorState] = {}

    def _state(self, symbol: str, timeframe: Literal["1m", "1d"]) -> SeriesIndicatorState:
        key = (symbol.upper(), timeframe)
        st = self._states.get(key)
        if st is None:
            st = SeriesIndicatorState(symbol.upper(), timeframe)
            self._states[key] = st
        return st

    def warmup(self, symbol: str, timeframe: Literal["1m", "1d"], bars: list[Bar]) -> list[IndicatorSnapshot]:
        key = (symbol.upper(), timeframe)
        st = SeriesIndicatorState(symbol.upper(), timeframe)
        self._states[key] = st
        out: list[IndicatorSnapshot] = []
        for b in sorted(bars, key=lambda x: x.start_time):
            out.append(st.on_closed_bar(b))
        return out

    def on_bar(self, bar: Bar) -> IndicatorSnapshot:
        st = self._state(bar.symbol, bar.timeframe)
        if bar.is_closed:
            return st.on_closed_bar(bar)
        return st.preview_live_bar(bar)

    def get_latest(self, symbol: str, timeframe: Literal["1m", "1d"] = "1m") -> IndicatorSnapshot | None:
        st = self._states.get((symbol.upper(), timeframe))
        return st.latest if st else None

    def compute_series(self, bars: list[Bar]) -> list[IndicatorSnapshot]:
        if not bars:
            return []
        st = SeriesIndicatorState(bars[0].symbol, bars[0].timeframe)
        out: list[IndicatorSnapshot] = []
        for b in sorted(bars, key=lambda x: x.start_time):
            if b.is_closed:
                out.append(st.on_closed_bar(b))
            else:
                out.append(st.preview_live_bar(b))
        return out
