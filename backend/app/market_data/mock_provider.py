from __future__ import annotations

import asyncio
import math
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from app.core.calendar import MarketSession, get_market_session
from app.core.models import Bar, Quote, Trade
from app.market_data.base import BarCallback, MarketDataProvider, QuoteCallback, TradeCallback

_BASE_PRICES: dict[str, float] = {
    "AAPL": 228.50,
    "MSFT": 438.20,
    "NVDA": 136.40,
    "TSLA": 254.80,
    "AMZN": 196.30,
    "META": 592.10,
    "GOOGL": 182.70,
    "AMD": 152.60,
    "SPY": 598.40,
    "QQQ": 514.90,
}

_TWO_DP = Decimal("0.01")


def _q(val: float) -> Decimal:
    return Decimal(str(round(val, 2))).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


class MockReplayProvider(MarketDataProvider):
    """High-fidelity GBM + jump-diffusion + L1 microstructure simulator.

    Provides realistic bid/ask spreads, occasional volume spikes, and pre-seeded
    historical 1m/1d bars so the entire platform runs smoothly without API keys.
    """

    name = "mock"

    def __init__(
        self,
        on_quote: QuoteCallback,
        on_trade: TradeCallback,
        on_bar: BarCallback,
        tick_interval_sec: float = 0.5,
    ) -> None:
        super().__init__(on_quote, on_trade, on_bar)
        self.tick_interval_sec = tick_interval_sec
        self._task: asyncio.Task | None = None
        self._running = False
        self._rng = random.Random(42)
        self._prices: dict[str, float] = {}
        self._prev_close: dict[str, float] = {}
        self._volumes: dict[str, float] = {}
        self._history_1m: dict[str, list[Bar]] = {}
        self._history_1d: dict[str, list[Bar]] = {}

    def _ensure_symbol(self, symbol: str) -> None:
        sym = symbol.upper()
        if sym in self._prices:
            return
        base = _BASE_PRICES.get(sym, round(50 + self._rng.random() * 350, 2))
        prev = round(base * (1 + self._rng.uniform(-0.012, 0.012)), 2)
        self._prices[sym] = base
        self._prev_close[sym] = prev
        self._volumes[sym] = float(self._rng.randint(1_500_000, 12_000_000))
        self._history_1m[sym] = self._generate_bars(sym, "1m", 180, base)
        self._history_1d[sym] = self._generate_bars(sym, "1d", 120, prev)

    def _generate_bars(
        self, symbol: str, timeframe: Literal["1m", "1d"], count: int, end_price: float
    ) -> list[Bar]:
        now = datetime.now(timezone.utc)
        if timeframe == "1m":
            step = timedelta(minutes=1)
            vol_sigma = 0.0018
            base_vol = 42_000
            anchor = now.replace(second=0, microsecond=0) - step
        else:
            step = timedelta(days=1)
            vol_sigma = 0.016
            base_vol = 28_000_000
            anchor = now.replace(hour=14, minute=30, second=0, microsecond=0) - step

        # Walk backward then reverse so the last bar lands close to end_price
        closes = [end_price]
        for _ in range(count - 1):
            ret = self._rng.gauss(0.0, vol_sigma)
            closes.append(max(1.0, closes[-1] / math.exp(ret)))
        closes.reverse()

        bars: list[Bar] = []
        for idx, c in enumerate(closes):
            o = closes[idx - 1] if idx > 0 else c * (1 + self._rng.gauss(0, vol_sigma * 0.4))
            spread_hi = abs(self._rng.gauss(0, vol_sigma * 0.65))
            spread_lo = abs(self._rng.gauss(0, vol_sigma * 0.65))
            h = max(o, c) * (1 + spread_hi)
            l = min(o, c) * max(0.01, 1 - spread_lo)
            v = base_vol * self._rng.uniform(0.55, 1.9)
            vw = (o + h + l + c) / 4.0
            ts = anchor - step * (count - 1 - idx)
            bars.append(
                Bar(
                    symbol=symbol,
                    timeframe=timeframe,
                    open=_q(o),
                    high=_q(h),
                    low=_q(l),
                    close=_q(c),
                    volume=Decimal(str(int(v))),
                    vwap=_q(vw),
                    session=MarketSession.REGULAR,
                    start_time=ts,
                    is_closed=True,
                )
            )
        return bars

    async def start(self, symbols: list[str]) -> None:
        self._running = True
        self.connected = True
        self.last_error = None
        for s in symbols:
            sym = s.upper()
            self._ensure_symbol(sym)
            self.subscribed_symbols.add(sym)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop(), name="mock_market_data")

    async def stop(self) -> None:
        self._running = False
        self.connected = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def subscribe(self, symbols: list[str]) -> None:
        for s in symbols:
            sym = s.upper()
            self._ensure_symbol(sym)
            self.subscribed_symbols.add(sym)

    async def unsubscribe(self, symbols: list[str]) -> None:
        for s in symbols:
            self.subscribed_symbols.discard(s.upper())

    async def get_historical_bars(
        self,
        symbol: str,
        timeframe: Literal["1m", "1d"],
        limit: int = 120,
    ) -> list[Bar]:
        sym = symbol.upper()
        self._ensure_symbol(sym)
        src = self._history_1m[sym] if timeframe == "1m" else self._history_1d[sym]
        return src[-limit:]

    async def _run_loop(self) -> None:
        while self._running:
            now = datetime.now(timezone.utc)
            session = get_market_session(now)
            # For demo feel, report REGULAR session inside mock when closed? Keep accurate session label!
            for sym in list(self.subscribed_symbols):
                price = self._prices[sym]
                # Occasional micro-jump for alerts & stop triggers
                is_spike = self._rng.random() < 0.03
                sigma = 0.0045 if is_spike else 0.0009
                price = max(1.0, price * math.exp(self._rng.gauss(0.0, sigma)))
                self._prices[sym] = price

                half_spread_bps = 0.8 if sym in {"SPY", "QQQ", "AAPL", "MSFT"} else 2.0
                if session != MarketSession.REGULAR:
                    half_spread_bps *= 2.5
                half_spread = max(0.01, price * half_spread_bps / 10_000.0)

                bid = _q(max(0.01, price - half_spread))
                ask = _q(price + half_spread)
                last = _q(price)
                if last < bid:
                    last = bid
                elif last > ask:
                    last = ask

                trade_size = self._rng.randint(50, 900)
                if is_spike:
                    trade_size *= self._rng.randint(4, 10)
                self._volumes[sym] += trade_size
                bid_size = Decimal(str(self._rng.randint(100, 2500)))
                ask_size = Decimal(str(self._rng.randint(100, 2500)))

                quote = Quote(
                    symbol=sym,
                    bid_price=bid,
                    bid_size=bid_size,
                    ask_price=ask,
                    ask_size=ask_size,
                    last_price=last,
                    last_size=Decimal(str(trade_size)),
                    volume=Decimal(str(int(self._volumes[sym]))),
                    prev_close=_q(self._prev_close[sym]),
                    session=session,
                    source=self.name,
                    timestamp=now,
                )
                trade = Trade(
                    symbol=sym,
                    price=last,
                    size=Decimal(str(trade_size)),
                    session=session,
                    source=self.name,
                    timestamp=now,
                )
                await self.on_quote(quote)
                await self.on_trade(trade)

            await asyncio.sleep(self.tick_interval_sec)
