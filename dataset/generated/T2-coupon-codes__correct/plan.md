# Implementation Plan: Coupon codes

## Technical context
Python 3.11, `decimal.Decimal`, pytest. No new dependencies.

## Design
- New module `coupons.py` with the coupon table, the minimum subtotal and `CouponError` (FR-1, FR-2, FR-3).
- `coupon_discount(subtotal, codes)` validates the codes and returns the discount (FR-1 .. FR-5).
- `Order` gets a `coupon_codes` list; `total(order)` subtracts the coupon before VAT, shipping still uses the
  subtotal (FR-6).

## Testing
One test per acceptance criterion (AC-1 .. AC-7) in `tests/test_coupons.py`.
