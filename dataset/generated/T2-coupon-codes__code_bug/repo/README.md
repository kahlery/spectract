# shopcore

Pricing and stock handling for the demo shop.

## Pricing

- `subtotal(order)` sums unit price times quantity. Quantities below 1 raise `ValueError`.
- `vat(amount)` returns 19 % VAT, rounded to cents.
- `shipping(order)` is 4.90 EUR; orders with a subtotal of at least 50.00 EUR ship for free.
- `total(order)` is subtotal plus VAT plus shipping.

## Coupons

`coupon_discount(subtotal, codes)` returns the coupon discount for an order. The code WELCOME10 takes
10.00 EUR off orders with a subtotal of at least 30.00 EUR. Codes are not case-sensitive, at most one coupon
can be used per order, and unknown codes raise `CouponError`. `total(order)` calculates VAT after the coupon;
free shipping is still decided on the subtotal.
