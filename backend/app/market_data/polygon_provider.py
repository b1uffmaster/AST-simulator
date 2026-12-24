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


class PolygonMarketDataProvider(MarketDataProvider):
    """Polygon.io Stocks WebSocket adapter (Q/T/AM) + REST aggregate bars."""

    name = "polygon"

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
        self._state: dict[str, dict] = {}

    async def start(self, symbols: list[str]) -> None:
        self._running = True
        self.subscribed_symbols = {s.upper() for s in symbols if s.strip()}
        self._task = asyncio.create_task(self._ws_loop(), name="polygon_ws")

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
        new_syms = sorted({s.upper() for s in symbols} - self.subscribed_symbols)
        if not new_syms:
            return
        self.subscribed_symbols.update(new_syms)
        if self._ws and self.connected:
            params = ",".join(f"Q.{s},T.{s},AM.{s}" for s in new_syms)
            await self._ws.send(json.dumps({"action": "subscribe", "params": params}))

    async def unsubscribe(self, symbols: list[str]) -> None:
        rem = sorted({s.upper() for s in symbols} & self.subscribed_symbols)
        if not rem:
            return
        self.subscribed_symbols.difference_update(rem)
        if self._ws and self.connected:
            params = ",".join(f"Q.{s},T.{s},AM.{s}" for s in rem)
            await self._ws.send(json.dumps({"action": "unsubscribe", "params": params}))

    async def get_historical_bars(
        self, symbol: str, timeframe: Literal["1m", "1d"], limit: int = 120
    ) -> list[Bar]:
        mult, span = (1, "minute") if timeframe == "1m" else (1, "day")
        end = datetime.now(timezone.utc)
        start = end - (timedelta(days=4) if timeframe == "1m" else timedelta(days=260))
        url = (
            f"{self.settings.polygon_rest_url}/v2/aggs/ticker/{symbol.upper()}"
            f"/range/{mult}/{span}/{start.strftime('%Y-%m-%d')}/{end.strftime('%Y-%m-%d')}"
        )
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    url, params={"adjusted": "true", "sort": "desc", "limit": limit, "apiKey": self.settings.polygon_api_key}
                )
                if resp.status_code != 200:
                    return []
                results = resp.json().get("results") or []
                return [
                    Bar(
                        symbol=symbol.upper(),
                        timeframe=timeframe,
                        open=Decimal(str(r["o"])),
                        high=Decimal(str(r["h"])),
                        low=Decimal(str(r["l"])),
                        close=Decimal(str(r["c"])),
                        volume=Decimal(str(r["v"])),
                        vwap=Decimal(str(r["vw"])) if r.get("vw") is not None else None,
                        session=get_market_session(datetime.fromtimestamp(r["t"] / 1000, tz=timezone.utc)),
                        start_time=datetime.fromtimestamp(r["t"] / 1000, tz=timezone.utc),
                        is_closed=True,
                    )
                    for r in reversed(results)
                ]
        except Exception:
            logger.exception("Polygon historical bars error")
            return []

    async def _ws_loop(self) -> None:
        backoff = 1.0
        while self._running:
            try:
                async with websockets.connect(self.settings.polygon_ws_url, ping_interval=20) as ws:
                    self._ws = ws
                    await ws.send(json.dumps({"action": "auth", "params": self.settings.polygon_api_key}))
                    self.connected = True
                    self.last_error = None
                    backoff = 1.0
                    if self.subscribed_symbols:
                        params = ",".join(f"Q.{s},T.{s},AM.{s}" for s in sorted(self.subscribed_symbols))
                        await ws.send(json.dumps({"action": "subscribe", "params": params}))
                    async for raw in ws:
                        for ev in json.loads(raw):
                            await self._handle_event(ev)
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

    async def _handle_event(self, ev: dict) -> None:
        et = ev.get("ev")
        sym = ev.get("sym")
        if not sym:
            return
        ts = datetime.fromtimestamp((ev.get("t") or ev.get("s") or 0) / 1000, tz=timezone.utc)
        st = self._state.setdefault(
            sym,
            {"bp": Decimal("0"), "bs": Decimal("100"), "ap": Decimal("0"), "as": Decimal("100"), "p": Decimal("0"), "v": Decimal("0")},
        )
        if et == "Q":
            st["bp"] = Decimal(str(ev.get("bp", 0)))
            st["bs"] = Decimal(str(ev.get("bs", 1))) * Decimal("100")
            st["ap"] = Decimal(str(ev.get("ap", 0)))
            st["as"] = Decimal(str(ev.get("as", 1))) * Decimal("100")
            if st["bp"] > 0 and st["ap"] > 0:
                last = st["p"] if st["p"] > 0 else (st["bp"] + st["ap"]) / Decimal("2")
                await self.on_quote(Quote(symbol=sym, bid_price=st["bp"], bid_size=st["bs"], ask_price=st["ap"], ask_size=st["as"], last_price=last, volume=st["v"], session=get_market_session(ts), source=self.name, timestamp=ts))
        elif et == "T":
            p = Decimal(str(ev.get("p", 0)))
            s = Decimal(str(ev.get("s", 0)))
            st["p"] = p
            st["v"] += s
            await self.on_trade(Trade(symbol=sym, price=p, size=s, session=get_market_session(ts), source=self.name, timestamp=ts))
        elif et == "AM":
            await self.on_bar(Bar(symbol=sym, timeframe="1m", open=Decimal(str(ev["o"])), high=Decimal(str(ev["h"])), low=Decimal(str(ev["l"])), close=Decimal(str(ev["c"])), volume=Decimal(str(ev["v"])), vwap=Decimal(str(ev.get("vw", ev["c"]))), session=get_market_session(ts), start_time=ts, is_closed=True))
