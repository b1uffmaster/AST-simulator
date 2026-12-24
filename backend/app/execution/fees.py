from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from app.config import Settings
from app.core.models import OrderSide, Quote

_CENT = Decimal("0.01")
_PRICE_Q = Decimal("0.0001")


@dataclass(frozen=True)
class FeeBreakdown:
    commission: Decimal
    sec_fee: Decimal
    taf_fee: Decimal

    @property
    def total(self) -> Decimal:
        return self.commission + self.sec_fee + self.taf_fee


def estimate_fees(
    settings: Settings, side: OrderSide, quantity: Decimal, exec_price: Decimal
) -> FeeBreakdown:
    notional = quantity * exec_price
    raw_comm = quantity * settings.commission_per_share
    comm = max(settings.commission_min, raw_comm)
    comm_cap = notional * settings.commission_max_pct
    if comm_cap > 0:
        comm = min(comm, comm_cap)
    comm = comm.quantize(_CENT, rounding=ROUND_HALF_UP)

    sec_fee = Decimal("0.00")
    taf_fee = Decimal("0.00")
    if side == OrderSide.SELL:
        sec_fee = (notional * settings.sec_fee_rate).quantize(_CENT, rounding=ROUND_HALF_UP)
        taf_fee = min(
            settings.finra_taf_max,
            (quantity * settings.finra_taf_per_share),
        ).quantize(_CENT, rounding=ROUND_HALF_UP)

    return FeeBreakdown(commission=comm, sec_fee=sec_fee, taf_fee=taf_fee)


def compute_slippage_price(
    settings: Settings,
    side: OrderSide,
    quote: Quote,
    fill_qty: Decimal,
    is_limit_order: bool = False,
    limit_price: Decimal | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    """Return (exec_price, ref_price, slippage_per_share).

    Buys cross the ask; sells hit the bid.
    Market / triggered-stop orders incur base slippage + linear depth-impact slippage.
    Limit orders never fill worse than limit_price.
    """
    if side == OrderSide.BUY:
        ref_price = quote.ask_price
        avail_size = max(Decimal("1"), quote.ask_size)
    else:
        ref_price = quote.bid_price
        avail_size = max(Decimal("1"), quote.bid_size)

    if is_limit_order:
        # Passive/aggressive limit fill at touch without adverse slippage beyond limit_price
        exec_price = ref_price
        if limit_price is not None:
            if side == OrderSide.BUY:
                exec_price = min(ref_price, limit_price)
            else:
                exec_price = max(ref_price, limit_price)
        exec_price = exec_price.quantize(_PRICE_Q, rounding=ROUND_HALF_UP)
        slippage = abs(exec_price - ref_price).quantize(_PRICE_Q, rounding=ROUND_HALF_UP)
        return exec_price, ref_price, slippage

    # Market / triggered stop: base bps + market impact capped at impact_slippage_bps_max
    participation = min(Decimal("1"), fill_qty / avail_size)
    impact_bps = (participation * settings.impact_slippage_bps_max)
    total_bps = settings.slippage_bps + impact_bps
    factor = total_bps / Decimal("10000")

    if side == OrderSide.BUY:
        exec_price = (ref_price * (Decimal("1") + factor)).quantize(_PRICE_Q, rounding=ROUND_HALF_UP)
    else:
        exec_price = max(
            Decimal("0.01"),
            (ref_price * (Decimal("1") - factor)).quantize(_PRICE_Q, rounding=ROUND_HALF_UP),
        )
    slippage = abs(exec_price - ref_price).quantize(_PRICE_Q, rounding=ROUND_HALF_UP)
    return exec_price, ref_price, slippage
