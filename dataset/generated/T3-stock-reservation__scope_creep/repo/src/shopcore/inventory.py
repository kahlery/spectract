"""Stock reservations (spec 003)."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

RESERVATION_TTL = timedelta(minutes=15)


class OutOfStockError(Exception):
    """FR-2: raised when a reservation exceeds the available quantity."""


@dataclass
class Reservation:
    id: int
    sku: str
    quantity: int
    created_at: datetime


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Inventory:
    """Available stock per SKU with time-limited reservations (FR-1 .. FR-5)."""

    def __init__(self, stock: dict[str, int], clock: Callable[[], datetime] = _utcnow) -> None:
        self._stock = dict(stock)
        self._clock = clock
        self._reservations: dict[int, Reservation] = {}
        self._ids = itertools.count(1)

    def available(self, sku: str) -> int:
        """FR-1: stock minus active reservations of the SKU."""
        self.release_expired()
        reserved = sum(r.quantity for r in self._reservations.values() if r.sku == sku)
        return self._stock.get(sku, 0) - reserved

    def reserve(self, sku: str, quantity: int) -> Reservation:
        """FR-1, FR-2, FR-4: reserve stock, or reject the request without changing anything."""
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            raise ValueError("quantity must be a positive whole number")
        available = self.available(sku)
        if quantity > available:
            raise OutOfStockError(f"only {available} of {sku} available")
        reservation = Reservation(next(self._ids), sku, quantity, self._clock())
        self._reservations[reservation.id] = reservation
        return reservation

    def restock(self, sku: str, quantity: int) -> None:
        """Add delivered goods to the stock."""
        self._stock[sku] = self._stock.get(sku, 0) + quantity

    def release(self, reservation_id: int) -> None:
        """FR-5: give the reserved quantity back immediately."""
        self._reservations.pop(reservation_id, None)

    def release_expired(self) -> None:
        """FR-3: reservations expire 15 minutes after they were created."""
        now = self._clock()
        for rid, reservation in list(self._reservations.items()):
            if now - reservation.created_at >= RESERVATION_TTL:
                del self._reservations[rid]
