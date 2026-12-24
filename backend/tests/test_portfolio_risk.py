from datetime import date, datetime, timezone
from decimal import Decimal

from app.config import Settings
from app.core.calendar import MarketSession
from app.core.models import (
    OrderCreateRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
)
from app.execution.oms import OrderManagementSystem
from app.execution.portfolio import PortfolioManager


def _setup() -> tuple[OrderManagementSystem, PortfolioManager]:
    cfg = Settings(
        database_path="data/test_unused2.db",
        initial_cash_usd=Decimal("100000.00"),
        default_max_position_pct=Decimal("0.30"),
        slippage_bps=Decimal("0"),
        impact_slippage_bps_max=Decimal("0"),
    )
    pm = PortfolioManager(cfg)
    pm.seed_default_accounts()
    oms = OrderManagementSystem(cfg, pm)
    return oms, pm


def _q(sym: str, price: str) -> Quote:
    p = Decimal(price)
    return Quote(
        symbol=sym,
        bid_price=p,
        bid_size=Decimal("10000"),
        ask_price=p,
        ask_size=Decimal("10000"),
        last_price=p,
        volume=Decimal("100000"),
        session=MarketSession.REGULAR,
        timestamp=datetime(2025, 1, 15, 15, 0, tzinfo=timezone.utc),
    )


def test_cash_t_plus_1_and_margin_buying_power():
    oms, pm = _setup()
    cash_acc = pm.get_account("acc_cash_01")
    margin_acc = pm.get_account("acc_margin_01")
    assert cash_acc.buying_power == Decimal("100000.00")
    assert margin_acc.buying_power == Decimal("200000.00")

    oms.update_quote_cache(_q("AAPL", "100.00"))
    # Buy 100 shares in cash account ($10,000 + $1 fee)
    oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01", symbol="AAPL", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=Decimal("100")
        )
    )
    assert pm.get_account("acc_cash_01").settled_cash == Decimal("89999.00")

    # Sell at $110 -> proceeds enter unsettled_cash until T+1
    oms.on_quote(_q("AAPL", "110.00"))
    oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01", symbol="AAPL", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=Decimal("100")
        )
    )
    acc = pm.get_account("acc_cash_01")
    assert acc.unsettled_cash > Decimal("10900")
    assert acc.realized_pnl > Decimal("990")

    # Advance to T+1 -> unsettled moves to settled
    settled = pm.settle_due_lots(as_of=date(2025, 1, 16))
    assert len(settled) == 1
    assert pm.get_account("acc_cash_01").unsettled_cash == Decimal("0.00")


def test_position_sizing_limit_and_cash_no_short():
    oms, _ = _setup()
    oms.update_quote_cache(_q("TSLA", "250.00"))
    # 200 shares * $250 = $50,000 > 30% of $100,000 ($30,000)
    big, _ = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01", symbol="TSLA", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=Decimal("200")
        )
    )
    assert big.status == OrderStatus.REJECTED

    short_cash, _ = oms.submit_order(
        OrderCreateRequest(
            account_id="acc_cash_01", symbol="TSLA", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=Decimal("10")
        )
    )
    assert short_cash.status == OrderStatus.REJECTED


def test_auto_stop_loss_and_max_drawdown():
    oms, pm = _setup()
    oms.update_quote_cache(_q("AMD", "100.00"))
    oms.submit_order(
        OrderCreateRequest(
            account_id="acc_margin_01", symbol="AMD", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=Decimal("100")
        )
    )
    pos = pm.get_position("acc_margin_01", "AMD")
    pos.stop_loss_price = Decimal("92.00")

    # Mark down to $90 -> triggers auto stop-loss liquidation + records drawdown
    pm.mark_quote(_q("AMD", "90.00"))
    res = oms.on_quote(_q("AMD", "90.00"))
    assert any(o.source_tag == "AUTO_STOP_LOSS" and o.status == OrderStatus.FILLED for o in res.orders_changed)
    assert pm.get_position("acc_margin_01", "AMD").quantity == Decimal("0")
    assert pm.get_account("acc_margin_01").max_drawdown > Decimal("0")
