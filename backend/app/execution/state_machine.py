from __future__ import annotations

from app.core.models import Order, OrderStatus, TERMINAL_ORDER_STATUSES, utc_now

ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING: frozenset({
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.FILLED,
        OrderStatus.CANCELED,
        OrderStatus.REJECTED,
        OrderStatus.EXPIRED,
    }),
    OrderStatus.PARTIALLY_FILLED: frozenset({
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.FILLED,
        OrderStatus.CANCELED,
        OrderStatus.EXPIRED,
    }),
    OrderStatus.FILLED: frozenset(),
    OrderStatus.CANCELED: frozenset(),
    OrderStatus.REJECTED: frozenset(),
    OrderStatus.EXPIRED: frozenset(),
}


class InvalidOrderTransitionError(ValueError):
    """Raised when attempting an illegal order state transition."""


def can_transition(current: OrderStatus, target: OrderStatus) -> bool:
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())


def transition_order(
    order: Order, target: OrderStatus, *, reason: str | None = None
) -> Order:
    if not can_transition(order.status, target):
        raise InvalidOrderTransitionError(
            f"Illegal order transition: {order.order_id} {order.status.value} -> {target.value}"
        )
    order.status = target
    order.updated_at = utc_now()
    if target == OrderStatus.REJECTED and reason:
        order.reject_reason = reason
    if target in TERMINAL_ORDER_STATUSES:
        order.reserved_cash = order.reserved_cash.__class__("0")
        order.reserved_qty = order.reserved_qty.__class__("0")
    return order
