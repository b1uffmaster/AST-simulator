from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from app.core.calendar import MarketSession


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class DecimalModel(BaseModel):
    model_config = ConfigDict(use_enum_values=False)

    @field_serializer("*", when_used="json")
    def _serialize_decimal(self, value: Any) -> Any:
        if isinstance(value, Decimal):
            return format(value, "f")
        return value


class EngineMode(str, Enum):
    LIVE = "LIVE"
    REPLAY = "REPLAY"


class ReplayState(str, Enum):
    STOPPED = "STOPPED"
    PLAYING = "PLAYING"
    PAUSED = "PAUSED"


# ------------------------------------------------------------------
# Market Data
# ------------------------------------------------------------------
class Quote(DecimalModel):
    symbol: str
    bid_price: Decimal
    bid_size: Decimal = Decimal("100")
    ask_price: Decimal
    ask_size: Decimal = Decimal("100")
    last_price: Decimal
    last_size: Decimal = Decimal("0")
    volume: Decimal = Decimal("0")
    prev_close: Decimal | None = None
    session: MarketSession = MarketSession.REGULAR
    source: str = "mock"
    is_synthetic_book: bool = False
    timestamp: datetime = Field(default_factory=utc_now)

    @computed_field
    @property
    def mid_price(self) -> Decimal:
        return ((self.bid_price + self.ask_price) / Decimal("2")).quantize(Decimal("0.0001"))

    @computed_field
    @property
    def spread(self) -> Decimal:
        return (self.ask_price - self.bid_price).quantize(Decimal("0.0001"))

    @computed_field
    @property
    def spread_bps(self) -> Decimal:
        mid = (self.bid_price + self.ask_price) / Decimal("2")
        if mid <= 0:
            return Decimal("0")
        return (self.spread / mid * Decimal("10000")).quantize(Decimal("0.01"))

    @computed_field
    @property
    def change(self) -> Decimal:
        if self.prev_close is None or self.prev_close <= 0:
            return Decimal("0")
        return (self.last_price - self.prev_close).quantize(Decimal("0.0001"))

    @computed_field
    @property
    def change_pct(self) -> Decimal:
        if self.prev_close is None or self.prev_close <= 0:
            return Decimal("0")
        return ((self.last_price - self.prev_close) / self.prev_close * Decimal("100")).quantize(Decimal("0.01"))


class Trade(DecimalModel):
    symbol: str
    price: Decimal
    size: Decimal
    conditions: list[str] = Field(default_factory=list)
    session: MarketSession = MarketSession.REGULAR
    source: str = "mock"
    timestamp: datetime = Field(default_factory=utc_now)


class Bar(DecimalModel):
    symbol: str
    timeframe: Literal["1m", "1d"]
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    vwap: Decimal | None = None
    session: MarketSession = MarketSession.REGULAR
    start_time: datetime
    is_closed: bool = False


class IndicatorSnapshot(BaseModel):
    symbol: str
    timeframe: Literal["1m", "1d"]
    timestamp: datetime
    vwap: float | None = None
    sma_20: float | None = None
    ema_12: float | None = None
    ema_26: float | None = None
    rsi_14: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_hist: float | None = None
    volume_sma_20: float | None = None
    volume_ratio: float | None = None


# ------------------------------------------------------------------
# Orders & Execution
# ------------------------------------------------------------------
class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP_LOSS = "STOP_LOSS"
    TAKE_PROFIT = "TAKE_PROFIT"


class TimeInForce(str, Enum):
    DAY = "DAY"
    GTC = "GTC"
    IOC = "IOC"
    FOK = "FOK"


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


TERMINAL_ORDER_STATUSES: frozenset[OrderStatus] = frozenset({
    OrderStatus.FILLED,
    OrderStatus.CANCELED,
    OrderStatus.REJECTED,
    OrderStatus.EXPIRED,
})


class OrderCreateRequest(DecimalModel):
    account_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    tif: TimeInForce = TimeInForce.DAY
    quantity: Decimal = Field(gt=0)
    limit_price: Decimal | None = Field(default=None, gt=0)
    stop_price: Decimal | None = Field(default=None, gt=0)
    extended_hours: bool = False
    # Optional attached bracket stop-loss / take-profit (also used for R:R evaluation)
    attach_stop_loss: Decimal | None = Field(default=None, gt=0)
    attach_take_profit: Decimal | None = Field(default=None, gt=0)
    mode: EngineMode = EngineMode.LIVE


class Order(DecimalModel):
    order_id: str = Field(default_factory=lambda: new_id("ord"))
    account_id: str
    mode: EngineMode = EngineMode.LIVE
    symbol: str
    side: OrderSide
    order_type: OrderType
    tif: TimeInForce = TimeInForce.DAY
    quantity: Decimal
    filled_qty: Decimal = Decimal("0")
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    is_triggered: bool = True
    extended_hours: bool = False
    avg_fill_price: Decimal | None = None
    status: OrderStatus = OrderStatus.PENDING
    reject_reason: str | None = None
    reserved_cash: Decimal = Decimal("0")
    reserved_qty: Decimal = Decimal("0")
    total_commission: Decimal = Decimal("0")
    total_fees: Decimal = Decimal("0")
    total_slippage_cost: Decimal = Decimal("0")
    parent_order_id: str | None = None
    oco_group_id: str | None = None
    attach_stop_loss: Decimal | None = None
    attach_take_profit: Decimal | None = None
    risk_reward_ratio: Decimal | None = None
    risk_amount_usd: Decimal | None = None
    risk_pct_nav: Decimal | None = None
    source_tag: str = "USER"  # USER | BRACKET | AUTO_STOP_LOSS
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @computed_field
    @property
    def remaining_qty(self) -> Decimal:
        return self.quantity - self.filled_qty


class Fill(DecimalModel):
    fill_id: str = Field(default_factory=lambda: new_id("fil"))
    order_id: str
    account_id: str
    symbol: str
    side: OrderSide
    quantity: Decimal
    exec_price: Decimal
    ref_price: Decimal
    slippage_per_share: Decimal
    commission: Decimal
    sec_fee: Decimal
    taf_fee: Decimal
    trade_date: date
    settle_date: date
    executed_at: datetime = Field(default_factory=utc_now)


# ------------------------------------------------------------------
# Portfolio & Account
# ------------------------------------------------------------------
class AccountType(str, Enum):
    CASH = "CASH"
    MARGIN = "MARGIN"


class Position(DecimalModel):
    account_id: str
    mode: EngineMode = EngineMode.LIVE
    symbol: str
    quantity: Decimal = Decimal("0")
    reserved_qty: Decimal = Decimal("0")
    avg_cost: Decimal = Decimal("0")
    cost_basis: Decimal = Decimal("0")
    market_price: Decimal = Decimal("0")
    market_value: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    stop_loss_price: Decimal | None = None
    take_profit_price: Decimal | None = None
    exposure_pct_nav: Decimal = Decimal("0")
    open_risk_usd: Decimal | None = None
    open_rr_ratio: Decimal | None = None
    updated_at: datetime = Field(default_factory=utc_now)

    @computed_field
    @property
    def available_qty(self) -> Decimal:
        if self.quantity >= 0:
            return max(Decimal("0"), self.quantity - self.reserved_qty)
        return Decimal("0")

    @computed_field
    @property
    def unrealized_pnl_pct(self) -> Decimal:
        abs_basis = abs(self.cost_basis)
        if abs_basis <= 0:
            return Decimal("0")
        return (self.unrealized_pnl / abs_basis * Decimal("100")).quantize(Decimal("0.01"))


class Account(DecimalModel):
    account_id: str
    name: str
    account_type: AccountType
    settled_cash: Decimal
    unsettled_cash: Decimal = Decimal("0")
    reserved_cash: Decimal = Decimal("0")
    margin_loan: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    initial_capital: Decimal
    nav: Decimal
    high_water_mark: Decimal
    max_drawdown: Decimal = Decimal("0")
    buying_power: Decimal
    max_position_pct: Decimal = Decimal("0.25")
    auto_stop_loss_pct: Decimal | None = None
    updated_at: datetime = Field(default_factory=utc_now)


class AccountRiskUpdate(DecimalModel):
    max_position_pct: Decimal | None = Field(default=None, gt=0, le=1)
    auto_stop_loss_pct: Decimal | None = Field(default=None, gt=0, le=Decimal("0.90"))


class SettlementLot(DecimalModel):
    lot_id: str = Field(default_factory=lambda: new_id("stl"))
    account_id: str
    fill_id: str
    symbol: str
    amount: Decimal
    trade_date: date
    settle_date: date
    settled: bool = False


class EquityPoint(DecimalModel):
    account_id: str
    timestamp: datetime
    nav: Decimal
    cash: Decimal
    drawdown: Decimal


# ------------------------------------------------------------------
# Alerts
# ------------------------------------------------------------------
class AlertType(str, Enum):
    PRICE_ABOVE = "PRICE_ABOVE"
    PRICE_BELOW = "PRICE_BELOW"
    VOLUME_SPIKE = "VOLUME_SPIKE"
    EXTENDED_MOVE_PCT = "EXTENDED_MOVE_PCT"


class AlertRuleCreate(BaseModel):
    symbol: str
    alert_type: AlertType
    threshold: float = Field(gt=0)
    cooldown_seconds: int = Field(default=60, ge=5, le=86400)
    enabled: bool = True
    note: str = ""


class AlertRule(AlertRuleCreate):
    rule_id: str = Field(default_factory=lambda: new_id("alr"))
    created_at: datetime = Field(default_factory=utc_now)
    last_triggered_at: datetime | None = None


class AlertEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: new_id("evt"))
    rule_id: str
    symbol: str
    alert_type: AlertType
    message: str
    value: float
    threshold: float
    session: MarketSession
    triggered_at: datetime = Field(default_factory=utc_now)


# ------------------------------------------------------------------
# v2: Time-Travel Replay Clock & AI Trade Evaluation
# ------------------------------------------------------------------
class ReplayClock(BaseModel):
    state: ReplayState = ReplayState.PAUSED
    window_start: datetime
    window_end: datetime
    current_time: datetime
    speed: Literal[1, 5, 10] = 1
    granularity: Literal["1m"] = "1m"
    session: MarketSession = MarketSession.CLOSED
    skip_closed_sessions: bool = True
    epoch_id: int = 0
    active_symbols: list[str] = Field(default_factory=list)
    data_source: str = "empty"


class EvaluationVerdict(str, Enum):
    REASONABLE = "REASONABLE"        # 合理
    QUESTIONABLE = "QUESTIONABLE"    # 存疑
    HIGH_RISK = "HIGH_RISK"          # 高风险


class TradeActionType(str, Enum):
    OPEN_LONG = "OPEN_LONG"
    ADD_LONG = "ADD_LONG"
    REDUCE_LONG = "REDUCE_LONG"
    CLOSE_LONG = "CLOSE_LONG"
    OPEN_SHORT = "OPEN_SHORT"
    COVER_SHORT = "COVER_SHORT"
    PLACE_ORDER = "PLACE_ORDER"


class TradeAnalysisSnapshot(BaseModel):
    snapshot_id: str = Field(default_factory=lambda: new_id("eval"))
    mode: EngineMode
    epoch_id: int = 0
    account_id: str
    order_id: str
    fill_id: str | None = None
    action: TradeActionType
    symbol: str
    timestamp: datetime
    session: MarketSession

    # Frozen <= T context
    execution_context: dict[str, Any] = Field(default_factory=dict)
    price_context: dict[str, Any] = Field(default_factory=dict)
    indicators: IndicatorSnapshot | None = None
    volume_context: dict[str, Any] = Field(default_factory=dict)
    position_context: dict[str, Any] = Field(default_factory=dict)
    risk_context: dict[str, Any] = Field(default_factory=dict)

    # AI evaluation result
    status: Literal["PENDING", "DONE", "ERROR"] = "PENDING"
    provider: str = "rule_based"
    verdict: EvaluationVerdict | None = None
    confidence: float | None = None
    strategy_tag: str | None = None
    timing_analysis: str | None = None
    risk_analysis: str | None = None
    consistency_analysis: str | None = None
    suggestions: list[str] = Field(default_factory=list)
    error_message: str | None = None
    latency_ms: int | None = None
    created_at: datetime = Field(default_factory=utc_now)
