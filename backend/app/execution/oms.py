from __future__ import annotations

import logging
from decimal import Decimal, ROUND_HALF_UP

from app.config import Settings
from app.core.calendar import (
    MarketSession,
    get_market_session,
    next_settlement_date,
    trade_date_et,
)
from app.core.models import (
    Fill,
    Order,
    OrderCreateRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
    SettlementLot,
    TERMINAL_ORDER_STATUSES,
    TimeInForce,
    new_id,
    utc_now,
)
from app.execution.fees import compute_slippage_price, estimate_fees
from app.execution.portfolio import PortfolioManager
from app.execution.state_machine import transition_order

logger = logging.getLogger(__name__)
_CENT = Decimal("0.01")
_PRICE_Q = Decimal("0.0001")


class ExecutionResult:
    def __init__(self) -> None:
        self.orders_changed: list[Order] = []
        self.fills: list[Fill] = []
        self.settlement_lots: list[SettlementLot] = []


class OrderManagementSystem:
    """Simulated US equity matching engine & OMS with state machine enforcement."""

    def __init__(self, settings: Settings, portfolio: PortfolioManager) -> None:
        self.settings = settings
        self.portfolio = portfolio
        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []
        self._latest_quotes: dict[str, Quote] = {}

    def load_state(self, orders: list[Order], fills: list[Fill]) -> None:
        self.orders = {o.order_id: o for o in orders}
        self.fills = list(fills)

    def update_quote_cache(self, quote: Quote) -> None:
        self._latest_quotes[quote.symbol.upper()] = quote

    def get_order(self, order_id: str) -> Order | None:
        return self.orders.get(order_id)

    def list_orders(self, account_id: str | None = None, active_only: bool = False) -> list[Order]:
        out: list[Order] = []
        for o in self.orders.values():
            if account_id and o.account_id != account_id:
                continue
            if active_only and o.status in TERMINAL_ORDER_STATUSES:
                continue
            out.append(o)
        return sorted(out, key=lambda x: x.created_at, reverse=True)

    def list_fills(self, account_id: str | None = None, limit: int = 100) -> list[Fill]:
        out = [f for f in self.fills if not account_id or f.account_id == account_id]
        return list(reversed(out[-limit:]))

    def _oco_shared_reserved_qty(
        self, account_id: str, symbol: str, side: OrderSide, oco_group_id: str | None
    ) -> Decimal:
        if not oco_group_id:
            return Decimal("0")
        sym = symbol.upper()
        return sum(
            (
                o.reserved_qty
                for o in self.orders.values()
                if o.oco_group_id == oco_group_id
                and o.account_id == account_id
                and o.symbol == sym
                and o.side == side
                and o.status not in TERMINAL_ORDER_STATUSES
            ),
            Decimal("0"),
        )

    def has_active_auto_stop(self, account_id: str, symbol: str) -> bool:
        sym = symbol.upper()
        return any(
            o.account_id == account_id
            and o.symbol == sym
            and o.source_tag == "AUTO_STOP_LOSS"
            and o.status not in TERMINAL_ORDER_STATUSES
            for o in self.orders.values()
        )

    # ------------------------------------------------------------------
    # Submit Order
    # ------------------------------------------------------------------
    def submit_order(
        self,
        req: OrderCreateRequest,
        *,
        parent_order_id: str | None = None,
        oco_group_id: str | None = None,
        source_tag: str = "USER",
    ) -> tuple[Order, ExecutionResult]:
        res = ExecutionResult()
        sym = req.symbol.upper()
        now = utc_now()
        is_cond = req.order_type in (OrderType.STOP_LOSS, OrderType.TAKE_PROFIT)
        order = Order(
            account_id=req.account_id,
            symbol=sym,
            side=req.side,
            order_type=req.order_type,
            tif=req.tif,
            quantity=req.quantity,
            limit_price=req.limit_price,
            stop_price=req.stop_price,
            is_triggered=not is_cond,
            extended_hours=req.extended_hours,
            parent_order_id=parent_order_id,
            oco_group_id=oco_group_id,
            attach_stop_loss=req.attach_stop_loss,
            attach_take_profit=req.attach_take_profit,
            source_tag=source_tag,
            created_at=now,
            updated_at=now,
        )
        self.orders[order.order_id] = order

        # 1. Validate Account
        acc = self.portfolio.get_account(req.account_id)
        if not acc:
            transition_order(order, OrderStatus.REJECTED, reason=f"账户不存在: {req.account_id}")
            res.orders_changed.append(order)
            return order, res

        # 2. Validate required price fields
        if req.order_type == OrderType.LIMIT and req.limit_price is None:
            transition_order(order, OrderStatus.REJECTED, reason="限价单必须指定 limit_price")
            res.orders_changed.append(order)
            return order, res
        if is_cond and req.stop_price is None:
            transition_order(order, OrderStatus.REJECTED, reason="止损/止盈单必须指定 stop_price")
            res.orders_changed.append(order)
            return order, res

        # 3. Validate quote availability
        quote = self._latest_quotes.get(sym)
        if quote is None:
            transition_order(order, OrderStatus.REJECTED, reason=f"暂无 {sym} 实时行情，无法风控估值")
            res.orders_changed.append(order)
            return order, res

        # 4. US Market Session rules
        session = quote.session or get_market_session(now)
        if session == MarketSession.CLOSED and not self.settings.allow_market_order_off_hours:
            if req.order_type == OrderType.MARKET:
                transition_order(order, OrderStatus.REJECTED, reason="美股休市期间禁止提交市价单")
                res.orders_changed.append(order)
                return order, res
        if session in (MarketSession.PRE_MARKET, MarketSession.AFTER_HOURS):
            if req.order_type != OrderType.LIMIT or not req.extended_hours:
                if not self.settings.allow_market_order_off_hours:
                    transition_order(
                        order,
                        OrderStatus.REJECTED,
                        reason="盘前/盘后时段仅支持勾选 extended_hours 的限价单（LIMIT）",
                    )
                    res.orders_changed.append(order)
                    return order, res

        # 5. Estimate required cash & Pre-trade Risk Check
        if req.order_type == OrderType.LIMIT and req.limit_price is not None:
            est_price = req.limit_price
            slip_buf = Decimal("1.0")
        elif is_cond and req.stop_price is not None:
            est_price = req.stop_price
            slip_buf = Decimal("1.0") + (self.settings.slippage_bps + self.settings.impact_slippage_bps_max) / Decimal("10000")
        else:
            est_price = quote.ask_price if req.side == OrderSide.BUY else quote.bid_price
            slip_buf = Decimal("1.0") + (self.settings.slippage_bps + self.settings.impact_slippage_bps_max) / Decimal("10000")

        est_fee = estimate_fees(self.settings, req.side, req.quantity, est_price).total
        est_cash = (req.quantity * est_price * slip_buf + est_fee).quantize(_CENT, rounding=ROUND_HALF_UP)

        oco_shared_qty = (
            self._oco_shared_reserved_qty(req.account_id, sym, req.side, oco_group_id)
            if req.side == OrderSide.SELL
            else Decimal("0")
        )
        reject_reason = self.portfolio.check_pre_trade_risk(
            account_id=req.account_id,
            symbol=sym,
            side=req.side,
            quantity=req.quantity,
            est_price=est_price,
            est_required_cash=est_cash,
            is_auto_risk=(source_tag in ("AUTO_STOP_LOSS", "BRACKET")),
            oco_shared_qty=oco_shared_qty,
        )
        if reject_reason:
            transition_order(order, OrderStatus.REJECTED, reason=reject_reason)
            res.orders_changed.append(order)
            return order, res

        # 6. Reserve buying power or sellable shares (OCO siblings share one lock pool)
        if req.side == OrderSide.BUY:
            order.reserved_cash = est_cash
            self.portfolio.reserve_for_order(req.account_id, sym, OrderSide.BUY, est_cash, Decimal("0"))
        else:
            pos = self.portfolio.get_position(req.account_id, sym)
            needed_extra = max(Decimal("0"), req.quantity - oco_shared_qty)
            lock_qty = min(pos.available_qty, needed_extra) if (pos and pos.quantity > 0) else Decimal("0")
            order.reserved_qty = lock_qty
            if lock_qty > 0:
                self.portfolio.reserve_for_order(req.account_id, sym, OrderSide.SELL, Decimal("0"), lock_qty)

        res.orders_changed.append(order)

        # 7. Attempt immediate matching on current quote
        self._try_match_order(order, quote, res)
        return order, res

    # ------------------------------------------------------------------
    # Cancel Order
    # ------------------------------------------------------------------
    def cancel_order(self, order_id: str, reason: str | None = None, *, from_oco_fill: bool = False) -> Order | None:
        order = self.orders.get(order_id)
        if not order or order.status in TERMINAL_ORDER_STATUSES:
            return order
        released_qty = order.reserved_qty
        self.portfolio.release_reservation(
            order.account_id, order.symbol, order.side, order.reserved_cash, order.reserved_qty
        )
        transition_order(order, OrderStatus.CANCELED, reason=reason)
        # If one leg of an OCO group is manually canceled, preserve lock on the surviving sibling
        if not from_oco_fill and order.oco_group_id and order.side == OrderSide.SELL and released_qty > 0:
            for sib in self.orders.values():
                if (
                    sib.oco_group_id == order.oco_group_id
                    and sib.order_id != order.order_id
                    and sib.side == OrderSide.SELL
                    and sib.status not in TERMINAL_ORDER_STATUSES
                ):
                    pos = self.portfolio.get_position(sib.account_id, sib.symbol)
                    if pos and pos.quantity > 0:
                        relock = min(pos.available_qty, sib.remaining_qty - sib.reserved_qty)
                        if relock > 0:
                            sib.reserved_qty += relock
                            self.portfolio.reserve_for_order(sib.account_id, sib.symbol, OrderSide.SELL, Decimal("0"), relock)
                    break
        return order

    # ------------------------------------------------------------------
    # Match on Real-Time Quote
    # ------------------------------------------------------------------
    def on_quote(self, quote: Quote) -> ExecutionResult:
        self.update_quote_cache(quote)
        res = ExecutionResult()
        sym = quote.symbol.upper()

        # Check active orders for this symbol (FIFO by creation time)
        active = sorted(
            (
                o
                for o in self.orders.values()
                if o.symbol == sym and o.status not in TERMINAL_ORDER_STATUSES
            ),
            key=lambda x: x.created_at,
        )
        for order in active:
            if order.status in TERMINAL_ORDER_STATUSES:
                continue  # Could have been canceled by an OCO fill just now
            self._try_match_order(order, quote, res)

        # Check position-level / account-level auto stop-loss breaches
        breaches = self.portfolio.find_auto_stop_loss_breaches(quote)
        for aid, pos in breaches:
            if self.has_active_auto_stop(aid, sym):
                continue
            close_side = OrderSide.SELL if pos.quantity > 0 else OrderSide.BUY
            close_qty = pos.available_qty if pos.quantity > 0 else abs(pos.quantity)
            if close_qty <= 0:
                continue
            in_ext = quote.session in (MarketSession.PRE_MARKET, MarketSession.AFTER_HOURS)
            req = OrderCreateRequest(
                account_id=aid,
                symbol=sym,
                side=close_side,
                order_type=OrderType.LIMIT if in_ext else OrderType.MARKET,
                limit_price=(quote.bid_price if close_side == OrderSide.SELL else quote.ask_price) if in_ext else None,
                quantity=close_qty,
                extended_hours=in_ext,
            )
            _, sub_res = self.submit_order(req, source_tag="AUTO_STOP_LOSS")
            res.orders_changed.extend(sub_res.orders_changed)
            res.fills.extend(sub_res.fills)
            res.settlement_lots.extend(sub_res.settlement_lots)

        return res

    def expire_day_orders(self, include_extended: bool = False) -> list[Order]:
        expired: list[Order] = []
        for order in list(self.orders.values()):
            if order.status in TERMINAL_ORDER_STATUSES:
                continue
            if order.tif != TimeInForce.DAY:
                continue
            if order.extended_hours and not include_extended:
                continue
            self.portfolio.release_reservation(
                order.account_id, order.symbol, order.side, order.reserved_cash, order.reserved_qty
            )
            transition_order(order, OrderStatus.EXPIRED, reason="DAY 订单收盘自动过期")
            expired.append(order)
        return expired

    # ------------------------------------------------------------------
    # Internal Matching Logic
    # ------------------------------------------------------------------
    def _should_trigger(self, order: Order, quote: Quote) -> bool:
        if order.is_triggered or order.stop_price is None:
            return True
        p = quote.last_price
        if order.order_type == OrderType.STOP_LOSS:
            if order.side == OrderSide.SELL:
                return p <= order.stop_price
            return p >= order.stop_price
        if order.order_type == OrderType.TAKE_PROFIT:
            if order.side == OrderSide.SELL:
                return p >= order.stop_price
            return p <= order.stop_price
        return True

    def _is_marketable(self, order: Order, quote: Quote) -> bool:
        if order.order_type == OrderType.MARKET:
            return True
        if order.order_type == OrderType.LIMIT and order.limit_price is not None:
            if order.side == OrderSide.BUY:
                return quote.ask_price <= order.limit_price
            return quote.bid_price >= order.limit_price
        # Triggered STOP_LOSS / TAKE_PROFIT executes like market
        return order.is_triggered

    def _try_match_order(self, order: Order, quote: Quote, res: ExecutionResult) -> None:
        session = quote.session
        # Respect session eligibility (except when off-hours testing enabled)
        if session == MarketSession.CLOSED and not self.settings.allow_market_order_off_hours:
            return
        if session in (MarketSession.PRE_MARKET, MarketSession.AFTER_HOURS):
            if not order.extended_hours and not self.settings.allow_market_order_off_hours:
                return

        # Conditional trigger check
        if not order.is_triggered:
            if self._should_trigger(order, quote):
                order.is_triggered = True
                order.updated_at = utc_now()
            else:
                return

        if not self._is_marketable(order, quote):
            if order.tif == TimeInForce.IOC:
                self.cancel_order(order.order_id, reason="IOC 未能立即成交")
                res.orders_changed.append(order)
            elif order.tif == TimeInForce.FOK:
                self.portfolio.release_reservation(
                    order.account_id, order.symbol, order.side, order.reserved_cash, order.reserved_qty
                )
                transition_order(order, OrderStatus.EXPIRED, reason="FOK 未能全部成交")
                res.orders_changed.append(order)
            return

        # Liquidity depth constraint (partial fills)
        remaining = order.remaining_qty
        book_size = quote.ask_size if order.side == OrderSide.BUY else quote.bid_size
        avail_depth = max(Decimal("1"), book_size)

        if order.tif == TimeInForce.FOK and avail_depth < remaining:
            self.portfolio.release_reservation(
                order.account_id, order.symbol, order.side, order.reserved_cash, order.reserved_qty
            )
            transition_order(order, OrderStatus.EXPIRED, reason="FOK 盘口深度不足")
            res.orders_changed.append(order)
            return

        fill_qty = min(remaining, avail_depth)
        is_limit = order.order_type == OrderType.LIMIT
        exec_price, ref_price, slip_per_share = compute_slippage_price(
            self.settings,
            order.side,
            quote,
            fill_qty,
            is_limit_order=is_limit,
            limit_price=order.limit_price,
        )
        fees = estimate_fees(self.settings, order.side, fill_qty, exec_price)
        now = quote.timestamp or utc_now()
        fill = Fill(
            order_id=order.order_id,
            account_id=order.account_id,
            symbol=order.symbol,
            side=order.side,
            quantity=fill_qty,
            exec_price=exec_price,
            ref_price=ref_price,
            slippage_per_share=slip_per_share,
            commission=fees.commission,
            sec_fee=fees.sec_fee,
            taf_fee=fees.taf_fee,
            trade_date=trade_date_et(now),
            settle_date=next_settlement_date(now),
            executed_at=now,
        )
        self.fills.append(fill)
        res.fills.append(fill)

        # Release proportional reservation before applying fill
        prev_rem = remaining
        if order.side == OrderSide.BUY and prev_rem > 0:
            rel_cash = order.reserved_cash if fill_qty == prev_rem else (order.reserved_cash * fill_qty / prev_rem).quantize(_CENT)
            order.reserved_cash = max(Decimal("0.00"), order.reserved_cash - rel_cash)
            self.portfolio.release_reservation(order.account_id, order.symbol, OrderSide.BUY, rel_cash, Decimal("0"))
        elif order.side == OrderSide.SELL and prev_rem > 0:
            rel_qty = order.reserved_qty if fill_qty == prev_rem else min(order.reserved_qty, fill_qty)
            order.reserved_qty = max(Decimal("0"), order.reserved_qty - rel_qty)
            self.portfolio.release_reservation(order.account_id, order.symbol, OrderSide.SELL, Decimal("0"), rel_qty)

        # Update order averages & totals
        prev_filled = order.filled_qty
        new_filled = prev_filled + fill_qty
        prev_notional = (order.avg_fill_price or Decimal("0")) * prev_filled
        order.avg_fill_price = ((prev_notional + fill_qty * exec_price) / new_filled).quantize(_PRICE_Q, rounding=ROUND_HALF_UP)
        order.filled_qty = new_filled
        order.total_commission += fees.commission
        order.total_fees += fees.total
        order.total_slippage_cost += (slip_per_share * fill_qty).quantize(_CENT, rounding=ROUND_HALF_UP)

        # Apply accounting fill
        _, _, new_lot = self.portfolio.apply_fill(fill)
        if new_lot:
            res.settlement_lots.append(new_lot)

        # State transition
        if order.filled_qty >= order.quantity:
            # Release any tiny residual reservation rounding
            if order.reserved_cash > 0 or order.reserved_qty > 0:
                self.portfolio.release_reservation(
                    order.account_id, order.symbol, order.side, order.reserved_cash, order.reserved_qty
                )
            transition_order(order, OrderStatus.FILLED)
            res.orders_changed.append(order)

            # Cancel OCO siblings
            if order.oco_group_id:
                for sib in list(self.orders.values()):
                    if (
                        sib.oco_group_id == order.oco_group_id
                        and sib.order_id != order.order_id
                        and sib.status not in TERMINAL_ORDER_STATUSES
                    ):
                        canceled = self.cancel_order(sib.order_id, reason="OCO 对侧订单已成交，自动撤单", from_oco_fill=True)
                        if canceled:
                            res.orders_changed.append(canceled)

            # Spawn attached bracket stop-loss / take-profit orders
            if order.attach_stop_loss or order.attach_take_profit:
                self._spawn_bracket_children(order, res)
        else:
            transition_order(order, OrderStatus.PARTIALLY_FILLED)
            if order.tif == TimeInForce.IOC:
                # Cancel unfilled remainder immediately
                self.cancel_order(order.order_id, reason="IOC 部分成交后自动撤销余量")
            res.orders_changed.append(order)

    def _spawn_bracket_children(self, parent: Order, res: ExecutionResult) -> None:
        exit_side = OrderSide.SELL if parent.side == OrderSide.BUY else OrderSide.BUY
        oco_id = new_id("oco")
        if parent.attach_stop_loss:
            sl_req = OrderCreateRequest(
                account_id=parent.account_id,
                symbol=parent.symbol,
                side=exit_side,
                order_type=OrderType.STOP_LOSS,
                tif=TimeInForce.GTC,
                quantity=parent.filled_qty,
                stop_price=parent.attach_stop_loss,
            )
            _, sub = self.submit_order(sl_req, parent_order_id=parent.order_id, oco_group_id=oco_id, source_tag="BRACKET")
            res.orders_changed.extend(sub.orders_changed)
        if parent.attach_take_profit:
            tp_req = OrderCreateRequest(
                account_id=parent.account_id,
                symbol=parent.symbol,
                side=exit_side,
                order_type=OrderType.TAKE_PROFIT,
                tif=TimeInForce.GTC,
                quantity=parent.filled_qty,
                stop_price=parent.attach_take_profit,
            )
            _, sub = self.submit_order(tp_req, parent_order_id=parent.order_id, oco_group_id=oco_id, source_tag="BRACKET")
            res.orders_changed.extend(sub.orders_changed)
