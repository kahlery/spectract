# shopcore

Pricing and stock handling for the demo shop.

## Pricing

- `subtotal(order)` sums unit price times quantity. Quantities below 1 raise `ValueError`.
- `vat(amount)` returns 19 % VAT, rounded to cents.
- `shipping(order)` is 4.90 EUR; orders with a subtotal of at least 50.00 EUR ship for free.
- `total(order)` is subtotal plus VAT plus shipping.

## Loyalty discount

`loyalty_discount(order)` returns the discount for the customer's tier: gold customers get 15 %, silver
customers 5 % and standard customers no discount. Gift cards are excluded from the discount base, and the
discount is capped at 20.00 EUR per order. `total(order)` calculates VAT on the discounted subtotal.
