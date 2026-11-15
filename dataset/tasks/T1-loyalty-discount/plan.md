# Implementation Plan: Loyalty discount

## Technical context
Python 3.11, `decimal.Decimal` for money, pytest. No new dependencies.

## Design
- Add tier rates and the discount cap as constants in `pricing.py` (FR-1, FR-3).
- `discount_base(order)` sums all non-gift-card items (FR-2).
- `loyalty_discount(order)` applies the tier rate to the discount base and caps the result (FR-1, FR-3).
- `total(order)` subtracts the discount before VAT is calculated (FR-4); shipping is unchanged.

## Testing
One test per acceptance criterion (AC-1 .. AC-6) in `tests/test_loyalty.py`.
