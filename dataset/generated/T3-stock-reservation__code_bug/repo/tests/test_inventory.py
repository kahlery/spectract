from datetime import datetime, timedelta, timezone

import pytest

from shopcore.inventory import Inventory, OutOfStockError


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: int) -> None:
        self.now += timedelta(minutes=minutes)


def test_reserving_reduces_available_quantity():
    """AC-1"""
    inventory = Inventory({"A": 10})
    inventory.reserve("A", 3)
    assert inventory.available("A") == 7


def test_reservation_exceeding_stock_is_rejected_without_change():
    """AC-2"""
    inventory = Inventory({"A": 2})
    with pytest.raises(OutOfStockError):
        inventory.reserve("A", 3)
    assert inventory.available("A") == 2


def test_reservation_expires_after_15_minutes():
    """AC-3"""
    clock = FakeClock()
    inventory = Inventory({"A": 10}, clock=clock)
    inventory.reserve("A", 4)
    clock.advance(16)
    assert inventory.available("A") == 10


def test_reservation_still_active_after_14_minutes():
    """AC-4"""
    clock = FakeClock()
    inventory = Inventory({"A": 10}, clock=clock)
    inventory.reserve("A", 4)
    clock.advance(14)
    assert inventory.available("A") == 6


def test_zero_quantity_is_rejected():
    """AC-5"""
    with pytest.raises(ValueError):
        Inventory({"A": 10}).reserve("A", 0)


def test_release_returns_quantity_immediately():
    """AC-6"""
    inventory = Inventory({"A": 10})
    reservation = inventory.reserve("A", 4)
    inventory.release(reservation.id)
    assert inventory.available("A") == 10
