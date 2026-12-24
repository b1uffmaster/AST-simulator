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


def _parse_ts(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(timezone.utc)
    try:
        # Handle RFC3339 nanoseconds from Alpaca
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        if "." in raw:
            head, rest = raw.split(".", 1)
            tz_idx = max(rest.find("+"), rest.find("-"))
            if tz_idx != -1:
                frac = rest[:tz_idx][:6]
                tz = rest[tz_idx:]
                raw = f"{head}.{frac}{tz}"
            else:
                raw = f"{head}.{rest[:6]}+00:00"
        return datetime.fromisoformat(raw).astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


class AlpacaMarketDataProvider(MarketDataProvider):
    """Alpaca Market Data v2 WebSocket + REST historical/snapshot adapter.

    Supports feed = "iex" (free), "sip" (paid), or "test" (FAKEPACA synthetic stream).
    Note: Alpaca v2 quote sizes (`bs`/`as`) are reported in round lots (100 shares).
    """

    name = "alpaca"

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
        self._last_state: dict[str, dict] = {}
        self._http: httpx.AsyncClient | None = None

    def _headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.settings.alpaca_api_key,
            "APCA-API-SECRET-KEY": self.settings.alpaca_api_secret,
        }

    async def start(self, symbols: list[str]) -> None:
        self._running = True
        self.subscribed_symbols = {s.upper() for s in symbols if s.strip()}
        self._http = httpx.AsyncClient(
            base_url=self.settings.alpaca_data_rest_url,
            headers=self._headers(),
            timeout=15.0,
        )
        # Seed immediate snapshots so UI & risk engine have reference prices right away
        await self._bootstrap_snapshots(sorted(self.subscribed_symbols))
        self._task = asyncio.create_task(self._ws_loop(), name="alpaca_ws")

    async def stop(self) -> None:
        self._running = False
        self.connected = False
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._http:
            await self._http.aclose()
            self._http = None

    async def subscribe(self, symbols: list[str]) -> None:
        new_syms = sorted({s.upper() for s in symbols if s.strip()} - self.subscribed_symbols)
        if not new_syms:
            return
        self.subscribed_symbols.update(new_syms)
        await self._bootstrap_snapshots(new_syms)
        if self._ws and self.connected:
            await self._send_subscription("subscribe", new_syms)

    async def unsubscribe(self, symbols: list[str]) -> None:
        rem_syms = sorted({s.upper() for s in symbols if s.strip()} & self.subscribed_symbols)
        if not rem_syms:
            return
        self.subscribed_symbols.difference_update(rem_syms)
        if self._ws and self.connected:
            await self._send_subscription("unsubscribe", rem_syms)

    async def _send_subscription(self, action: str, symbols: list[str]) -> None:
        assert self._ws is not None
        payload = {
            "action": action,
            "quotes": symbols,
            "trades": symbols,
            "bars": symbols,
        }
        await self._ws.send(json.dumps(payload))

    async def _bootstrap_snapshots(self, symbols: list[str]) -> None:
        if not symbols or not self._http or self.settings.alpaca_feed == "test":
            return
        try:
            resp = await self._http.get(
                "/v2/stocks/snapshots",
                params={"symbols": ",".join(symbols), "feed": self.settings.alpaca_feed},
            )
            if resp.status_code != 200:
                self.last_error = f"Snapshot HTTP {resp.status_code}: {resp.text[:160]}"
                logger.warning("Alpaca snapshot failed: %s", self.last_error)
                return
            data = resp.json()
            for sym, snap in data.items():
                lq = snap.get("latestQuote") or {}
                lt = snap.get("latestTrade") or {}
                db = snap.get("dailyBar") or {}
                pb = snap.get("prevDailyBar") or {}
                last_price = Decimal(str(lt.get("p") or db.get("c") or lq.get("ap") or 0))
                bid = Decimal(str(lq.get("bp") or last_price))
                ask = Decimal(str(lq.get("ap") or last_price))
                if last_price <= 0 and bid <= 0:
                    continue
                if bid <= 0:
                    bid = last_price
                if ask <= 0:
                    ask = last_price
                prev_close = Decimal(str(pb["c"])) if pb.get("c") else None
                vol = Decimal(str(db.get("v") or 0))
                ts = _parse_ts(lq.get("t") or lt.get("t"))
                self._last_state[sym] = {
                    "bid_price": bid,
                    "bid_size": Decimal(str(lq.get("bs") or 1)) * Decimal("100"),
                    "ask_price": ask,
                    "ask_size": Decimal(str(lq.get("as") or 1)) * Decimal("100"),
                    "last_price": last_price,
                    "last_size": Decimal(str(lt.get("s") or 0)),
                    "volume": vol,
                    "prev_close": prev_close,
                }
                quote = Quote(
                    symbol=sym,
                    bid_price=bid,
                    bid_size=self._last_state[sym]["bid_size"],
                    ask_price=ask,
                    ask_size=self._last_state[sym]["ask_size"],
                    last_price=last_price,
                    last_size=self._last_state[sym]["last_size"],
                    volume=vol,
                    prev_close=prev_close,
                    session=get_market_session(ts),
                    source=self.name,
                    timestamp=ts,
                )
                await self.on_quote(quote)
        except Exception as exc:
            self.last_error = f"Snapshot error: {exc}"
            logger.exception("Alpaca snapshot bootstrap error")

    async def get_historical_bars(
        self,
        symbol: str,
        timeframe: Literal["1m", "1d"],
        limit: int = 120,
    ) -> list[Bar]:
        if not self._http or self.settings.alpaca_feed == "test":
            return []
        alpaca_tf = "1Min" if timeframe == "1m" else "1Day"
        now = datetime.now(timezone.utc)
        start = now - (timedelta(days=5) if timeframe == "1m" else timedelta(days=260))
        try:
            resp = await self._http.get(
                f"/v2/stocks/{symbol.upper()}/bars",
                params={
                    "timeframe": alpaca_tf,
                    "start": start.isoformat().replace("+00:00", "Z"),
                    "end": now.isoformat().replace("+00:00", "Z"),
                    "limit": limit,
                    "adjustment": "split",
                    "feed": self.settings.alpaca_feed,
                    "sort": "desc",
                },
            )
            if resp.status_code != 200:
                logger.warning("Alpaca bars HTTP %s: %s", resp.status_code, resp.text[:160])
                return []
            raw_bars = resp.json().get("bars") or []
            bars: list[Bar] = []
            for b in reversed(raw_bars):
                ts = _parse_ts(b.get("t"))
                bars.append(
                    Bar(
                        symbol=symbol.upper(),
                        timeframe=timeframe,
                        open=Decimal(str(b["o"])),
                        high=Decimal(str(b["h"])),
                        low=Decimal(str(b["l"])),
                        close=Decimal(str(b["c"])),
                        volume=Decimal(str(b["v"])),
                        vwap=Decimal(str(b["vw"])) if b.get("vw") is not None else None,
                        session=get_market_session(ts),
                        start_time=ts,
                        is_closed=True,
                    )
                )
            return bars
        except Exception:
            logger.exception("Alpaca historical bars error for %s", symbol)
            return []

    async def _ws_loop(self) -> None:
        backoff = 1.0
        while self._running:
            try:
                url = self.settings.alpaca_ws_url
                logger.info("Connecting to Alpaca WS: %s", url)
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    self._ws = ws
                    # 1. Receive welcome
                    welcome_raw = await ws.recv()
                    logger.debug("Alpaca WS welcome: %s", welcome_raw)

                    # 2. Authenticate
                    await ws.send(
                        json.dumps(
                            {
                                "action": "auth",
                                "key": self.settings.alpaca_api_key,
                                "secret": self.settings.alpaca_api_secret,
                            }
                        )
                    )
                    auth_raw = await ws.recv()
                    auth_msgs = json.loads(auth_raw)
                    authed = any(
                        m.get("T") == "success" and m.get("msg") == "authenticated"
                        for m in auth_msgs
                    )
                    if not authed:
                        self.last_error = f"Alpaca auth failed: {auth_raw}"
                        logger.error(self.last_error)
                        self.connected = False
                        await asyncio.sleep(min(backoff * 2, 30.0))
                        backoff = min(backoff * 2, 30.0)
                        continue

                    self.connected = True
                    self.last_error = None
                    backoff = 1.0
                    logger.info("Alpaca WS authenticated (feed=%s)", self.settings.alpaca_feed)

                    # 3. Subscribe
                    syms = sorted(self.subscribed_symbols)
                    if self.settings.alpaca_feed == "test" and not syms:
                        syms = ["FAKEPACA"]
                    if syms:
                        await self._send_subscription("subscribe", syms)

                    # 4. Read loop
                    async for raw in ws:
                        msgs = json.loads(raw)
                        for m in msgs:
                            await self._handle_message(m)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                logger.warning("Alpaca WS disconnected (%s). Reconnecting in %.1fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            finally:
                self._ws = None
                self.connected = False

    async def _handle_message(self, m: dict) -> None:
        mtype = m.get("T")
        if mtype == "q":
            sym = m["S"]
            ts = _parse_ts(m.get("t"))
            bid = Decimal(str(m.get("bp") or 0))
            ask = Decimal(str(m.get("ap") or 0))
            if bid <= 0 or ask <= 0:
                return
            state = self._last_state.setdefault(
                sym,
                {
                    "bid_price": bid,
                    "bid_size": Decimal("100"),
                    "ask_price": ask,
                    "ask_size": Decimal("100"),
                    "last_price": (bid + ask) / Decimal("2"),
                    "last_size": Decimal("0"),
                    "volume": Decimal("0"),
                    "prev_close": None,
                },
            )
            state["bid_price"] = bid
            state["bid_size"] = Decimal(str(m.get("bs") or 1)) * Decimal("100")
            state["ask_price"] = ask
            state["ask_size"] = Decimal(str(m.get("as") or 1)) * Decimal("100")
            await self.on_quote(
                Quote(
                    symbol=sym,
                    bid_price=state["bid_price"],
                    bid_size=state["bid_size"],
                    ask_price=state["ask_price"],
                    ask_size=state["ask_size"],
                    last_price=state["last_price"],
                    last_size=state["last_size"],
                    volume=state["volume"],
                    prev_close=state["prev_close"],
                    session=get_market_session(ts),
                    source=self.name,
                    timestamp=ts,
                )
            )
        elif mtype == "t":
            sym = m["S"]
            ts = _parse_ts(m.get("t"))
            price = Decimal(str(m.get("p") or 0))
            size = Decimal(str(m.get("s") or 0))
            if price <= 0:
                return
            state = self._last_state.setdefault(
                sym,
                {
                    "bid_price": price,
                    "bid_size": Decimal("100"),
                    "ask_price": price,
                    "ask_size": Decimal("100"),
                    "last_price": price,
                    "last_size": size,
                    "volume": Decimal("0"),
                    "prev_close": None,
                },
            )
            state["last_price"] = price
            state["last_size"] = size
            state["volume"] += size
            await self.on_trade(
                Trade(
                    symbol=sym,
                    price=price,
                    size=size,
                    conditions=list(m.get("c") or []),
                    session=get_market_session(ts),
                    source=self.name,
                    timestamp=ts,
                )
            )
            await self.on_quote(
                Quote(
                    symbol=sym,
                    bid_price=state["bid_price"],
                    bid_size=state["bid_size"],
                    ask_price=state["ask_price"],
                    ask_size=state["ask_size"],
                    last_price=state["last_price"],
                    last_size=state["last_size"],
                    volume=state["volume"],
                    prev_close=state["prev_close"],
                    session=get_market_session(ts),
                    source=self.name,
                    timestamp=ts,
                )
            )
        elif mtype == "b":
            sym = m["S"]
            ts = _parse_ts(m.get("t"))
            await self.on_bar(
                Bar(
                    symbol=sym,
                    timeframe="1m",
                    open=Decimal(str(m["o"])),
                    high=Decimal(str(m["h"])),
                    low=Decimal(str(m["l"])),
                    close=Decimal(str(m["c"])),
                    volume=Decimal(str(m["v"])),
                    vwap=Decimal(str(m["vw"])) if m.get("vw") is not None else None,
                    session=get_market_session(ts),
                    start_time=ts,
                    is_closed=True,
                )
            )
        elif mtype == "error":
            self.last_error = f"Alpaca stream error {m.get('code')}: {m.get('msg')}"
            logger.error(self.last_error)

    async def test_paper_trading_auth(self) -> dict:
        """Optional helper to verify Alpaca Paper Trading REST API credentials."""
        async with httpx.AsyncClient(
            base_url=self.settings.alpaca_paper_api_url,
            headers=self._headers(),
            timeout=10.0,
        ) as client:
            resp = await client.get("/v2/account")
            if resp.status_code != 200:
                return {"ok": False, "status_code": resp.status_code, "error": resp.text[:300]}
            body = resp.json()
            return {
                "ok": True,
                "account_number": body.get("account_number"),
                "status": body.get("status"),
                "buying_power": body.get("buying_power"),
                "equity": body.get("equity"),
                "cash": body.get("cash"),
            }
