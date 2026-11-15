# Add loyalty discount for gold and silver customers

Implements spec `001-loyalty-discount`.

- Gold customers get 10 %, silver customers 5 % off the subtotal; standard customers get no discount.
- Gift cards are excluded from the discount base; the discount is capped at 20.00 EUR.
- VAT is now calculated on the discounted subtotal.
- All tests pass.
