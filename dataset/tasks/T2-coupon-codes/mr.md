# Add WELCOME10 coupon code

Implements spec `002-coupon-codes`.

- New `coupon_discount` function; WELCOME10 takes 10.00 EUR off orders from 30.00 EUR.
- Unknown codes and multiple coupons are rejected; codes are case-insensitive.
- VAT is calculated after the coupon, free shipping still on the subtotal.
- All tests pass.
