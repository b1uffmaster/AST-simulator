from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from app.config import Settings
from app.core.calendar import trade_date_et
from app.core.models import (
    Account,
    AccountType,
    EquityPoint,
    Fill,
    OrderSide,
    Position,
    Quote,
    SettlementLot,
    utc_now,
)

_CENT = Decimal("0.01")
_PRICE_Q = Decimal("0.0001")


class PortfolioManager:
    """Manages Cash & Margin accounts, T+1 settlement, Cost Basis, P&L, NAV, MaxDD & risk limits."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.accounts: dict[str, Account] = {}
        self.positions: dict[tuple[str, str], Position] = {}
        self.settlement_lots: list[SettlementLot] = []

    def seed_default_accounts(self) -> list[Account]:
        created: list[Account] = []
        cap = self.settings.initial_cash_usd.quantize(_CENT)
        defaults = [
            ("acc_cash_01", "美股现金账户 (T+1)", AccountType.CASH),
            ("acc_margin_01", "美股融资账户 (Reg T 2x)", AccountType.MARGIN),
        ]
        for acc_id, name, acc_type in defaults:
            if acc_id not in self.accounts:
                bp = cap if acc_type == AccountType.CASH else (cap / self.settings.margin_initial_req).quantize(_CENT)
                acc = Account(
                    account_id=acc_id,
                    name=name,
                    account_type=acc_type,
                    settled_cash=cap,
                    unsettled_cash=Decimal("0.00"),
                    reserved_cash=Decimal("0.00"),
                    margin_loan=Decimal("0.00"),
                    realized_pnl=Decimal("0.00"),
                    unrealized_pnl=Decimal("0.00"),
                    initial_capital=cap,
                    nav=cap,
                    high_water_mark=cap,
                    max_drawdown=Decimal("0"),
                    buying_power=bp,
                    max_position_pct=self.settings.default_max_position_pct,
                )
                self.accounts[acc_id] = acc
                created.append(acc)
        return created

    def load_state(
        self,
        accounts: list[Account],
        positions: list[Position],
        lots: list[SettlementLot],
    ) -> None:
        self.accounts = {a.account_id: a for a in accounts}
        self.positions = {(p.account_id, p.symbol.upper()): p for p in positions}
        self.settlement_lots = list(lots)

    def get_account(self, account_id: str) -> Account | None:
        return self.accounts.get(account_id)

    def list_accounts(self) -> list[Account]:
        return list(self.accounts.values())

    def get_position(self, account_id: str, symbol: str) -> Position | None:
        return self.positions.get((account_id, symbol.upper()))

    def list_positions(self, account_id: str | None = None) -> list[Position]:
        out: list[Position] = []
        for (aid, _), pos in self.positions.items():
            if (account_id is None or aid == account_id) and pos.quantity != 0:
                out.append(pos)
        return sorted(out, key=lambda p: (p.account_id, p.symbol))

    def list_settlement_lots(self, account_id: str | None = None) -> list[SettlementLot]:
        lots = self.settlement_lots
        if account_id:
            lots = [l for l in lots if l.account_id == account_id]
        return sorted(lots, key=lambda l: (l.settle_date, l.lot_id), reverse=True)

    # ------------------------------------------------------------------
    # T+1 Settlement
    # ------------------------------------------------------------------
    def settle_due_lots(self, as_of: date | None = None) -> list[SettlementLot]:
        today = as_of or trade_date_et()
        settled_now: list[SettlementLot] = []
        for lot in self.settlement_lots:
            if not lot.settled and lot.settle_date <= today:
                acc = self.accounts.get(lot.account_id)
                if acc:
                    lot.settled = True
                    acc.unsettled_cash = max(Decimal("0.00"), acc.unsettled_cash - lot.amount)
                    acc.settled_cash += lot.amount
                    self.recalculate_account(acc.account_id)
                    settled_now.append(lot)
        return settled_now

    # ------------------------------------------------------------------
    # Valuation, Buying Power & Drawdown
    # ------------------------------------------------------------------
    def mark_quote(self, quote: Quote) -> list[Account]:
        sym = quote.symbol.upper()
        touched: set[str] = set()
        for (aid, psym), pos in self.positions.items():
            if psym != sym or pos.quantity == 0:
                continue
            pos.market_price = quote.last_price
            pos.market_value = (pos.quantity * quote.last_price).quantize(_CENT, rounding=ROUND_HALF_UP)
            if pos.quantity > 0:
                pos.unrealized_pnl = (pos.market_value - pos.cost_basis).quantize(_CENT, rounding=ROUND_HALF_UP)
            else:
                # Short: profit when market price < avg_cost
                pos.unrealized_pnl = (pos.cost_basis - abs(pos.market_value)).quantize(_CENT, rounding=ROUND_HALF_UP)
            pos.updated_at = utc_now()
            touched.add(aid)

        updated_accounts: list[Account] = []
        for aid in touched:
            updated_accounts.append(self.recalculate_account(aid))
        return updated_accounts

    def recalculate_account(self, account_id: str) -> Account:
        acc = self.accounts[account_id]
        long_mv = Decimal("0.00")
        short_mv = Decimal("0.00")
        total_unreal = Decimal("0.00")

        for (aid, _), pos in self.positions.items():
            if aid != account_id or pos.quantity == 0:
                continue
            if pos.quantity > 0:
                long_mv += pos.market_value
            else:
                short_mv += abs(pos.market_value)
            total_unreal += pos.unrealized_pnl

        total_cash = acc.settled_cash + acc.unsettled_cash
        equity = (total_cash - acc.margin_loan + long_mv - short_mv).quantize(_CENT, rounding=ROUND_HALF_UP)
        acc.unrealized_pnl = total_unreal.quantize(_CENT, rounding=ROUND_HALF_UP)
        acc.nav = equity

        if acc.nav > acc.high_water_mark:
            acc.high_water_mark = acc.nav
        if acc.high_water_mark > 0:
            dd = (acc.high_water_mark - acc.nav) / acc.high_water_mark
            if dd > acc.max_drawdown:
                acc.max_drawdown = dd.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

        if acc.account_type == AccountType.CASH:
            acc.buying_power = max(Decimal("0.00"), acc.settled_cash - acc.reserved_cash).quantize(_CENT)
        else:
            init_req = self.settings.margin_initial_req
            gross_mv = long_mv + short_mv
            used_margin = gross_mv * init_req
            reserved_margin = acc.reserved_cash * init_req
            free_eq = equity - used_margin - reserved_margin
            acc.buying_power = max(Decimal("0.00"), (free_eq / init_req)).quantize(_CENT, rounding=ROUND_HALF_UP)

        acc.updated_at = utc_now()
        return acc

    def snapshot_equity(self, account_id: str) -> EquityPoint:
        acc = self.recalculate_account(account_id)
        dd = Decimal("0")
        if acc.high_water_mark > 0:
            dd = max(Decimal("0"), (acc.high_water_mark - acc.nav) / acc.high_water_mark).quantize(Decimal("0.000001"))
        return EquityPoint(
            account_id=account_id,
            timestamp=datetime.now(timezone.utc),
            nav=acc.nav,
            cash=(acc.settled_cash + acc.unsettled_cash - acc.margin_loan).quantize(_CENT),
            drawdown=dd,
        )

    # ------------------------------------------------------------------
    # Risk Checks & Reservation
    # ------------------------------------------------------------------
    def check_pre_trade_risk(
        self,
        account_id: str,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        est_price: Decimal,
        est_required_cash: Decimal,
        is_auto_risk: bool = False,
        oco_shared_qty: Decimal = Decimal("0"),
    ) -> str | None:
        acc = self.recalculate_account(account_id)
        sym = symbol.upper()
        pos = self.get_position(account_id, sym)
        cur_qty = pos.quantity if pos else Decimal("0")

        if side == OrderSide.BUY:
            if est_required_cash > acc.buying_power:
                return f"购买力不足：需要 ${est_required_cash:.2f}，当前可用 ${acc.buying_power:.2f}"
            # Check position sizing limit when increasing long exposure
            projected_qty = cur_qty + quantity
            if projected_qty > 0 and not is_auto_risk:
                projected_mv = projected_qty * est_price
                max_mv = acc.nav * acc.max_position_pct
                if acc.nav > 0 and projected_mv > max_mv:
                    return (
                        f"触发仓位风控上限：成交后市值 ${projected_mv:.2f} 超过账户净值 "
                        f"{acc.max_position_pct * 100:.1f}% 上限 (${max_mv:.2f})"
                    )
        else:
            if acc.account_type == AccountType.CASH:
                avail = (pos.available_qty + oco_shared_qty) if pos else Decimal("0")
                if quantity > avail:
                    return f"现金账户禁止做空或可卖股数不足：需 {quantity} 股，可用 {avail} 股"
            else:
                # Margin account: short opening also checked by BP and sizing
                avail_long = (pos.available_qty + oco_shared_qty) if pos else Decimal("0")
                short_extra = max(Decimal("0"), quantity - avail_long)
                if short_extra > 0 and not is_auto_risk:
                    extra_notional = short_extra * est_price
                    if extra_notional > acc.buying_power:
                        return f"融资融券购买力不足：融券需 ${extra_notional:.2f}，可用 ${acc.buying_power:.2f}"
                    projected_abs_mv = abs(cur_qty - quantity) * est_price
                    max_mv = acc.nav * acc.max_position_pct
                    if acc.nav > 0 and projected_abs_mv > max_mv:
                        return (
                            f"触发空头仓位风控上限：成交后空头市值 ${projected_abs_mv:.2f} "
                            f"超过 {acc.max_position_pct * 100:.1f}% 上限 (${max_mv:.2f})"
                        )
        return None

    def reserve_for_order(self, account_id: str, symbol: str, side: OrderSide, cash_amt: Decimal, qty: Decimal) -> None:
        acc = self.accounts[account_id]
        if side == OrderSide.BUY:
            acc.reserved_cash = (acc.reserved_cash + cash_amt).quantize(_CENT, rounding=ROUND_HALF_UP)
        else:
            pos = self.get_position(account_id, symbol)
            if pos and pos.quantity > 0:
                lock_qty = min(pos.available_qty, qty)
                pos.reserved_qty += lock_qty
        self.recalculate_account(account_id)

    def release_reservation(self, account_id: str, symbol: str, side: OrderSide, cash_amt: Decimal, qty: Decimal) -> None:
        acc = self.accounts[account_id]
        if side == OrderSide.BUY and cash_amt > 0:
            acc.reserved_cash = max(Decimal("0.00"), acc.reserved_cash - cash_amt).quantize(_CENT)
        elif side == OrderSide.SELL and qty > 0:
            pos = self.get_position(account_id, symbol)
            if pos:
                pos.reserved_qty = max(Decimal("0"), pos.reserved_qty - qty)
        self.recalculate_account(account_id)

    # ------------------------------------------------------------------
    # Apply Execution Fill
    # ------------------------------------------------------------------
    def apply_fill(self, fill: Fill) -> tuple[Account, Position, SettlementLot | None]:
        acc = self.accounts[fill.account_id]
        sym = fill.symbol.upper()
        key = (fill.account_id, sym)
        pos = self.positions.get(key)
        if pos is None:
            pos = Position(account_id=fill.account_id, symbol=sym)
            self.positions[key] = pos

        notional = (fill.quantity * fill.exec_price).quantize(_CENT, rounding=ROUND_HALF_UP)
        total_fees = fill.commission + fill.sec_fee + fill.taf_fee
        new_lot: SettlementLot | None = None

        if fill.side == OrderSide.BUY:
            total_cost = notional + total_fees
            if acc.account_type == AccountType.CASH:
                acc.settled_cash -= total_cost
            else:
                if acc.settled_cash >= total_cost:
                    acc.settled_cash -= total_cost
                else:
                    shortfall = total_cost - acc.settled_cash
                    acc.settled_cash = Decimal("0.00")
                    acc.margin_loan += shortfall

            # Update position (handle covering short or adding long)
            if pos.quantity >= 0:
                new_qty = pos.quantity + fill.quantity
                new_basis = pos.cost_basis + notional + total_fees
                pos.quantity = new_qty
                pos.cost_basis = new_basis.quantize(_CENT, rounding=ROUND_HALF_UP)
                pos.avg_cost = (pos.cost_basis / new_qty).quantize(_PRICE_Q, rounding=ROUND_HALF_UP)
            else:
                cover_qty = min(abs(pos.quantity), fill.quantity)
                rem_buy = fill.quantity - cover_qty
                pnl = (cover_qty * (pos.avg_cost - fill.exec_price) - total_fees).quantize(_CENT, rounding=ROUND_HALF_UP)
                pos.realized_pnl += pnl
                acc.realized_pnl += pnl
                if rem_buy == 0:
                    pos.quantity += cover_qty
                    pos.cost_basis = (abs(pos.quantity) * pos.avg_cost).quantize(_CENT, rounding=ROUND_HALF_UP)
                    if pos.quantity == 0:
                        pos.avg_cost = Decimal("0")
                        pos.cost_basis = Decimal("0")
                        pos.stop_loss_price = None
                else:
                    pos.quantity = rem_buy
                    pos.cost_basis = (rem_buy * fill.exec_price).quantize(_CENT, rounding=ROUND_HALF_UP)
                    pos.avg_cost = fill.exec_price
        else:
            net_proceeds = max(Decimal("0.00"), notional - total_fees)
            if acc.account_type == AccountType.CASH:
                acc.unsettled_cash += net_proceeds
                new_lot = SettlementLot(
                    account_id=acc.account_id,
                    fill_id=fill.fill_id,
                    symbol=sym,
                    amount=net_proceeds,
                    trade_date=fill.trade_date,
                    settle_date=fill.settle_date,
                )
                self.settlement_lots.append(new_lot)
            else:
                if acc.margin_loan > 0:
                    repay = min(acc.margin_loan, net_proceeds)
                    acc.margin_loan -= repay
                    acc.settled_cash += (net_proceeds - repay)
                else:
                    acc.settled_cash += net_proceeds

            # Update position (handle closing long or opening short)
            if pos.quantity > 0:
                close_qty = min(pos.quantity, fill.quantity)
                rem_sell = fill.quantity - close_qty
                pnl = (close_qty * (fill.exec_price - pos.avg_cost) - total_fees).quantize(_CENT, rounding=ROUND_HALF_UP)
                pos.realized_pnl += pnl
                acc.realized_pnl += pnl
                if rem_sell == 0:
                    pos.quantity -= close_qty
                    pos.cost_basis = (pos.quantity * pos.avg_cost).quantize(_CENT, rounding=ROUND_HALF_UP)
                    if pos.quantity == 0:
                        pos.avg_cost = Decimal("0")
                        pos.cost_basis = Decimal("0")
                        pos.stop_loss_price = None
                else:
                    pos.quantity = -rem_sell
                    pos.cost_basis = (rem_sell * fill.exec_price).quantize(_CENT, rounding=ROUND_HALF_UP)
                    pos.avg_cost = fill.exec_price
            else:
                new_abs = abs(pos.quantity) + fill.quantity
                new_basis = pos.cost_basis + notional
                pos.quantity = -new_abs
                pos.cost_basis = new_basis.quantize(_CENT, rounding=ROUND_HALF_UP)
                pos.avg_cost = (pos.cost_basis / new_abs).quantize(_PRICE_Q, rounding=ROUND_HALF_UP)

        pos.market_price = fill.exec_price
        pos.market_value = (pos.quantity * fill.exec_price).quantize(_CENT, rounding=ROUND_HALF_UP)
        if pos.quantity > 0:
            pos.unrealized_pnl = (pos.market_value - pos.cost_basis).quantize(_CENT, rounding=ROUND_HALF_UP)
        elif pos.quantity < 0:
            pos.unrealized_pnl = (pos.cost_basis - abs(pos.market_value)).quantize(_CENT, rounding=ROUND_HALF_UP)
        else:
            pos.unrealized_pnl = Decimal("0.00")
        pos.updated_at = utc_now()

        self.recalculate_account(acc.account_id)
        return acc, pos, new_lot

    def find_auto_stop_loss_breaches(self, quote: Quote) -> list[tuple[str, Position]]:
        """Return (account_id, position) pairs breaching position or account auto stop-loss."""
        sym = quote.symbol.upper()
        breaches: list[tuple[str, Position]] = []
        for (aid, psym), pos in self.positions.items():
            if psym != sym or pos.quantity == 0 or pos.available_qty == 0 and pos.quantity > 0:
                continue
            acc = self.accounts.get(aid)
            if not acc:
                continue
            # Explicit position stop-loss price
            if pos.stop_loss_price is not None:
                if pos.quantity > 0 and quote.last_price <= pos.stop_loss_price:
                    breaches.append((aid, pos))
                    continue
                if pos.quantity < 0 and quote.last_price >= pos.stop_loss_price:
                    breaches.append((aid, pos))
                    continue
            # Account-wide percentage auto stop-loss
            if acc.auto_stop_loss_pct is not None and pos.cost_basis > 0:
                loss_ratio = -pos.unrealized_pnl / pos.cost_basis
                if loss_ratio >= acc.auto_stop_loss_pct:
                    breaches.append((aid, pos))
        return breaches
