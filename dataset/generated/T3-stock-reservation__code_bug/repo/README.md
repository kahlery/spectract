# shopcore

Pricing and stock handling for the demo shop.

## Pricing

- `subtotal(order)` sums unit price times quantity. Quantities below 1 raise `ValueError`.
- `vat(amount)` returns 19 % VAT, rounded to cents.
- `shipping(order)` is 4.90 EUR; orders with a subtotal of at least 50.00 EUR ship for free.
- `total(order)` is subtotal plus VAT plus shipping.

## Stock reservations

`Inventory(stock)` keeps the available quantity per SKU. `reserve(sku, quantity)` holds stock for a
checkout and raises `OutOfStockError` if not enough is available; only positive whole quantities are
accepted. Reservations expire 15 minutes after they were made; `release(reservation_id)` gives the
quantity back immediately.
