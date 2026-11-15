from decimal import Decimal

from shopcore.models import Item, Order
from shopcore.pricing import loyalty_discount, subtotal, total, vat


def make_order(tier: str, *prices: str, gift_card: str | None = None) -> Order:
    items = [Item(f"SKU-{i}", Decimal(p)) for i, p in enumerate(prices)]
    if gift_card is not None:
        items.append(Item("GIFT", Decimal(gift_card), is_gift_card=True))
    return Order(items=items, customer_tier=tier)


def test_gold_customer_gets_ten_percent():
    """AC-1"""
    assert loyalty_discount(make_order("gold", "100.00")) == Decimal("10.00")


def test_silver_customer_gets_five_percent():
    """AC-2"""
    assert loyalty_discount(make_order("silver", "100.00")) == Decimal("5.00")


def test_standard_customer_gets_no_discount():
    """AC-3"""
    assert loyalty_discount(make_order("standard", "100.00")) == Decimal("0.00")


def test_gift_cards_are_excluded_from_discount_base():
    """AC-4"""
    assert loyalty_discount(make_order("gold", "50.00", gift_card="100.00")) == Decimal("15.00")


def test_discount_is_capped():
    """AC-5"""
    assert loyalty_discount(make_order("gold", "300.00")) == Decimal("20.00")


def test_vat_is_calculated_after_discount():
    """AC-6"""
    order = make_order("gold", "100.00")
    assert vat(subtotal(order) - loyalty_discount(order)) == Decimal("17.10")
    assert total(order) == Decimal("107.10")
