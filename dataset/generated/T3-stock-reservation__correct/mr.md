# Add stock reservations with 15-minute expiry

Implements spec `003-stock-reservation`.

- `Inventory.reserve` holds stock and rejects requests that exceed the available quantity.
- Reservations expire after 15 minutes or can be released explicitly.
- All tests pass.
