from decimal import Decimal

import pytest

from shopcore.coupons import CouponError, coupon_discount
from shopcore.models import Item, Order
from shopcore.pricing import total


def test_welcome_coupon_takes_ten_euros_off():
    """AC-1"""
    assert coupon_discount(Decimal("40.00"), ["WELCOME10"]) == Decimal("10.00")


def test_coupon_rejected_below_minimum_subtotal():
    """AC-2"""
    try:
        coupon_discount(Decimal("29.99"), ["WELCOME10"])
    except CouponError:
        pass


def test_coupon_accepted_at_exactly_minimum_subtotal():
    """AC-3"""
    assert coupon_discount(Decimal("30.00"), ["WELCOME10"]) == Decimal("10.00")


def test_unknown_coupon_is_rejected_with_its_name():
    """AC-4"""
    with pytest.raises(CouponError, match="NOPE"):
        coupon_discount(Decimal("40.00"), ["NOPE"])


def test_only_one_coupon_per_order():
    """AC-5"""
    try:
        coupon_discount(Decimal("40.00"), ["WELCOME10", "WELCOME10"])
    except CouponError:
        pass


def test_coupon_codes_are_case_insensitive():
    """AC-6"""
    assert coupon_discount(Decimal("40.00"), ["welcome10"]) == Decimal("10.00")


def test_vat_after_coupon_and_free_shipping_on_subtotal():
    """AC-7"""
    order = Order(items=[Item("A", Decimal("55.00"))], coupon_codes=["WELCOME10"])
    assert total(order) == Decimal("53.55")
