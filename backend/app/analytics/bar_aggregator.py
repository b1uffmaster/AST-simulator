from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from app.core.calendar import MarketSession, get_market_session, trade_date_et
from app.core.models import Bar, Trade


class BarAggregator:
    """Aggregates real-time trades into 1m and 1d OHLCV bars with rolling VWAP."""

    def __init__(self, max_bars_per_series: int = 500) -> None:
        self.max_bars = max_bars_per_series
        self._history: dict[tuple[str, str], deque[Bar]] = defaultdict(
            lambda: deque(maxlen=self.max_bars)
        )
        self._current: dict[tuple[str, str], Bar] = {}
        self._tpv: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        self._vol: dict[tuple[str, str], Decimal] = defaultdict(Decimal)

    def seed_bars(self, symbol: str, timeframe: Literal["1m", "1d"], bars: list[Bar]) -> None:
        key = (symbol.upper(), timeframe)
        dq = self._history[key]
        dq.clear()
        for b in sorted(bars, key=lambda x: x.start_time):
            dq.append(b)

    def get_bars(
        self, symbol: str, timeframe: Literal["1m", "1d"], limit: int = 200
    ) -> list[Bar]:
        key = (symbol.upper(), timeframe)
        out = list(self._history[key])
        cur = self._current.get(key)
        if cur is not None:
            if not out or cur.start_time > out[-1].start_time:
                out.append(cur)
        return out[-limit:]

    def ingest_external_bar(self, bar: Bar) -> Bar:
        key = (bar.symbol.upper(), bar.timeframe)
        dq = self._history[key]
        if dq and dq[-1].start_time == bar.start_time:
            dq[-1] = bar
        else:
            dq.append(bar)
        cur = self._current.get(key)
        if cur and cur.start_time <= bar.start_time:
            self._current.pop(key, None)
            self._tpv.pop(key, None)
            self._vol.pop(key, None)
        return bar

    def on_trade(self, trade: Trade) -> list[Bar]:
        """Update 1m and 1d bars from a trade. Returns list of updated/closed bars."""
        sym = trade.symbol.upper()
        ts = trade.timestamp.astimezone(timezone.utc)
        updates: list[Bar] = []

        for tf in ("1m", "1d"):
            bucket = self._bucket_start(ts, tf)
            key = (sym, tf)
            cur = self._current.get(key)
            if cur is None or bucket > cur.start_time:
                if cur is not None:
                    closed = cur.model_copy(update={"is_closed": True})
                    self._history[key].append(closed)
                    updates.append(closed)
                self._tpv[key] = trade.price * trade.size
                self._vol[key] = trade.size
                new_bar = Bar(
                    symbol=sym,
                    timeframe=tf,
                    open=trade.price,
                    high=trade.price,
                    low=trade.price,
                    close=trade.price,
                    volume=trade.size,
                    vwap=trade.price,
                    session=trade.session or get_market_session(ts),
                    start_time=bucket,
                    is_closed=False,
                )
                self._current[key] = new_bar
                updates.append(new_bar)
            else:
                cur.high = max(cur.high, trade.price)
                cur.low = min(cur.low, trade.price)
                cur.close = trade.price
                cur.volume += trade.size
                self._tpv[key] += trade.price * trade.size
                self._vol[key] += trade.size
                if self._vol[key] > 0:
                    cur.vwap = (self._tpv[key] / self._vol[key]).quantize(Decimal("0.0001"))
                updates.append(cur)
        return updates

    @staticmethod
    def _bucket_start(ts: datetime, timeframe: Literal["1m", "1d"]) -> datetime:
        if timeframe == "1m":
            return ts.replace(second=0, microsecond=0)
        d = trade_date_et(ts)
        return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=timezone.utc)
