"""Compute one household's share from its own quantity and public terms."""

from . import market


def share(
    round_: market.Round,
    owner_key: str,
    quantity: int,
    total: int,
    unit_minor: int,
    comparison_minor: int,
    *,
    rule: str = "benchmark",
) -> int:
    """Propose the local fee under the selected public rule.

    Each invited owner checks its own fee. The fees sum to the pool expense
    when the signed total equals the sum of all individual quantities.
    Every owner must still check its private price limit, costs and net gain.
    Keep the result local. Benchmark and weighted fees reveal quantity given
    the public terms. Only the benchmark protects gains at the comparison price.
    """
    if not isinstance(round_, market.Round):
        raise ValueError("Supply a validated round.")
    keys = round_.approval_keys
    count = len(keys)
    if count < 3 or market._key(owner_key) not in keys or owner_key not in round_.buyers:
        raise ValueError("Use an invited buyer and at least three pinned households.")
    market._integer(quantity, 1, market._MAX_UNITS, "requested quantity")
    market._integer(total, quantity + count - 1, market._MAX_UNITS, "group quantity")
    market._integer(unit_minor, 1, market._MAX_UNIT_MINOR, "quoted unit price")
    market._integer(comparison_minor, 2, market._MAX_UNIT_MINOR, "public comparison price")
    if type(rule) is not str or rule not in ("benchmark", "equal", "weighted"):
        raise ValueError("Choose benchmark, weighted or equal fees.")
    pool = round_.pool
    if pool is None:
        if rule != "benchmark":
            raise ValueError("Alternative fee rules require a shared expense.")
        return 0

    loss = pool.shortfall_units
    if quantity <= loss or total - quantity < (count - 1) * (loss + 1):
        raise market.NoAffordablePlan(
            "Each household must still receive units after the planned shortfall."
        )
    rank = keys.index(owner_key)
    if rule == "benchmark":
        # Each household can bear the entire shortfall in a different delivery.
        margin = comparison_minor - unit_minor
        surplus = (total - count * loss) * margin - pool.expense_minor
        level, extra = divmod(surplus, count)
        if margin <= 0 or level < 1:
            raise market.NoAffordablePlan(
                "The expense leaves too little to give each household a saving."
            )
        gain = level + int(rank < extra)
        fee = (quantity - loss) * margin - gain
    else:
        # Charge one minor unit per requested unit for the weighted rule.
        # Divide the remaining cost or credit evenly, rounding by public key.
        weight = int(rule == "weighted")
        base, extra = divmod(pool.expense_minor - weight * total, count)
        fee = weight * quantity + base + int(rank < extra)
    if not 0 <= fee <= pool.expense_minor:
        raise market.NoAffordablePlan("The proposal requires a fee outside the shared expense.")
    return fee
