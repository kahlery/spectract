# Implementation Plan: Stock reservation

## Technical context
Python 3.11, standard library only. Time is injected through a clock function so expiry can be tested.

## Design
- New module `inventory.py` with `Inventory`, `Reservation` and `OutOfStockError` (FR-1, FR-2).
- `Inventory.available(sku)` = stock minus active reservations (FR-1); expired reservations are dropped
  first (FR-3).
- `Inventory.reserve(sku, quantity)` validates the quantity (FR-4) and the availability (FR-2).
- `Inventory.release(reservation_id)` and `Inventory.release_expired()` (FR-5, FR-3).

## Testing
One test per acceptance criterion (AC-1 .. AC-6) in `tests/test_inventory.py` with a fake clock.
