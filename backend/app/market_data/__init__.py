from __future__ import annotations

from app.config import Settings
from app.market_data.alpaca_provider import AlpacaMarketDataProvider
from app.market_data.base import BarCallback, MarketDataProvider, QuoteCallback, TradeCallback
from app.market_data.finnhub_provider import FinnhubMarketDataProvider
from app.market_data.mock_provider import MockReplayProvider
from app.market_data.polygon_provider import PolygonMarketDataProvider


def create_market_data_provider(
    settings: Settings,
    on_quote: QuoteCallback,
    on_trade: TradeCallback,
    on_bar: BarCallback,
) -> tuple[MarketDataProvider, str | None]:
    """Instantiate configured provider; falls back to Mock with a warning note if credentials missing."""
    target = settings.resolved_provider
    if target == "alpaca":
        if settings.alpaca_api_key and settings.alpaca_api_secret:
            return AlpacaMarketDataProvider(settings, on_quote, on_trade, on_bar), None
        return (
            MockReplayProvider(on_quote, on_trade, on_bar),
            "ALPACA_API_KEY / ALPACA_API_SECRET 未配置，已自动降级为内置 Mock 模拟器",
        )
    if target == "polygon":
        if settings.polygon_api_key:
            return PolygonMarketDataProvider(settings, on_quote, on_trade, on_bar), None
        return (
            MockReplayProvider(on_quote, on_trade, on_bar),
            "POLYGON_API_KEY 未配置，已自动降级为内置 Mock 模拟器",
        )
    if target == "finnhub":
        if settings.finnhub_api_key:
            return FinnhubMarketDataProvider(settings, on_quote, on_trade, on_bar), None
        return (
            MockReplayProvider(on_quote, on_trade, on_bar),
            "FINNHUB_API_KEY 未配置，已自动降级为内置 Mock 模拟器",
        )
    return MockReplayProvider(on_quote, on_trade, on_bar), None
