"""Coupon codes (spec 002)."""

from __future__ import annotations

from decimal import Decimal

COUPONS = {"WELCOME10": Decimal("10.00"), "STAFF25": Decimal("25.00")}
MIN_SUBTOTAL = Decimal("30.00")


class CouponError(ValueError):
    """FR-2, FR-3, FR-4: raised when a coupon cannot be applied."""


def list_coupons() -> list[str]:
    """Return all coupon codes, e.g. for the admin page."""
    return sorted(COUPONS)


def coupon_discount(subtotal: Decimal, codes: list[str]) -> Decimal:
    """FR-1 .. FR-5: validate the coupon codes of an order and return the coupon discount."""
    if not codes:
        return Decimal("0.00")
    if len(codes) > 1:
        raise CouponError("only one coupon can be used per order")
    code = codes[0].strip().upper()
    if code not in COUPONS:
        raise CouponError(f"unknown coupon code: {codes[0]}")
    if subtotal < MIN_SUBTOTAL:
        raise CouponError(f"coupons require a subtotal of at least {MIN_SUBTOTAL} EUR")
    return COUPONS[code]
