from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.engine import TradingSystem

logger = logging.getLogger(__name__)
ws_router = APIRouter()


class WebSocketHub:
    """Coalescing WebSocket hub that throttles high-frequency quotes to clients."""

    def __init__(self, system: TradingSystem, interval_ms: int = 150) -> None:
        self.system = system
        self.interval_sec = interval_ms / 1000.0
        self._clients: set[WebSocket] = set()
        self._pending_quotes: dict[str, dict] = {}
        self._pending_bars: dict[tuple[str, str], dict] = {}
        self._pending_indicators: dict[tuple[str, str], dict] = {}
        self._pending_accounts: dict[str, dict] = {}
        self._pending_events: list[dict] = []
        self._flush_task: asyncio.Task | None = None
        self._running = False

    def start(self) -> None:
        self._running = True
        bus = self.system.bus
        bus.subscribe("quote.l1", self._on_quote)
        bus.subscribe("bar.update", self._on_bar)
        bus.subscribe("indicator.update", self._on_indicator)
        bus.subscribe("order.state", self._on_order)
        bus.subscribe("fill.executed", self._on_fill)
        bus.subscribe("position.update", self._on_position)
        bus.subscribe("account.update", self._on_account)
        bus.subscribe("portfolio.nav", self._on_nav)
        bus.subscribe("alert.triggered", self._on_alert)
        bus.subscribe("replay.frame", self._on_replay_frame)
        bus.subscribe("ai.evaluation", self._on_ai_evaluation)
        self._flush_task = asyncio.create_task(self._flush_loop(), name="ws_hub_flush")

    async def stop(self) -> None:
        self._running = False
        if self._flush_task:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
        for ws in list(self._clients):
            try:
                await ws.close()
            except Exception:
                pass
        self._clients.clear()

    async def _on_quote(self, q: Any) -> None:
        self._pending_quotes[q.symbol] = q.model_dump(mode="json")

    async def _on_bar(self, b: Any) -> None:
        self._pending_bars[(b.symbol, b.timeframe)] = b.model_dump(mode="json")

    async def _on_indicator(self, ind: Any) -> None:
        self._pending_indicators[(ind.symbol, ind.timeframe)] = ind.model_dump(mode="json")

    async def _on_account(self, acc: Any) -> None:
        self._pending_accounts[acc.account_id] = acc.model_dump(mode="json")

    async def _on_order(self, o: Any) -> None:
        self._pending_events.append({"type": "order", "data": o.model_dump(mode="json")})

    async def _on_fill(self, f: Any) -> None:
        self._pending_events.append({"type": "fill", "data": f.model_dump(mode="json")})

    async def _on_position(self, p: Any) -> None:
        self._pending_events.append({"type": "position", "data": p.model_dump(mode="json")})

    async def _on_nav(self, pt: Any) -> None:
        self._pending_events.append({"type": "nav", "data": pt.model_dump(mode="json")})

    async def _on_alert(self, ev: Any) -> None:
        self._pending_events.append({"type": "alert", "data": ev.model_dump(mode="json")})

    async def _on_replay_frame(self, frame: dict) -> None:
        await self._broadcast(frame)

    async def _on_ai_evaluation(self, snap: Any) -> None:
        await self._broadcast({"type": "ai_evaluation", "data": snap.model_dump(mode="json")})

    async def _broadcast(self, payload: dict) -> None:
        if not self._clients:
            return
        msg = json.dumps(payload, ensure_ascii=False)
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def _flush_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self.interval_sec)
            if not self._clients:
                self._pending_quotes.clear()
                self._pending_bars.clear()
                self._pending_indicators.clear()
                self._pending_accounts.clear()
                self._pending_events.clear()
                continue

            if (
                self._pending_quotes
                or self._pending_bars
                or self._pending_indicators
                or self._pending_accounts
                or self._pending_events
            ):
                quotes = list(self._pending_quotes.values())
                bars = list(self._pending_bars.values())
                indicators = list(self._pending_indicators.values())
                accounts = list(self._pending_accounts.values())
                events = list(self._pending_events)
                self._pending_quotes.clear()
                self._pending_bars.clear()
                self._pending_indicators.clear()
                self._pending_accounts.clear()
                self._pending_events.clear()

                await self._broadcast(
                    {
                        "type": "batch",
                        "quotes": quotes,
                        "bars": bars,
                        "indicators": indicators,
                        "accounts": accounts,
                        "events": events,
                    }
                )

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        snapshot = {
            "type": "snapshot",
            "market_status": self.system.market_status(),
            "quotes": [q.model_dump(mode="json") for q in self.system.latest_quotes.values()],
            "accounts": [a.model_dump(mode="json") for a in self.system.portfolio.list_accounts()],
            "positions": [p.model_dump(mode="json") for p in self.system.portfolio.list_positions()],
            "orders": [o.model_dump(mode="json") for o in self.system.oms.list_orders()[:100]],
            "fills": [f.model_dump(mode="json") for f in self.system.oms.list_fills(limit=100)],
            "alert_rules": [r.model_dump(mode="json") for r in self.system.alerts.list_rules()],
            "alert_events": [e.model_dump(mode="json") for e in self.system.alerts.list_events(limit=50)],
            "replay_clock": self.system.replay.clock.model_dump(mode="json"),
            "replay_accounts": [a.model_dump(mode="json") for a in self.system.replay.portfolio.list_accounts()],
            "replay_positions": [p.model_dump(mode="json") for p in self.system.replay.portfolio.list_positions()],
            "replay_orders": [o.model_dump(mode="json") for o in self.system.replay.oms.list_orders()[:100]],
            "replay_fills": [f.model_dump(mode="json") for f in self.system.replay.oms.list_fills(limit=100)],
            "evaluations": [e.model_dump(mode="json") for e in self.system.repo.load_trade_evaluations(limit=40)],
        }
        await ws.send_text(json.dumps(snapshot, ensure_ascii=False))

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)


@ws_router.websocket("/ws/stream")
async def websocket_stream(ws: WebSocket) -> None:
    hub: WebSocketHub = ws.app.state.ws_hub
    await hub.connect(ws)
    try:
        while True:
            raw = await ws.receive_text()
            try:
                cmd = json.loads(raw)
                if cmd.get("action") == "subscribe" and isinstance(cmd.get("symbols"), list):
                    await hub.system.subscribe_symbols(cmd["symbols"])
                elif cmd.get("action") == "ping":
                    await ws.send_text(json.dumps({"type": "pong"}))
            except json.JSONDecodeError:
                pass
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception:
        hub.disconnect(ws)
