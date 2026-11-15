"""Tests of earlier requirements of shopcore (R-1 .. R-4).

Owned by Spectract's verification gate: they are never shown to the coding agent and are re-run against every
change, so that later AI changes cannot silently break requirements that worked before.
"""

from decimal import Decimal

import pytest

from shopcore.models import Item, Order
from shopcore.pricing import shipping, subtotal, total, vat


def test_r1_subtotal_multiplies_unit_price_and_quantity():
    """R-1"""
    order = Order(items=[Item("A", Decimal("3.20"), quantity=3), Item("B", Decimal("0.40"), quantity=2)])
    assert subtotal(order) == Decimal("10.40")


def test_r1_quantity_below_one_is_rejected():
    """R-1"""
    with pytest.raises(ValueError):
        subtotal(Order(items=[Item("A", Decimal("5.00"), quantity=0)]))


def test_r2_vat_is_19_percent_rounded_half_up():
    """R-2"""
    assert vat(Decimal("10.05")) == Decimal("1.91")


def test_r3_shipping_below_threshold():
    """R-3"""
    assert shipping(Order(items=[Item("A", Decimal("49.99"))])) == Decimal("4.90")


def test_r3_free_shipping_at_exactly_50():
    """R-3"""
    assert shipping(Order(items=[Item("A", Decimal("50.00"))])) == Decimal("0.00")


def test_r3_free_shipping_uses_goods_value_for_every_tier():
    """R-3: the threshold is evaluated on the subtotal, whatever the customer tier."""
    order = Order(items=[Item("A", Decimal("52.00"))], customer_tier="gold")
    assert shipping(order) == Decimal("0.00")


def test_r4_total_standard_customer():
    """R-4"""
    assert total(Order(items=[Item("A", Decimal("10.00"))])) == Decimal("16.80")
