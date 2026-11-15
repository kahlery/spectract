# Feature Specification: Coupon codes

**Feature branch**: `002-coupon-codes`
**Status**: Draft

## User Scenarios

A new customer enters the welcome coupon at checkout and pays 10.00 EUR less.

## Functional Requirements

- **FR-1** (BR-1): The system MUST reduce the order by 10.00 EUR when the coupon code WELCOME10 is applied.
  - **AC-1**: Given a subtotal of 40.00 EUR and the coupon WELCOME10, then the coupon discount is 10.00 EUR.
- **FR-2** (BR-2): A coupon MUST only be accepted when the order subtotal is at least 30.00 EUR.
  - **AC-2**: Given a subtotal of 29.99 EUR and the coupon WELCOME10, then the coupon is rejected.
  - **AC-3**: Given a subtotal of exactly 30.00 EUR and the coupon WELCOME10, then the coupon discount is 10.00 EUR.
- **FR-3** (BR-3): Unknown coupon codes MUST be rejected with an error that names the code.
  - **AC-4**: Given the unknown coupon code NOPE, then the coupon is rejected and the error message contains NOPE.
- **FR-4** (BR-4): The system MUST accept at most one coupon per order.
  - **AC-5**: Given two coupon codes on one order, then the order is rejected.
- **FR-5** (BR-5): Coupon codes MUST be matched without regard to upper or lower case.
  - **AC-6**: Given the coupon code written in lower case and a subtotal of 40.00 EUR, then the coupon discount is 10.00 EUR.
- **FR-6** (BR-6): VAT MUST be calculated after the coupon, while free shipping MUST be decided on the subtotal before the coupon.
  - **AC-7**: Given a standard customer with a subtotal of 55.00 EUR and the coupon WELCOME10, then the total is 53.55 EUR.
