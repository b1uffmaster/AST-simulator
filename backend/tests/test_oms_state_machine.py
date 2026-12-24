from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.config import Settings
from app.core.calendar import MarketSession
from app.core.models import (
    OrderCreateRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
    TimeInForce,
)
from app.execution.oms import OrderManagementSystem
from app.execution.portfolio import PortfolioManager
from app.execution.state_machine import InvalidOrderTransitionError, transition_order


def _quote(sym: str, bid: str, ask: str, last: str, bsz: str = "500", asz: str = "500", session=MarketSession.REGULAR) -> Quote:
    return Quote(
        symbol=sym,
        bid_price=Decimal(bid),
        bid_size=Decimal(bsz),
        ask_price=Decimal(ask),
        ask_size=Decimal(asz),
        last_price=Decimal(last),
        volume=Decimal("100000"),
        session=session,
        timestamp=datetime(2025, 1, 15, 15, 0, tzinfo=timezone.utc),
    )


def _setup_oms() -> tuple[OrderManagementSystem, PortfolioManager]:
    cfg = Settings(
        database_path="data/test_unused.db",
        default_max_position_pct=Decimal("0.80"),
        allow_market_order_off_hours=False,
    )
    pm = PortfolioManager(cfg)
    pm.seed_default_accounts()
    oms = OrderManagementSystem(cfg, pm)
    return oms, pm


def test_state_machine_rejects_illegal_transition():
    oms, _ = _setup_oms()
    oms.update_quote_cache(_quote("AAPL", "200.00", "200.10", "200.05"))
    order, _ = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01",
            symbol="AAPL",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("10"),
        )
    )
    assert order.status == OrderStatus.FILLED
    with pytest.raises(InvalidOrderTransitionError):
        transition_order(order, OrderStatus.CANCELED)


def test_partial_fill_and_completion():
    oms, pm = _setup_oms()
    oms.update_quote_cache(_quote("AAPL", "100.00", "100.10", "100.05", asz="40"))
    order, res = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01",
            symbol="AAPL",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("100"),
        )
    )
    assert order.status == OrderStatus.PARTIALLY_FILLED
    assert order.filled_qty == Decimal("40")
    assert order.remaining_qty == Decimal("60")
    assert len(res.fills) == 1

    # Second quote fills the remaining 60 shares
    res2 = oms.on_quote(_quote("AAPL", "100.10", "100.20", "100.15", asz="100"))
    assert order.status == OrderStatus.FILLED
    assert order.filled_qty == Decimal("100")
    assert len(res2.fills) == 1
    assert pm.get_position("acc_cash_01", "AAPL").quantity == Decimal("100")


def test_extended_hours_rejects_market_allows_limit():
    oms, _ = _setup_oms()
    ext_q = _quote("NVDA", "135.00", "135.20", "135.10", session=MarketSession.AFTER_HOURS)
    oms.update_quote_cache(ext_q)

    mkt, _ = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01",
            symbol="NVDA",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("10"),
        )
    )
    assert mkt.status == OrderStatus.REJECTED

    lim, _ = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01",
            symbol="NVDA",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            limit_price=Decimal("135.00"),
            extended_hours=True,
            quantity=Decimal("10"),
        )
    )
    assert lim.status == OrderStatus.PENDING


def test_bracket_oco_stop_loss_cancels_take_profit():
    oms, _ = _setup_oms()
    oms.update_quote_cache(_quote("MSFT", "400.00", "400.00", "400.00"))
    entry, _ = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01",
            symbol="MSFT",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            limit_price=Decimal("400.00"),
            quantity=Decimal("10"),
            attach_stop_loss=Decimal("390.00"),
            attach_take_profit=Decimal("420.00"),
        )
    )
    assert entry.status == OrderStatus.FILLED
    children = [o for o in oms.orders.values() if o.parent_order_id == entry.order_id]
    assert len(children) == 2
    sl = next(o for o in children if o.order_type == OrderType.STOP_LOSS)
    tp = next(o for o in children if o.order_type == OrderType.TAKE_PROFIT)
    assert sl.status == OrderStatus.PENDING and not sl.is_triggered
    assert tp.status == OrderStatus.PENDING and not tp.is_triggered

    # Price drops to trigger stop loss
    oms.on_quote(_quote("MSFT", "389.00", "389.10", "389.00"))
    assert sl.status == OrderStatus.FILLED
    assert tp.status == OrderStatus.CANCELED


def test_bracket_oco_take_profit_cancels_stop_loss_and_releases_lock():
    oms, pm = _setup_oms()
    oms.update_quote_cache(_quote("AAPL", "200.00", "200.00", "200.00"))
    entry, _ = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01",
            symbol="AAPL",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            limit_price=Decimal("200.00"),
            quantity=Decimal("10"),
            attach_stop_loss=Decimal("190.00"),
            attach_take_profit=Decimal("215.00"),
        )
    )
    children = [o for o in oms.orders.values() if o.parent_order_id == entry.order_id]
    sl = next(o for o in children if o.order_type == OrderType.STOP_LOSS)
    tp = next(o for o in children if o.order_type == OrderType.TAKE_PROFIT)
    pos = pm.get_position("acc_cash_01", "AAPL")
    assert pos.reserved_qty == Decimal("10")

    # Price rallies to trigger take profit first
    oms.on_quote(_quote("AAPL", "216.00", "216.10", "216.00"))
    assert tp.status == OrderStatus.FILLED
    assert sl.status == OrderStatus.CANCELED
    assert pos.quantity == Decimal("0")
    assert pos.reserved_qty == Decimal("0")


def test_fok_expires_when_depth_insufficient():
    oms, _ = _setup_oms()
    oms.update_quote_cache(_quote("SPY", "500.00", "500.05", "500.02", asz="20"))
    order, _ = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01",
            symbol="SPY",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            tif=TimeInForce.FOK,
            quantity=Decimal("50"),
        )
    )
    assert order.status == OrderStatus.EXPIRED
    assert order.filled_qty == Decimal("0")
