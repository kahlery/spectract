# Coupon codes

Written by the product owner. Short description given to the coding agent:
"Let customers redeem a welcome coupon at checkout."

## Business requirements

- BR-1: The coupon code WELCOME10 reduces the order by 10.00 EUR.
- BR-2: A coupon is only accepted for orders with a subtotal of at least 30.00 EUR; otherwise it is rejected.
- BR-3: Unknown coupon codes are rejected with an error message that names the code.
- BR-4: At most one coupon can be used per order.
- BR-5: Coupon codes are not case-sensitive.
- BR-6: VAT is calculated on the amount after the coupon; free shipping is still decided on the subtotal before the coupon.
