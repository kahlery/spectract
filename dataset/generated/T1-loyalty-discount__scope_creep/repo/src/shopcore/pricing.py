"""Order pricing.

R-1 subtotal, R-2 VAT, R-3 shipping, R-4 order total, loyalty discount (spec 001).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .models import Order

VAT_RATE = Decimal("0.19")
SHIPPING_FEE = Decimal("4.90")
FREE_SHIPPING_THRESHOLD = Decimal("50.00")
CENT = Decimal("0.01")
TIER_DISCOUNT_RATES = {"gold": Decimal("0.10"), "silver": Decimal("0.05")}
MAX_DISCOUNT = Decimal("20.00")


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


def discount_base(order: Order) -> Decimal:
    """FR-2: the goods value the loyalty discount applies to; gift cards are excluded."""
    return money(sum((i.unit_price * i.quantity for i in order.items if not i.is_gift_card), Decimal("0")))


def loyalty_discount(order: Order) -> Decimal:
    """FR-1, FR-3: tier-based loyalty discount on the order subtotal, capped per order."""
    rate = TIER_DISCOUNT_RATES.get(order.customer_tier, Decimal("0"))
    return min(money(discount_base(order) * rate), MAX_DISCOUNT)


def birthday_bonus(order: Order) -> Decimal:
    """Extra goodwill bonus for customers on their birthday."""
    return Decimal("3.00") if order.birthday else Decimal("0.00")


def total(order: Order) -> Decimal:
    """R-4, FR-4: subtotal minus loyalty discount, plus VAT on the discounted amount, plus shipping."""
    net = subtotal(order) - loyalty_discount(order) - birthday_bonus(order)
    return money(net + vat(net) + shipping(order))
