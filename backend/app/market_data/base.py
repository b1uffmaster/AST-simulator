from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Literal

from app.core.models import Bar, Quote, Trade

QuoteCallback = Callable[[Quote], Awaitable[None]]
TradeCallback = Callable[[Trade], Awaitable[None]]
BarCallback = Callable[[Bar], Awaitable[None]]


class MarketDataProvider(ABC):
    """Unified abstraction for Alpaca / Polygon.io / Finnhub / Mock feeds."""

    name: str = "base"

    def __init__(
        self,
        on_quote: QuoteCallback,
        on_trade: TradeCallback,
        on_bar: BarCallback,
    ) -> None:
        self.on_quote = on_quote
        self.on_trade = on_trade
        self.on_bar = on_bar
        self.connected: bool = False
        self.last_error: str | None = None
        self.subscribed_symbols: set[str] = set()

    @abstractmethod
    async def start(self, symbols: list[str]) -> None:
        """Start streaming market data for initial symbols."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop streaming and release network resources."""

    @abstractmethod
    async def subscribe(self, symbols: list[str]) -> None:
        """Add symbols to active subscription."""

    @abstractmethod
    async def unsubscribe(self, symbols: list[str]) -> None:
        """Remove symbols from active subscription."""

    @abstractmethod
    async def get_historical_bars(
        self,
        symbol: str,
        timeframe: Literal["1m", "1d"],
        limit: int = 120,
    ) -> list[Bar]:
        """Bootstrap historical OHLCV bars for charting and indicator warm-up."""

    def status(self) -> dict:
        return {
            "provider": self.name,
            "connected": self.connected,
            "subscribed_symbols": sorted(self.subscribed_symbols),
            "last_error": self.last_error,
        }
