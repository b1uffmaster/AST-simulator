from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.rest import router as rest_router
from app.api.ws import WebSocketHub, ws_router
from app.config import Settings, get_settings
from app.services.engine import TradingSystem

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        system = TradingSystem(cfg)
        hub = WebSocketHub(system, interval_ms=cfg.ws_broadcast_interval_ms)
        app.state.trading_system = system
        app.state.ws_hub = hub
        await system.start()
        hub.start()
        try:
            yield
        finally:
            await hub.stop()
            await system.stop()

    app = FastAPI(title=cfg.app_name, version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(rest_router)
    app.include_router(ws_router)
    return app


app = create_app()
