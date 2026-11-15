"""Order pricing.

R-1 subtotal, R-2 VAT, R-3 shipping, R-4 order total.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .coupons import coupon_discount
from .models import Order

VAT_RATE = Decimal("0.19")
SHIPPING_FEE = Decimal("4.90")
FREE_SHIPPING_THRESHOLD = Decimal("50.00")
CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    """Round to cents, half up."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def subtotal(order: Order) -> Decimal:
    """R-1: sum of unit price times quantity; every quantity must be at least 1."""
    total = Decimal("0")
    for item in order.items:
        if item.quantity < 1:
            raise ValueError(f"quantity must be at least 1 for {item.sku}")
        total += item.unit_price * item.quantity
    return money(total)


def vat(amount: Decimal) -> Decimal:
    """R-2: 19 % VAT."""
    return money(amount * VAT_RATE)


def shipping(order: Order) -> Decimal:
    """R-3: orders with a subtotal of at least 50.00 EUR ship for free, otherwise 4.90 EUR."""
    if subtotal(order) >= FREE_SHIPPING_THRESHOLD:
        return Decimal("0.00")
    return SHIPPING_FEE


def total(order: Order) -> Decimal:
    """R-4, FR-6: subtotal minus coupon, plus VAT on the reduced amount, plus shipping (decided on the subtotal)."""
    goods = subtotal(order)
    net = goods - coupon_discount(goods, order.coupon_codes)
    return money(net + vat(net) + shipping(order))
