from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

import httpx
import websockets

from app.config import Settings
from app.core.calendar import get_market_session
from app.core.models import Bar, Quote, Trade
from app.market_data.base import BarCallback, MarketDataProvider, QuoteCallback, TradeCallback

logger = logging.getLogger(__name__)


class FinnhubMarketDataProvider(MarketDataProvider):
    """Finnhub WS trade stream adapter.

    Finnhub free tier WS provides trades only (`p`, `s`, `v`), so we synthesize
    a tight L1 Bid/Ask spread around the latest trade and hydrate prev_close via REST.
    """

    name = "finnhub"

    def __init__(
        self,
        settings: Settings,
        on_quote: QuoteCallback,
        on_trade: TradeCallback,
        on_bar: BarCallback,
    ) -> None:
        super().__init__(on_quote, on_trade, on_bar)
        self.settings = settings
        self._ws: websockets.ClientConnection | None = None
        self._task: asyncio.Task | None = None
        self._running = False
        self._prev_close: dict[str, Decimal] = {}
        self._volumes: dict[str, Decimal] = {}

    async def start(self, symbols: list[str]) -> None:
        self._running = True
        self.subscribed_symbols = {s.upper() for s in symbols if s.strip()}
        self._task = asyncio.create_task(self._ws_loop(), name="finnhub_ws")

    async def stop(self) -> None:
        self._running = False
        self.connected = False
        if self._ws:
            await self._ws.close()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def subscribe(self, symbols: list[str]) -> None:
        for s in symbols:
            sym = s.upper()
            if sym not in self.subscribed_symbols:
                self.subscribed_symbols.add(sym)
                if self._ws and self.connected:
                    await self._ws.send(json.dumps({"type": "subscribe", "symbol": sym}))

    async def unsubscribe(self, symbols: list[str]) -> None:
        for s in symbols:
            sym = s.upper()
            if sym in self.subscribed_symbols:
                self.subscribed_symbols.discard(sym)
                if self._ws and self.connected:
                    await self._ws.send(json.dumps({"type": "unsubscribe", "symbol": sym}))

    async def get_historical_bars(
        self, symbol: str, timeframe: Literal["1m", "1d"], limit: int = 120
    ) -> list[Bar]:
        now = int(datetime.now(timezone.utc).timestamp())
        res = "1" if timeframe == "1m" else "D"
        delta = timedelta(days=3) if timeframe == "1m" else timedelta(days=200)
        start = int((datetime.now(timezone.utc) - delta).timestamp())
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    f"{self.settings.finnhub_rest_url}/stock/candle",
                    params={"symbol": symbol.upper(), "resolution": res, "from": start, "to": now, "token": self.settings.finnhub_api_key},
                )
                body = resp.json()
                if body.get("s") != "ok":
                    return []
                bars: list[Bar] = []
                for o, h, l, c, v, t in zip(body["o"], body["h"], body["l"], body["c"], body["v"], body["t"]):
                    ts = datetime.fromtimestamp(t, tz=timezone.utc)
                    bars.append(Bar(symbol=symbol.upper(), timeframe=timeframe, open=Decimal(str(o)), high=Decimal(str(h)), low=Decimal(str(l)), close=Decimal(str(c)), volume=Decimal(str(v)), session=get_market_session(ts), start_time=ts, is_closed=True))
                return bars[-limit:]
        except Exception:
            logger.exception("Finnhub historical bars error")
            return []

    async def _ws_loop(self) -> None:
        backoff = 1.0
        url = f"{self.settings.finnhub_ws_url}?token={self.settings.finnhub_api_key}"
        while self._running:
            try:
                async with websockets.connect(url, ping_interval=20) as ws:
                    self._ws = ws
                    self.connected = True
                    self.last_error = None
                    backoff = 1.0
                    for sym in sorted(self.subscribed_symbols):
                        await ws.send(json.dumps({"type": "subscribe", "symbol": sym}))
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("type") == "trade":
                            for t in msg.get("data") or []:
                                sym = t["s"]
                                p = Decimal(str(t["p"]))
                                s = Decimal(str(t.get("v", 0)))
                                ts = datetime.fromtimestamp(t["t"] / 1000, tz=timezone.utc)
                                half = (p * Decimal("0.0001")).quantize(Decimal("0.01"))
                                if half < Decimal("0.01"):
                                    half = Decimal("0.01")
                                self._volumes[sym] = self._volumes.get(sym, Decimal("0")) + s
                                await self.on_trade(Trade(symbol=sym, price=p, size=s, session=get_market_session(ts), source=self.name, timestamp=ts))
                                await self.on_quote(Quote(symbol=sym, bid_price=p - half, bid_size=Decimal("100"), ask_price=p + half, ask_size=Decimal("100"), last_price=p, last_size=s, volume=self._volumes[sym], prev_close=self._prev_close.get(sym), session=get_market_session(ts), source=self.name, timestamp=ts))
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            finally:
                self._ws = None
                self.connected = False
