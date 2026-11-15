# Feature Specification: Loyalty discount

**Feature branch**: `001-loyalty-discount`
**Status**: Draft

## User Scenarios

A returning gold or silver customer checks out and sees a loyalty discount on the order.

## Functional Requirements

- **FR-1** (BR-1, BR-2, BR-3): The system MUST apply a tier-based discount to the order subtotal: 10 % for gold, 5 % for silver and none for standard customers.
  - **AC-1**: Given a gold customer with a subtotal of 100.00 EUR, then the discount is 10.00 EUR.
  - **AC-2**: Given a silver customer with a subtotal of 100.00 EUR, then the discount is 5.00 EUR.
  - **AC-3**: Given a standard customer with a subtotal of 100.00 EUR, then the discount is 0.00 EUR.
- **FR-2** (BR-4): Gift card items MUST be excluded from the discount base.
  - **AC-4**: Given a gold customer with 50.00 EUR of goods and a 100.00 EUR gift card, then the discount is 5.00 EUR.
- **FR-3** (BR-5): The discount MUST be capped at 20.00 EUR per order.
  - **AC-5**: Given a gold customer with a subtotal of 300.00 EUR, then the discount is 20.00 EUR.
- **FR-4** (BR-6): VAT MUST be calculated on the subtotal after the discount.
  - **AC-6**: Given a gold customer with a subtotal of 100.00 EUR, then the VAT is 17.10 EUR.
