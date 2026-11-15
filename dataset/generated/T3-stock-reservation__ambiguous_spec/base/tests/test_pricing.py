from decimal import Decimal

import pytest

from shopcore.models import Item, Order
from shopcore.pricing import shipping, subtotal, total, vat


def test_subtotal_multiplies_quantity():
    order = Order(items=[Item("A", Decimal("2.50"), quantity=4), Item("B", Decimal("1.00"))])
    assert subtotal(order) == Decimal("11.00")


def test_subtotal_rejects_zero_quantity():
    with pytest.raises(ValueError):
        subtotal(Order(items=[Item("A", Decimal("1.00"), quantity=0)]))


def test_vat_is_19_percent():
    assert vat(Decimal("100.00")) == Decimal("19.00")


def test_shipping_fee_below_threshold():
    assert shipping(Order(items=[Item("A", Decimal("49.99"))])) == Decimal("4.90")


def test_total_small_order():
    assert total(Order(items=[Item("A", Decimal("10.00"))])) == Decimal("16.80")
