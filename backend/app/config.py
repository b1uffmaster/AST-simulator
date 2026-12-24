from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Marron US Equity Paper Trading"
    app_env: str = "development"

    # Market Data
    market_data_provider: Literal["auto", "mock", "alpaca", "polygon", "finnhub"] = "auto"
    default_symbols: str = "AAPL,MSFT,NVDA,TSLA,AMZN,META,SPY,QQQ"

    # Replay & AI Coach
    replay_window_days: int = Field(default=7, ge=1, le=30)
    replay_warmup_days: int = Field(default=3, ge=1, le=10)
    ai_coach_provider: Literal["auto", "gemini", "rule_based"] = "auto"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    gemini_timeout_sec: float = Field(default=20.0, ge=3.0, le=60.0)

    # Alpaca
    alpaca_api_key: str = ""
    alpaca_api_secret: str = ""
    alpaca_feed: Literal["iex", "sip", "test"] = "iex"
    alpaca_data_rest_url: str = "https://data.alpaca.markets"
    alpaca_paper_api_url: str = "https://paper-api.alpaca.markets"

    # Polygon.io
    polygon_api_key: str = ""
    polygon_ws_url: str = "wss://socket.polygon.io/stocks"
    polygon_rest_url: str = "https://api.polygon.io"

    # Finnhub
    finnhub_api_key: str = ""
    finnhub_ws_url: str = "wss://ws.finnhub.io"
    finnhub_rest_url: str = "https://finnhub.io/api/v1"

    # Storage
    database_path: str = "data/marron.db"

    # Fee & Slippage Config (USD)
    commission_per_share: Decimal = Decimal("0.005")
    commission_min: Decimal = Decimal("1.00")
    commission_max_pct: Decimal = Decimal("0.01")
    sec_fee_rate: Decimal = Decimal("0.0000278")
    finra_taf_per_share: Decimal = Decimal("0.000166")
    finra_taf_max: Decimal = Decimal("8.30")
    slippage_bps: Decimal = Decimal("2.0")
    impact_slippage_bps_max: Decimal = Decimal("15.0")
    allow_market_order_off_hours: bool = False

    # Accounts & Risk
    initial_cash_usd: Decimal = Decimal("100000.00")
    default_max_position_pct: Decimal = Decimal("0.25")
    margin_initial_req: Decimal = Decimal("0.50")
    margin_maint_req: Decimal = Decimal("0.25")
    enable_pdt_4x: bool = True

    # Streaming throttle
    ws_broadcast_interval_ms: int = Field(default=150, ge=50, le=2000)

    # CORS
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173"

    @property
    def symbols_list(self) -> list[str]:
        return [s.strip().upper() for s in self.default_symbols.split(",") if s.strip()]

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def resolved_provider(self) -> Literal["mock", "alpaca", "polygon", "finnhub"]:
        if self.market_data_provider != "auto":
            return self.market_data_provider
        if self.alpaca_api_key and self.alpaca_api_secret:
            return "alpaca"
        if self.polygon_api_key:
            return "polygon"
        if self.finnhub_api_key:
            return "finnhub"
        return "mock"

    @property
    def alpaca_ws_url(self) -> str:
        return f"wss://stream.data.alpaca.markets/v2/{self.alpaca_feed}"

    @property
    def db_file(self) -> Path:
        p = Path(self.database_path)
        if not p.is_absolute():
            p = Path(__file__).resolve().parents[1] / p
        p.parent.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
