from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from statistics import pstdev

from app.core.calendar import to_et
from app.core.models import (
    Account,
    Bar,
    EngineMode,
    Fill,
    IndicatorSnapshot,
    Order,
    OrderSide,
    Position,
    Quote,
    TradeActionType,
    TradeAnalysisSnapshot,
)


def classify_action(side: OrderSide, qty_before: Decimal, fill_qty: Decimal) -> TradeActionType:
    if side == OrderSide.BUY:
        if qty_before == 0:
            return TradeActionType.OPEN_LONG
        if qty_before > 0:
            return TradeActionType.ADD_LONG
        if fill_qty >= abs(qty_before):
            return TradeActionType.CLOSE_LONG
        return TradeActionType.COVER_SHORT
    else:
        if qty_before == 0:
            return TradeActionType.OPEN_SHORT
        if qty_before < 0:
            return TradeActionType.OPEN_SHORT
        if fill_qty >= qty_before:
            return TradeActionType.CLOSE_LONG
        return TradeActionType.REDUCE_LONG


def _compute_atr14(bars: list[Bar]) -> float | None:
    if len(bars) < 2:
        return None
    trs: list[float] = []
    window = bars[-15:]
    for i in range(1, len(window)):
        h = float(window[i].high)
        l = float(window[i].low)
        pc = float(window[i - 1].close)
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return round(sum(trs) / len(trs), 4) if trs else None


def _detect_rsi_divergence(bars: list[Bar], indicators: list[IndicatorSnapshot]) -> str:
    if len(bars) < 10 or len(indicators) < 10:
        return "NONE"
    p_recent = float(bars[-1].close)
    p_prev = max(float(b.high) for b in bars[-10:-3])
    p_prev_low = min(float(b.low) for b in bars[-10:-3])
    r_recent = indicators[-1].rsi_14
    prev_rsis = [x.rsi_14 for x in indicators[-10:-3] if x.rsi_14 is not None]
    if r_recent is None or not prev_rsis:
        return "NONE"
    if p_recent >= p_prev and r_recent < max(prev_rsis) - 4.0:
        return "BEARISH_DIVERGENCE"
    if p_recent <= p_prev_low and r_recent > min(prev_rsis) + 4.0:
        return "BULLISH_DIVERGENCE"
    return "NONE"


def build_trade_snapshot(
    *,
    mode: EngineMode,
    epoch_id: int,
    account: Account,
    order: Order,
    fill: Fill | None,
    quote: Quote,
    bars_le_t: list[Bar],
    indicators_le_t: list[IndicatorSnapshot],
    qty_before: Decimal,
    position_after: Position | None,
    timestamp_t: datetime,
) -> TradeAnalysisSnapshot:
    """Build a strictly No-Look-Ahead TradeAnalysisSnapshot frozen at timestamp_t."""
    # Defensive hard filter guaranteeing zero future leakage even if caller forgot
    safe_bars = [b for b in bars_le_t if b.start_time <= timestamp_t]
    safe_inds = [i for i in indicators_le_t if i.timestamp <= timestamp_t]
    last_ind = safe_inds[-1] if safe_inds else None

    exec_price = float(fill.exec_price) if fill else float(order.limit_price or order.stop_price or quote.last_price)
    fill_qty = fill.quantity if fill else order.quantity
    action = classify_action(order.side, qty_before, fill_qty) if fill else TradeActionType.PLACE_ORDER

    # Price & market structure context (<= T)
    recent_20 = safe_bars[-20:]
    hi_20 = max((float(b.high) for b in recent_20), default=exec_price)
    lo_20 = min((float(b.low) for b in recent_20), default=exec_price)
    vwap = last_ind.vwap if (last_ind and last_ind.vwap) else exec_price
    vwap_dev = ((exec_price - vwap) / vwap * 100.0) if vwap > 0 else 0.0

    rets = []
    for i in range(1, len(recent_20)):
        pc = float(recent_20[i - 1].close)
        if pc > 0:
            rets.append((float(recent_20[i].close) - pc) / pc * 100.0)
    realized_vol = round(pstdev(rets), 4) if len(rets) >= 2 else 0.0

    ret_5 = 0.0
    if len(safe_bars) >= 6:
        c0 = float(safe_bars[-6].close)
        if c0 > 0:
            ret_5 = (exec_price - c0) / c0 * 100.0

    atr_14 = _compute_atr14(safe_bars)

    # Trend alignment
    trend = "MIXED"
    if last_ind and last_ind.ema_12 and last_ind.ema_26 and last_ind.sma_20:
        if last_ind.ema_12 > last_ind.ema_26 and exec_price > last_ind.sma_20:
            trend = "BULLISH_STACK"
        elif last_ind.ema_12 < last_ind.ema_26 and exec_price < last_ind.sma_20:
            trend = "BEARISH_STACK"

    vol_trend = "NORMAL"
    if len(safe_bars) >= 4:
        v_last = float(safe_bars[-1].volume)
        v_prev = sum(float(b.volume) for b in safe_bars[-4:-1]) / 3.0
        if v_prev > 0 and v_last > v_prev * 1.4:
            vol_trend = "EXPANDING"
        elif v_prev > 0 and v_last < v_prev * 0.65:
            vol_trend = "CONTRACTING"

    # Risk-Reward calculation
    sl = order.attach_stop_loss or (position_after.stop_loss_price if position_after else None)
    tp = order.attach_take_profit or (position_after.take_profit_price if position_after else None)
    nav_f = float(account.nav) if account.nav > 0 else 1.0
    risk_usd: float | None = None
    risk_pct_nav: float | None = None
    rr_ratio: float | None = None

    if sl is not None:
        sl_f = float(sl)
        risk_per_share = abs(exec_price - sl_f)
        if risk_per_share > 0:
            risk_usd = round(risk_per_share * float(fill_qty), 2)
            risk_pct_nav = round(risk_usd / nav_f * 100.0, 2)
            if tp is not None:
                reward_per_share = abs(float(tp) - exec_price)
                rr_ratio = round(reward_per_share / risk_per_share, 2)

    qty_after = position_after.quantity if position_after else Decimal("0")
    pos_val_after = abs(float(qty_after) * exec_price)
    exposure_pct = round(pos_val_after / nav_f * 100.0, 2)

    return TradeAnalysisSnapshot(
        mode=mode,
        epoch_id=epoch_id,
        account_id=account.account_id,
        order_id=order.order_id,
        fill_id=fill.fill_id if fill else None,
        action=action,
        symbol=order.symbol.upper(),
        timestamp=timestamp_t,
        session=quote.session,
        execution_context={
            "timestamp_et": to_et(timestamp_t).strftime("%Y-%m-%d %H:%M:%S ET"),
            "order_type": order.order_type.value,
            "side": order.side.value,
            "quantity": float(fill_qty),
            "exec_price": round(exec_price, 4),
            "ref_bid": float(quote.bid_price),
            "ref_ask": float(quote.ask_price),
            "spread_bps": float(quote.spread_bps),
            "slippage_per_share": float(fill.slippage_per_share) if fill else 0.0,
            "fees_usd": float(fill.commission + fill.sec_fee + fill.taf_fee) if fill else 0.0,
        },
        price_context={
            "vwap": round(vwap, 4),
            "vwap_deviation_pct": round(vwap_dev, 2),
            "recent_20_high": round(hi_20, 2),
            "recent_20_low": round(lo_20, 2),
            "distance_to_20bar_high_pct": round((exec_price - hi_20) / hi_20 * 100.0, 2) if hi_20 > 0 else 0.0,
            "distance_to_20bar_low_pct": round((exec_price - lo_20) / lo_20 * 100.0, 2) if lo_20 > 0 else 0.0,
            "atr_14": atr_14,
            "realized_vol_20bar_pct": realized_vol,
            "recent_5bars_return_pct": round(ret_5, 2),
        },
        indicators=last_ind,
        volume_context={
            "cur_bar_vol": float(safe_bars[-1].volume) if safe_bars else 0.0,
            "vol_sma_20": last_ind.volume_sma_20 if last_ind else None,
            "volume_ratio_vs_sma20": last_ind.volume_ratio if last_ind else None,
            "bar_volume_trend": vol_trend,
            "trend_alignment": trend,
            "divergence_hint": _detect_rsi_divergence(safe_bars, safe_inds),
        },
        position_context={
            "account_type": account.account_type.value,
            "nav": float(account.nav),
            "buying_power": float(account.buying_power),
            "qty_before": float(qty_before),
            "qty_after": float(qty_after),
            "avg_cost": float(position_after.avg_cost) if position_after else 0.0,
            "position_value_after": round(pos_val_after, 2),
            "exposure_pct_nav": exposure_pct,
            "unrealized_pnl": float(position_after.unrealized_pnl) if position_after else 0.0,
            "realized_pnl": float(account.realized_pnl),
            "current_max_drawdown_pct": round(float(account.max_drawdown) * 100.0, 2),
        },
        risk_context={
            "planned_stop_loss": float(sl) if sl is not None else None,
            "planned_take_profit": float(tp) if tp is not None else None,
            "risk_reward_ratio": rr_ratio,
            "risk_amount_usd": risk_usd,
            "risk_pct_nav": risk_pct_nav,
            "has_stop_loss": sl is not None,
        },
    )
