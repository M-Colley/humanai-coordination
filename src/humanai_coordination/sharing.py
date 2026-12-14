"""Share one fixed pickup expense across households that pay per received unit."""

from collections.abc import Mapping

from .pickup import _check_integer


def floor_gain(need, unit_minor, shortfall_units):
    """Return this buyer's lowest gross saving over all allowed distributions.

    All missing units may come from this household's order. Different households
    can reach their minima in different distributions.
    """
    _check_integer(unit_minor, "unit price", 1)
    _check_integer(shortfall_units, "shortfall units", 0)
    if not isinstance(need, Mapping):
        raise ValueError("Supply a household need.")
    quantity = need.get("quantity")
    reference = need.get("reference_unit_minor")
    _check_integer(quantity, "requested quantity", 1)
    _check_integer(reference, "reference price", 2)
    margin = reference - unit_minor
    if margin > 0:
        quantity = max(0, quantity - shortfall_units)
    return quantity * margin


def allocate(needs, unit_minor, expense_minor, shortfall_units):
    """Maximize the sorted vector of guaranteed net savings, smallest first.

    Return each household's share in whole minor units. Return None if any price
    limit fails or any household cannot retain at least one minor unit of gain.
    A remaining tie favors the earlier public key in lexical order.
    """
    _check_integer(expense_minor, "shared expense", 0)
    if not isinstance(needs, Mapping) or not needs:
        raise ValueError("Supply household needs keyed by public key.")
    gross = {}
    for owner, need in needs.items():
        if not isinstance(owner, str) or not owner:
            raise ValueError("Supply household needs keyed by public key.")
        gross[owner] = floor_gain(need, unit_minor, shortfall_units)
        _check_integer(need.get("max_unit_minor"), "price cap", 1)

    if any(unit_minor > need["max_unit_minor"] for need in needs.values()):
        return None
    remaining = sum(gross.values()) - expense_minor
    if min(gross.values()) < 1 or remaining < len(gross):
        return None

    # Nonnegative fees cap each net gain at its gross gain. A buyer whose
    # cap is at or below the current average keeps it all. Divide the rest
    # as evenly as whole minor units allow. Time depends on the roster size.
    shares = dict.fromkeys(sorted(gross), 0)
    active = set(gross)
    for owner in sorted(gross, key=gross.__getitem__):
        level, extra = divmod(remaining, len(active))
        if gross[owner] > level:
            for index, key in enumerate(sorted(active)):
                gain = level + int(index < extra)
                shares[key] = gross[key] - gain
            break
        remaining -= gross[owner]
        active.remove(owner)
    return shares
