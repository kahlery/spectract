"""Domain objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal


@dataclass
class Item:
    sku: str
    unit_price: Decimal
    quantity: int = 1
    is_gift_card: bool = False


@dataclass
class Order:
    items: list[Item] = field(default_factory=list)
    customer_tier: str = "standard"
    coupon_codes: list[str] = field(default_factory=list)
