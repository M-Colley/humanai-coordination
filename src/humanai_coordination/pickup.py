"""Calculate household and supplier price bounds for the pickup study."""

from dataclasses import dataclass


class PickupPriceUnavailable(ValueError):
    """The supplier cannot price the agreed pickup under its local policy."""


def _check_integer(value, name, minimum, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        limit = (
            f"from {minimum} to {maximum}" if maximum is not None else f"of at least {minimum}"
        )
        raise ValueError(f"{name} must be an integer {limit}.")


@dataclass(frozen=True)
class PickupFloor:
    """Supplier costs and required gain for comparing pickup with direct orders."""

    outside_surplus_minor: int
    handling_minor: int
    minimum_gain_minor: int = 1
    shortfall_units: int = 0

    def __post_init__(self):
        _check_integer(self.outside_surplus_minor, "outside surplus", 0)
        _check_integer(self.handling_minor, "handling cost", 0)
        _check_integer(self.minimum_gain_minor, "minimum gain", 1)
        _check_integer(self.shortfall_units, "shortfall units", 0, 10_000)

    @classmethod
    def from_dict(cls, data):
        required = {"outside_surplus_minor", "handling_minor"}
        supported = required | {"minimum_gain_minor", "shortfall_units"}
        if not isinstance(data, dict) or not required <= data.keys() <= supported:
            raise ValueError("Unexpected pickup floor configuration fields.")
        return cls(**data)


def buyer_limit(
    quantity: int, direct_unit: int, owner_limit: int, extra_pickup: int, minimum_gain: int = 1
) -> int | None:
    """Return the highest positive unit price below direct price that meets the net gain."""
    _check_integer(quantity, "quantity", 1, 10_000)
    _check_integer(direct_unit, "direct unit price", 1)
    _check_integer(owner_limit, "owner price limit", 1)
    _check_integer(extra_pickup, "extra pickup cost", 0)
    _check_integer(minimum_gain, "minimum gain", 1)
    spend_limit = quantity * direct_unit - extra_pickup - minimum_gain
    price_limit = min(owner_limit, spend_limit // quantity)
    return price_limit if price_limit > 0 else None


def supplier_minimum(
    quantity: int,
    unit_cost: int,
    minimum_margin: int,
    outside_surplus: int,
    handoffs: int,
    handling: int,
    minimum_gain: int = 1,
    shortfall_units: int = 0,
) -> int:
    """Cover all fixed costs and the minimum margin using the expected paid units."""
    _check_integer(quantity, "quantity", 1, 10_000)
    _check_integer(unit_cost, "unit cost", 0)
    _check_integer(minimum_margin, "minimum margin", 1)
    _check_integer(outside_surplus, "outside surplus", 0)
    _check_integer(handoffs, "handoffs", 1)
    _check_integer(handling, "handling cost", 0)
    _check_integer(minimum_gain, "minimum gain", 1)
    _check_integer(shortfall_units, "shortfall units", 0, 10_000)
    paid_units = quantity - shortfall_units
    if paid_units <= 0:
        raise PickupPriceUnavailable("The planned shortfall leaves no paid units.")
    required_margin = outside_surplus + handoffs * handling + minimum_gain
    per_unit_margin = (required_margin + paid_units - 1) // paid_units
    return unit_cost + max(minimum_margin, per_unit_margin)
