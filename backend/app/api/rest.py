from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.core.models import (
    AccountRiskUpdate,
    AlertRuleCreate,
    EngineMode,
    OrderCreateRequest,
)
from app.services.engine import TradingSystem

router = APIRouter(prefix="/api")


def _sys(request: Request) -> TradingSystem:
    return request.app.state.trading_system


def _parse_mode(mode: str) -> EngineMode:
    return EngineMode.REPLAY if mode.upper() == "REPLAY" else EngineMode.LIVE


class SubscribeRequest(BaseModel):
    symbols: list[str] = Field(min_length=1)


class PositionStopUpdate(BaseModel):
    stop_loss_price: Decimal | None = Field(default=None, gt=0)


class ReplayInitRequest(BaseModel):
    symbols: list[str] | None = None
    force_refresh: bool = False


class ReplaySeekRequest(BaseModel):
    target_time: datetime
    reset_portfolio: bool = True


class ReplayPlayRequest(BaseModel):
    speed: Literal[1, 5, 10] | None = None


class ReplaySpeedRequest(BaseModel):
    speed: Literal[1, 5, 10]


class ReplayStepRequest(BaseModel):
    minutes: int = Field(default=1, ge=1, le=60)


@router.get("/health")
async def health(request: Request) -> dict:
    sys = _sys(request)
    return {"status": "ok", "market_data": sys.market_status()}


@router.get("/market-data/status")
async def market_data_status(request: Request) -> dict:
    return _sys(request).market_status()


@router.get("/market-data/alpaca-check")
async def alpaca_check(request: Request) -> dict:
    return await _sys(request).test_alpaca_paper_account()


@router.post("/symbols/subscribe")
async def subscribe_symbols(req: SubscribeRequest, request: Request) -> dict:
    syms = await _sys(request).subscribe_symbols(req.symbols)
    return {"subscribed_symbols": syms}


@router.get("/quotes")
async def list_quotes(
    request: Request, mode: Literal["LIVE", "REPLAY"] = Query(default="LIVE")
) -> list[dict]:
    sys = _sys(request)
    src = sys.replay.latest_quotes if mode == "REPLAY" else sys.latest_quotes
    return [q.model_dump(mode="json") for q in sorted(src.values(), key=lambda x: x.symbol)]


@router.get("/bars/{symbol}")
async def get_bars(
    symbol: str,
    request: Request,
    timeframe: Literal["1m", "1d"] = Query(default="1m"),
    limit: int = Query(default=180, ge=10, le=500),
    mode: Literal["LIVE", "REPLAY"] = Query(default="LIVE"),
) -> dict:
    sys = _sys(request)
    em = _parse_mode(mode)
    bars, inds = sys.get_bars_with_indicators(symbol, timeframe=timeframe, limit=limit, mode=em)
    return {
        "symbol": symbol.upper(),
        "timeframe": timeframe,
        "mode": em.value,
        "bars": [b.model_dump(mode="json") for b in bars],
        "indicators": [i.model_dump(mode="json") for i in inds],
    }


@router.get("/accounts")
async def list_accounts(
    request: Request, mode: Literal["LIVE", "REPLAY"] = Query(default="LIVE")
) -> list[dict]:
    sys = _sys(request)
    pm = sys.replay.portfolio if mode == "REPLAY" else sys.portfolio
    return [a.model_dump(mode="json") for a in pm.list_accounts()]


@router.patch("/accounts/{account_id}/risk")
async def update_account_risk(account_id: str, body: AccountRiskUpdate, request: Request) -> dict:
    acc = await _sys(request).update_account_risk(account_id, body)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    return acc.model_dump(mode="json")


@router.post("/accounts/{account_id}/reset")
async def reset_account(account_id: str, request: Request) -> dict:
    acc = await _sys(request).reset_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="Account not found")
    return acc.model_dump(mode="json")


@router.get("/accounts/{account_id}/equity-curve")
async def equity_curve(
    account_id: str, request: Request, limit: int = Query(default=200, ge=10, le=1000)
) -> list[dict]:
    pts = _sys(request).repo.load_equity_curve(account_id, limit=limit)
    return [p.model_dump(mode="json") for p in pts]


@router.get("/accounts/{account_id}/settlements")
async def settlements(account_id: str, request: Request) -> list[dict]:
    sys = _sys(request)
    pm = sys.replay.portfolio if account_id.startswith("acc_replay_") else sys.portfolio
    lots = pm.list_settlement_lots(account_id)
    return [l.model_dump(mode="json") for l in lots]


@router.get("/positions")
async def list_positions(
    request: Request,
    account_id: str | None = Query(default=None),
    mode: Literal["LIVE", "REPLAY"] = Query(default="LIVE"),
) -> list[dict]:
    sys = _sys(request)
    pm = sys.replay.portfolio if (mode == "REPLAY" or (account_id and account_id.startswith("acc_replay_"))) else sys.portfolio
    return [p.model_dump(mode="json") for p in pm.list_positions(account_id)]


@router.patch("/positions/{account_id}/{symbol}/stop-loss")
async def set_position_stop(
    account_id: str, symbol: str, body: PositionStopUpdate, request: Request
) -> dict:
    pos = await _sys(request).update_position_stop_loss(account_id, symbol, body.stop_loss_price)
    if not pos:
        raise HTTPException(status_code=404, detail="Active position not found")
    return pos.model_dump(mode="json")


@router.get("/orders")
async def list_orders(
    request: Request,
    account_id: str | None = Query(default=None),
    active_only: bool = Query(default=False),
    mode: Literal["LIVE", "REPLAY"] = Query(default="LIVE"),
) -> list[dict]:
    sys = _sys(request)
    oms = sys.replay.oms if (mode == "REPLAY" or (account_id and account_id.startswith("acc_replay_"))) else sys.oms
    return [o.model_dump(mode="json") for o in oms.list_orders(account_id, active_only)]


@router.post("/orders")
async def submit_order(body: OrderCreateRequest, request: Request) -> dict:
    order = await _sys(request).submit_order(body)
    return order.model_dump(mode="json")


@router.delete("/orders/{order_id}")
async def cancel_order(
    order_id: str,
    request: Request,
    mode: Literal["LIVE", "REPLAY"] = Query(default="LIVE"),
) -> dict:
    order = await _sys(request).cancel_order(order_id, mode=_parse_mode(mode))
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order.model_dump(mode="json")


@router.get("/fills")
async def list_fills(
    request: Request,
    account_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    mode: Literal["LIVE", "REPLAY"] = Query(default="LIVE"),
) -> list[dict]:
    sys = _sys(request)
    oms = sys.replay.oms if (mode == "REPLAY" or (account_id and account_id.startswith("acc_replay_"))) else sys.oms
    return [f.model_dump(mode="json") for f in oms.list_fills(account_id, limit=limit)]


@router.get("/alerts/rules")
async def list_alert_rules(request: Request) -> list[dict]:
    return [r.model_dump(mode="json") for r in _sys(request).alerts.list_rules()]


@router.post("/alerts/rules")
async def create_alert_rule(body: AlertRuleCreate, request: Request) -> dict:
    rule = _sys(request).add_alert_rule(body)
    return rule.model_dump(mode="json")


@router.delete("/alerts/rules/{rule_id}")
async def delete_alert_rule(rule_id: str, request: Request) -> dict:
    if not _sys(request).remove_alert_rule(rule_id):
        raise HTTPException(status_code=404, detail="Alert rule not found")
    return {"deleted": True, "rule_id": rule_id}


@router.get("/alerts/events")
async def list_alert_events(
    request: Request, limit: int = Query(default=50, ge=1, le=200)
) -> list[dict]:
    return [e.model_dump(mode="json") for e in _sys(request).alerts.list_events(limit=limit)]


# ------------------------------------------------------------------
# v2: 7-Day Time-Travel Replay API
# ------------------------------------------------------------------
@router.get("/replay/status")
async def replay_status(request: Request) -> dict:
    return _sys(request).replay.clock.model_dump(mode="json")


@router.post("/replay/init")
async def replay_init(body: ReplayInitRequest, request: Request) -> dict:
    clock = await _sys(request).replay.initialize(body.symbols, force_refresh=body.force_refresh)
    return clock.model_dump(mode="json")


@router.post("/replay/seek")
async def replay_seek(body: ReplaySeekRequest, request: Request) -> dict:
    clock = await _sys(request).replay.seek(body.target_time, reset_portfolio=body.reset_portfolio)
    return clock.model_dump(mode="json")


@router.post("/replay/play")
async def replay_play(body: ReplayPlayRequest, request: Request) -> dict:
    clock = await _sys(request).replay.play(body.speed)
    return clock.model_dump(mode="json")


@router.post("/replay/pause")
async def replay_pause(request: Request) -> dict:
    clock = await _sys(request).replay.pause()
    return clock.model_dump(mode="json")


@router.post("/replay/speed")
async def replay_speed(body: ReplaySpeedRequest, request: Request) -> dict:
    clock = await _sys(request).replay.set_speed(body.speed)
    return clock.model_dump(mode="json")


@router.post("/replay/step")
async def replay_step(body: ReplayStepRequest, request: Request) -> dict:
    clock = await _sys(request).replay.step_bars(body.minutes)
    return clock.model_dump(mode="json")


# ------------------------------------------------------------------
# v2: AI Trade Coach & Strategy Evaluation API
# ------------------------------------------------------------------
@router.get("/ai/status")
async def ai_status(request: Request) -> dict:
    sys = _sys(request)
    return {
        "provider": sys.ai_coach.active_provider,
        "configured": sys.settings.ai_coach_provider,
        "gemini_model": sys.settings.gemini_model,
        "has_gemini_key": bool(sys.settings.gemini_api_key),
    }


@router.get("/ai/evaluations")
async def list_ai_evaluations(
    request: Request,
    mode: Literal["LIVE", "REPLAY"] | None = Query(default=None),
    account_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict]:
    em = _parse_mode(mode) if mode else None
    snaps = _sys(request).repo.load_trade_evaluations(mode=em, account_id=account_id, limit=limit)
    return [s.model_dump(mode="json") for s in snaps]
